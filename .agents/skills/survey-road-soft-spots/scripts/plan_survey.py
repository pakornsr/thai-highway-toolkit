#!/usr/bin/env python3
"""Generate an efficient, error-guarded Satellite & Street View survey pack for any Thai highway range.

Combines:
- Official centerline geometry (user-provided highway Shapefile ZIP — pure stdlib, zero numpy/scipy required)
- Live Roadnet3 data (--with-roadnet) OR offline replay (--from-roadnet-json): lanes/widths, AADT/%HV,
  IRI>3.5, Rutting>15, MPD, accidents
- Physical กม. post calibration via --anchor km,lat,lon (NEVER silently shifts centerline to Roadnet3
  WFS `km` labels without checking against physical concrete กม. posts!)
- Exact perpendicular centerline projection (project_latlon_to_s) for:
  * Correct Street View bearing at every Roadnet3 GPS hotspot (avoids curve bearing error)
  * Cross-track outlier detection (>25 m)
  * 3-way KM cross-check table: Roadnet3 km vs GIS km vs Physical-anchored km
- Perpendicular 90° transect GeoJSON lines (±25 m across CL) avoiding horizontal curves
- Ready-to-click Google Street View pano URLs (fwd & rev; pitch=-15 surface / -12 CS, fov=80) + Satellite 21z URLs
- Pre-filled CSV/JSON templates for summarize.py and build_cs_baseline.py

Zero credentials are ever stored in code or output files.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sqlite3
import statistics
import struct
import sys
import zipfile
from bisect import bisect_right
from pathlib import Path
from typing import Any, Callable

DEFAULT_SHP_ZIP = Path(os.environ.get("ROAD_GIS_ZIP", Path(__file__).resolve().parents[2] / "road-gis-tools" / "assets" / "highways.zip"))
ROW_DB = Path(os.environ.get("DOH_ROW_DB", "data/doh_row.db"))
ROADNET_CLIENT_DIR = Path(__file__).resolve().parents[3] / "tools" / "roadnet-client"

MAX_ANCHOR_CROSS_TRACK_M = 25.0
OFFSET_WARN_M = 30.0


def parse_km(v: str) -> float:
    s = str(v).strip().replace(",", "")
    if "+" in s:
        a, b = s.split("+", 1)
        return int(float(a)) * 1000.0 + float(b)
    return float(s)


def fmt_km(m: float) -> str:
    r = int(round(m))
    return f"{r // 1000}+{r % 1000:03d}"


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def offset_latlon(lat: float, lon: float, brg_deg: float, dist_m: float) -> tuple[float, float]:
    R = 6371000.0
    ang = dist_m / R
    brg = math.radians(brg_deg)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(ang) + math.cos(p1) * math.sin(ang) * math.cos(brg))
    l2 = l1 + math.atan2(math.sin(brg) * math.sin(ang) * math.cos(p1), math.cos(ang) - math.sin(p1) * math.sin(p2))
    return round(math.degrees(p2), 7), round(math.degrees(l2), 7)


def _read_dbf(data: bytes) -> list[dict[str, str]]:
    n, header, width = struct.unpack_from("<IHH", data, 4)
    fields = []
    off = 32
    while data[off] != 13:
        f = data[off : off + 32]
        fields.append((f[:11].split(b"\0")[0].decode("ascii", "replace"), f[16]))
        off += 32
    rows = []
    for i in range(n):
        pos = header + i * width + 1
        rec = {}
        for k, sz in fields:
            rec[k] = data[pos : pos + sz].decode("cp874", "replace").strip()
            pos += sz
        rows.append(rec)
    return rows


def _read_shp_parts(data: bytes) -> list[list[list[tuple[float, float]]]]:
    off = 100
    all_shapes = []
    while off < len(data):
        length = struct.unpack_from(">I", data, off + 4)[0] * 2
        buf = data[off + 8 : off + 8 + length]
        count, vertices = struct.unpack_from("<II", buf, 36)
        parts = list(struct.unpack_from("<" + "I" * count, buf, 44)) + [vertices]
        pts = list(struct.iter_unpack("<dd", buf[44 + count * 4 : 44 + count * 4 + vertices * 16]))
        all_shapes.append([[(float(lo), float(la)) for lo, la in pts[parts[i] : parts[i + 1]]] for i in range(count)])
        off += 8 + length
    return all_shapes


def load_centerline(route: str, km_s: float, km_e: float, shp_zip: Path = DEFAULT_SHP_ZIP) -> tuple[dict[str, Any], list[tuple[float, float]], list[float]]:
    target_r = int(str(route).lstrip("0") or "0")
    candidates = []
    with zipfile.ZipFile(shp_zip) as z:
        for nm in z.namelist():
            if not nm.endswith(".shp") or nm.endswith(("_E.shp", "_S.shp", "section.shp")):
                continue
            stem = nm[:-4]
            for row, parts in zip(_read_dbf(z.read(stem + ".dbf")), _read_shp_parts(z.read(nm))):
                rc = row.get("ROAD_CODE", "")
                if not rc.isdigit() or int(rc) != target_r:
                    continue
                low, high = sorted((float(row["KM_START"]), float(row["KM_END"])))
                if low - 1500 <= km_s <= high + 1500 and low - 1500 <= km_e <= high + 1500:
                    for part in parts:
                        if len(part) < 2:
                            continue
                        cum = [0.0]
                        for i in range(1, len(part)):
                            cum.append(cum[-1] + haversine_m(part[i - 1][1], part[i - 1][0], part[i][1], part[i][0]))
                        if cum[-1] > 0:
                            candidates.append((row, part, cum, low, high))
    if not candidates:
        raise ValueError(f"No GIS centerline found for route {route} covering {fmt_km(km_s)}-{fmt_km(km_e)}.")
    candidates.sort(key=lambda c: abs((c[4] - c[3]) - c[2][-1]))
    row, pts, cum, low, high = candidates[0]
    meta = {
        "road_code": row.get("ROAD_CODE"),
        "name": row.get("NAME"),
        "km_start": low,
        "km_end": high,
        "gis_length_m": round(cum[-1], 2),
        "station_length_m": round(high - low, 2),
        "gis_to_station_ratio": round(cum[-1] / max(high - low, 1e-9), 5),
    }
    return meta, pts, cum


def interp_at_s(pts: list[tuple[float, float]], cum: list[float], s: float) -> tuple[float, float, float]:
    """Return (lat, lon, forward_bearing_deg) at cumulative distance s along centerline."""
    s_clamped = max(0.0, min(cum[-1], s))
    idx = 0
    for i in range(len(cum) - 1):
        if cum[i] <= s_clamped <= cum[i + 1]:
            idx = i
            break
    seg_len = max(cum[idx + 1] - cum[idx], 1e-9)
    t = (s_clamped - cum[idx]) / seg_len
    lon = pts[idx][0] + t * (pts[idx + 1][0] - pts[idx][0])
    lat = pts[idx][1] + t * (pts[idx + 1][1] - pts[idx][1])

    def _pt(ss: float) -> tuple[float, float]:
        sc = max(0.0, min(cum[-1], ss))
        for j in range(len(cum) - 1):
            if cum[j] <= sc <= cum[j + 1]:
                sl = max(cum[j + 1] - cum[j], 1e-9)
                tt = (sc - cum[j]) / sl
                return pts[j][1] + tt * (pts[j + 1][1] - pts[j][1]), pts[j][0] + tt * (pts[j + 1][0] - pts[j][0])
        return pts[-1][1], pts[-1][0]

    p_b = _pt(s_clamped - 20.0)
    p_f = _pt(s_clamped + 20.0)
    brg = bearing_deg(p_b[0], p_b[1], p_f[0], p_f[1])
    return round(lat, 7), round(lon, 7), round(brg, 1)


def project_latlon_to_s(pts: list[tuple[float, float]], cum: list[float], lat: float, lon: float) -> tuple[float, float, float]:
    """Project (lat, lon) onto centerline. Returns (cross_track_m, s_proj_m, forward_bearing_deg)."""
    lat0 = math.radians(lat)
    sx = 111412.84 * math.cos(lat0) - 93.5 * math.cos(3 * lat0)
    sy = 111132.92 - 559.82 * math.cos(2 * lat0) + 1.175 * math.cos(4 * lat0)
    best_d = 1e18
    best_s = 0.0
    for i in range(len(pts) - 1):
        x1, y1 = (pts[i][0] - lon) * sx, (pts[i][1] - lat) * sy
        x2, y2 = (pts[i + 1][0] - lon) * sx, (pts[i + 1][1] - lat) * sy
        dx, dy = x2 - x1, y2 - y1
        denom = dx * dx + dy * dy
        t = 0.0 if denom < 1e-12 else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / denom))
        d = math.hypot(x1 + t * dx, y1 + t * dy)
        if d < best_d:
            best_d = d
            best_s = cum[i] + t * (cum[i + 1] - cum[i])
    _, _, brg = interp_at_s(pts, cum, best_s)
    return round(best_d, 2), round(best_s, 2), brg


def local_turn_deg(pts: list[tuple[float, float]], cum: list[float], s: float) -> float:
    _, _, b1 = interp_at_s(pts, cum, s - 30.0)
    _, _, b2 = interp_at_s(pts, cum, s + 30.0)
    diff = abs(((b2 - b1) + 180.0) % 360.0 - 180.0)
    return round(diff, 2)


def street_view_url(lat: float, lon: float, heading: float, pitch: int = -15, fov: int = 80) -> str:
    return f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lon}&heading={heading:.0f}&pitch={pitch}&fov={fov}"


def satellite_url(lat: float, lon: float, zoom: int = 21) -> str:
    """Google Maps max satellite zoom is typically 21z (~71 m camera, 5 m scale bar, ~0.07 m/px)."""
    return f"https://www.google.com/maps/@{lat},{lon},{zoom}z/data=!3m1!1e3"


def lookup_row_from_db(route: str, control: str, km_mid: float) -> float | None:
    if not ROW_DB.exists():
        return None
    r_no = str(route).lstrip("0") or "0"
    sec_key = f"{r_no}-{str(control).strip().zfill(4)}"
    conn = sqlite3.connect(str(ROW_DB))
    try:
        row = conn.execute(
            "SELECT row_total_m FROM row_records WHERE section_key=? AND km_min_m<=? AND km_max_m>=? AND status!='ไม่พบข้อมูล' LIMIT 1",
            (sec_key, km_mid, km_mid),
        ).fetchone()
        return float(row[0]) if row and row[0] is not None else None
    except Exception:
        return None
    finally:
        conn.close()


def parse_anchor_arg(v: str) -> dict[str, Any]:
    parts = [p.strip() for p in v.split(",")]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError(f"--anchor must be km,lat,lon (got {v!r})")
    km_m = parse_km(parts[0])
    return {"km": fmt_km(km_m), "km_m": km_m, "lat": float(parts[1]), "lon": float(parts[2]), "source": "manual_marker_anchor"}


def build_calibration(
    pts: list[tuple[float, float]],
    cum: list[float],
    low: float,
    high: float,
    km_s: float,
    km_e: float,
    anchors: list[dict[str, Any]],
) -> tuple[Callable[[float], float], Callable[[float], float], dict[str, Any]]:
    """Calibrate k <-> s using ONLY user-supplied physical กม. post anchors (never Roadnet3 km labels!)."""
    to_s_linear: Callable[[float], float] = lambda k: (k - low) * cum[-1] / (high - low)
    to_k_linear: Callable[[float], float] = lambda s: low + s * (high - low) / cum[-1]

    if not anchors:
        return to_s_linear, to_k_linear, {
            "mode": "UNVERIFIED_GIS_LINEAR",
            "anchor_count_used": 0,
            "anchor_count_rejected": 0,
            "rejected_anchors": [],
            "slope_m_per_km_m": round(cum[-1] / max(high - low, 1e-9), 5),
            "extrapolation_warning": None,
            "samples": [],
            "warning": (
                "No physical กม. post anchors supplied — using approximate GIS linear interpolation. "
                "Do NOT auto-shift centerline to Roadnet3 WFS km labels (may differ by >1 km!)."
            ),
        }

    accepted = []
    rejected = []
    for a in anchors:
        xtrack, s_proj, brg_proj = project_latlon_to_s(pts, cum, a["lat"], a["lon"])
        k_gis = to_k_linear(s_proj)
        rec = {
            "km": a["km"],
            "km_m": a["km_m"],
            "source": a["source"],
            "lat": a["lat"],
            "lon": a["lon"],
            "s_proj_m": s_proj,
            "gis_km_at_marker": fmt_km(k_gis),
            "gis_minus_marker_m": round(k_gis - a["km_m"], 1),
            "cross_track_m": xtrack,
            "bearing_at_proj_deg": brg_proj,
        }
        if xtrack <= MAX_ANCHOR_CROSS_TRACK_M:
            accepted.append(rec)
        else:
            rejected.append(rec)

    if not accepted:
        return to_s_linear, to_k_linear, {
            "mode": "UNVERIFIED_GIS_LINEAR",
            "anchor_count_used": 0,
            "anchor_count_rejected": len(rejected),
            "rejected_anchors": rejected,
            "slope_m_per_km_m": round(cum[-1] / max(high - low, 1e-9), 5),
            "extrapolation_warning": None,
            "samples": [],
            "warning": f"All {len(rejected)} manual anchor(s) rejected (cross-track > {MAX_ANCHOR_CROSS_TRACK_M:.0f} m).",
        }

    by_km: dict[float, list[dict[str, Any]]] = {}
    for r in accepted:
        by_km.setdefault(r["km_m"], []).append(r)
    uniq = [{"km_m": km_m, "s_proj_m": statistics.mean(x["s_proj_m"] for x in by_km[km_m])} for km_m in sorted(by_km)]

    extrap_warn = None
    if len(uniq) == 1:
        k0, s0 = uniq[0]["km_m"], uniq[0]["s_proj_m"]
        to_s_cal = lambda k, k0=k0, s0=s0: s0 + (k - k0)
        to_k_cal = lambda s, k0=k0, s0=s0: k0 + (s - s0)
        slope_rep = 1.0
        cal_mode = "PROVISIONAL_SINGLE_MARKER"
    else:
        kms = [u["km_m"] for u in uniq]
        ss = [u["s_proj_m"] for u in uniq]
        diffs = [ss[i + 1] - ss[i] for i in range(len(ss) - 1)]
        direction = 1 if diffs[0] > 0 else -1
        if all(d * direction > 0 for d in diffs):
            def to_s_pw(k: float) -> float:
                if k <= kms[0]:
                    return ss[0] + (k - kms[0]) * direction
                if k >= kms[-1]:
                    return ss[-1] + (k - kms[-1]) * direction
                j = min(max(bisect_right(kms, k) - 1, 0), len(kms) - 2)
                t = (k - kms[j]) / (kms[j + 1] - kms[j])
                return ss[j] + t * (ss[j + 1] - ss[j])

            ss_ord = ss if direction > 0 else list(reversed(ss))
            kms_ord = kms if direction > 0 else list(reversed(kms))

            def to_k_pw(s: float) -> float:
                if s <= ss_ord[0]:
                    return kms_ord[0] + (s - ss_ord[0]) * direction
                if s >= ss_ord[-1]:
                    return kms_ord[-1] + (s - ss_ord[-1]) * direction
                j = min(max(bisect_right(ss_ord, s) - 1, 0), len(ss_ord) - 2)
                t = (s - ss_ord[j]) / (ss_ord[j + 1] - ss_ord[j])
                return kms_ord[j] + t * (kms_ord[j + 1] - kms_ord[j])

            to_s_cal = to_s_pw
            to_k_cal = to_k_pw
            slope_rep = round((ss[-1] - ss[0]) / (kms[-1] - kms[0]), 5)
            cal_mode = "ANCHORED_PIECEWISE_MARKERS"
            if km_s < kms[0] or km_e > kms[-1]:
                extrap_warn = (
                    f"Project range {fmt_km(km_s)}-{fmt_km(km_e)} extends OUTSIDE anchor bracket "
                    f"[{fmt_km(kms[0])}, {fmt_km(kms[-1])}]! Obtain surrounding กม. posts (1:1 fallback used outside bracket)."
                )
        else:
            offset_1to1 = statistics.median(u["s_proj_m"] - u["km_m"] for u in uniq)
            to_s_cal = lambda k, off=offset_1to1: off + k
            to_k_cal = lambda s, off=offset_1to1: s - off
            slope_rep = 1.0
            cal_mode = "ANCHORED_SHIFT_FALLBACK_NONMONOTONIC"

    gis_diff_med = round(statistics.median(r["gis_minus_marker_m"] for r in accepted), 1)
    warn = f"Old GIS differs from supplied marker(s) by median {gis_diff_med:+.1f} m."
    if extrap_warn:
        warn += " " + extrap_warn
    return to_s_cal, to_k_cal, {
        "mode": cal_mode,
        "anchor_count_used": len(accepted),
        "anchor_count_rejected": len(rejected),
        "rejected_anchors": rejected[:5],
        "anchor_km_bracket": [fmt_km(uniq[0]["km_m"]), fmt_km(uniq[-1]["km_m"])],
        "slope_m_per_km_m": slope_rep,
        "gis_minus_marker_median_m": gis_diff_med,
        "extrapolation_warning": extrap_warn,
        "samples": accepted,
        "warning": warn,
    }


def _select_straight_cs_stations(
    pts: list[tuple[float, float]],
    cum: list[float],
    to_s: Callable[[float], float],
    km_s: float,
    km_e: float,
    count: int = 5,
) -> list[dict[str, Any]]:
    span = km_e - km_s
    pad = min(100.0, span * 0.08) if span > 300 else 0.0
    a, b = km_s + pad, km_e - pad
    candidates = []
    step = max(25.0, (b - a) / 60.0)
    k = a
    while k <= b + 0.01:
        s = to_s(k)
        turn = local_turn_deg(pts, cum, s)
        lat, lon, brg = interp_at_s(pts, cum, s)
        candidates.append({"km_m": k, "km": fmt_km(k), "lat": lat, "lon": lon, "bearing": brg, "turn_60m_deg": turn})
        k += step
    if not candidates:
        return []
    chosen = []
    bin_size = (b - a) / count if count > 0 else span
    for i in range(count):
        bs = a + i * bin_size
        be = b if i == count - 1 else bs + bin_size
        in_bin = [c for c in candidates if bs <= c["km_m"] <= be]
        if in_bin:
            best = min(in_bin, key=lambda c: c["turn_60m_deg"])
            best["is_tangent_ok"] = best["turn_60m_deg"] < 3.0
            chosen.append(best)
    return chosen


def _load_roadnet_from_json(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, int]]:
    d = json.loads(path.read_text(encoding="utf-8"))
    rn_aadt = d.get("roadnet_aadt") or {}
    rn_lanes = d.get("roadnet_lanes") or []
    rn_hotspots: dict[str, list[dict[str, Any]]] = {"iri": [], "rutting": [], "mpd": [], "accidents": []}
    for h in (d.get("all_hotspots") or d.get("priority_hotspots") or []):
        kind = h.get("kind")
        if kind not in rn_hotspots:
            continue
        km_str = h.get("km")
        rec = {
            "km": km_str,
            "km_m": parse_km(km_str) if km_str else None,
            "year": h.get("year"),
            "detail_type": h.get("detail_type"),
            "status": h.get("status"),
            "lat": h.get("lat"),
            "lon": h.get("lon"),
        }
        if kind == "rutting":
            rec["rutting"] = h.get("value")
        elif kind == "iri":
            rec["iri"] = h.get("value")
        elif kind == "mpd":
            rec["texture"] = h.get("value")
        elif kind == "accidents":
            rec["dead"] = h.get("value")
        rn_hotspots[kind].append(rec)
    orig_counts = d.get("hotspot_counts") or {k: len(v) for k, v in rn_hotspots.items()}
    return rn_aadt, rn_lanes, rn_hotspots, orig_counts


def generate_plan(
    route: str,
    control: str,
    km_start: str,
    km_end: str,
    out_dir: Path,
    interval_m: int = 50,
    with_roadnet: bool = False,
    from_roadnet_json: Path | None = None,
    manual_anchors: list[dict[str, Any]] | None = None,
    wfs_pad_m: float = 1500.0,
) -> dict[str, Any]:
    km_s, km_e = sorted((parse_km(km_start), parse_km(km_end)))
    meta, pts, cum = load_centerline(route, km_s, km_e)
    low, high = meta["km_start"], meta["km_end"]
    to_k_gis: Callable[[float], float] = lambda s: low + s * (high - low) / cum[-1]

    rn_lanes: list[dict[str, Any]] = []
    rn_hotspots: dict[str, list[dict[str, Any]]] = {}
    rn_aadt: dict[str, Any] = {}
    hotspot_counts_override: dict[str, int] | None = None

    if from_roadnet_json is not None:
        rn_aadt, rn_lanes, rn_hotspots, hotspot_counts_override = _load_roadnet_from_json(from_roadnet_json)
    elif with_roadnet:
        sys.path.insert(0, str(ROADNET_CLIENT_DIR))
        import roadnet_client as rc  # type: ignore

        sess, _ = rc.login_session(prompt_if_missing=False)
        sec = rc.lookup_section(sess, route, control)
        part_id = sec["section_part_id"]
        ad = sess.get(f"{rc.BASE_URL}/ajax/get-aadt/{part_id}/{rc.DISTRICT_CODE}", timeout=20).json() or {}
        if ad.get("msg") == "success" and len(ad.get("result") or []) >= 15:
            rn_aadt = {
                "aadt": int(ad["result"][13]["volume"]),
                "hv_percent": float(ad["result"][14]["volume"]),
            }
        rn_lanes = rc.fetch_surface_lanes(sess, route, control, km_start_m=km_s, km_end_m=km_e)
        # Widen WFS query window (±wfs_pad_m) so shifted Roadnet3 km labels don't hide in-scope hotspots!
        rn_hotspots = rc.fetch_wfs_hotspots(
            sess, route, control, km_start_m=max(0.0, km_s - wfs_pad_m), km_end_m=km_e + wfs_pad_m
        )

    # Calibrate ONLY using physical กม. post anchors (never Roadnet3 WFS km labels!)
    to_s, to_k_ref, cal = build_calibration(pts, cum, low, high, km_s, km_e, manual_anchors or [])
    has_marker_cal = cal["anchor_count_used"] > 0

    # 3-way Roadnet3 km check (Roadnet3 km vs GIS km vs Physical-anchored km!)
    rn_vs_gis_diffs = []
    rn_vs_phys_diffs = []
    priority_sv: list[dict[str, Any]] = []
    all_hotspots_out: list[dict[str, Any]] = []
    soft_spot_rows: list[dict[str, Any]] = []
    geojson_features: list[dict[str, Any]] = []

    for kind in ("rutting", "iri", "mpd", "accidents"):
        for idx, pt in enumerate(rn_hotspots.get(kind) or [], 1):
            if not (pt.get("lat") and pt.get("lon")):
                continue
            xtrack, s_proj, brg = project_latlon_to_s(pts, cum, float(pt["lat"]), float(pt["lon"]))
            k_gis = to_k_gis(s_proj)
            k_phys = to_k_ref(s_proj) if has_marker_cal else None
            k_rn = parse_km(pt["km"]) if pt.get("km") else None
            rn_minus_gis = round(k_rn - k_gis, 1) if k_rn is not None else None
            rn_minus_phys = round(k_rn - k_phys, 1) if (k_rn is not None and k_phys is not None) else None
            if kind in ("rutting", "iri", "mpd") and rn_minus_gis is not None:
                rn_vs_gis_diffs.append(rn_minus_gis)
            if kind in ("rutting", "iri", "mpd") and rn_minus_phys is not None:
                rn_vs_phys_diffs.append(rn_minus_phys)

            # Determine whether the physical GPS spot actually falls inside [km_start, km_end]!
            ref_km_for_scope = k_phys if k_phys is not None else k_gis
            in_project_scope = (km_s - 25.0) <= ref_km_for_scope <= (km_e + 25.0)

            sv_fwd = street_view_url(pt["lat"], pt["lon"], brg, pitch=-15, fov=80)
            sv_rev = street_view_url(pt["lat"], pt["lon"], (brg + 180.0) % 360.0, pitch=-15, fov=80)
            item = {
                "id": f"RN_{kind.upper()}_{idx}",
                "kind": kind,
                "rn_km": pt["km"],
                "gis_km_at_gps": fmt_km(k_gis),
                "phys_km_est": fmt_km(k_phys) if k_phys is not None else None,
                "rn_minus_gis_m": rn_minus_gis,
                "rn_minus_phys_m": rn_minus_phys,
                "in_project_scope_est": in_project_scope,
                "km": pt["km"],  # backward compatibility
                "year": pt["year"],
                "detail_type": pt.get("detail_type"),
                "value": pt.get("rutting") if pt.get("rutting") is not None else (
                    pt.get("iri") if pt.get("iri") is not None else (
                        pt.get("texture") if pt.get("texture") is not None else pt.get("dead")
                    )
                ),
                "status": pt.get("status"),
                "lat": pt["lat"],
                "lon": pt["lon"],
                "heading_fwd": brg,
                "cross_track_m": xtrack,
                "sv_url_fwd": sv_fwd,
                "sv_url_rev": sv_rev,
                "sat_url": satellite_url(pt["lat"], pt["lon"], 21),
            }
            all_hotspots_out.append(item)
            if kind in ("rutting", "iri"):
                priority_sv.append(item)
                scope_flag = "IN_SCOPE" if in_project_scope else "OUT_OF_SCOPE_CHECK_KM"
                soft_spot_rows.append({
                    "id": item["id"],
                    "class": "",
                    "km": item["phys_km_est"] or f"RN:{pt['km']} (GIS:{item['gis_km_at_gps']})",
                    "side": pt.get("detail_type") or "",
                    "roadnet_metric": f"{kind}={item['value']} ({pt.get('status') or ''})",
                    "length_low_m": "",
                    "length_high_m": "",
                    "width_low_m": "",
                    "width_high_m": "",
                    "image_date": "",
                    "sv_url": sv_fwd,
                    "notes": f"VERIFY_ON_STREET_VIEW | {scope_flag}",
                })
            geojson_features.append({
                "type": "Feature",
                "properties": {
                    "kind": f"hotspot_{kind}",
                    "id": item["id"],
                    "rn_km": pt["km"],
                    "gis_km_at_gps": item["gis_km_at_gps"],
                    "phys_km_est": item["phys_km_est"],
                    "in_scope_est": in_project_scope,
                    "value": item["value"],
                    "year": pt["year"],
                    "status": pt.get("status"),
                },
                "geometry": {"type": "Point", "coordinates": [pt["lon"], pt["lat"]]},
            })

    rn_minus_gis_med = round(statistics.median(rn_vs_gis_diffs), 1) if rn_vs_gis_diffs else None
    rn_minus_phys_med = round(statistics.median(rn_vs_phys_diffs), 1) if rn_vs_phys_diffs else None
    rn_km_warn = None
    if rn_minus_phys_med is not None and abs(rn_minus_phys_med) > OFFSET_WARN_M:
        rn_km_warn = (
            f"CRITICAL: Roadnet3 WFS km labels differ from physical กม. posts by median {rn_minus_phys_med:+.0f} m! "
            f"Use GPS position (NOT Roadnet3 km text) and widen WFS query window by ±{wfs_pad_m:.0f} m."
        )
    elif rn_minus_gis_med is not None and abs(rn_minus_gis_med) > OFFSET_WARN_M:
        rn_km_warn = (
            f"WARNING: Roadnet3 WFS km labels differ from GIS km by median {rn_minus_gis_med:+.0f} m! "
            f"Verify physical กม. posts before trusting EITHER Roadnet3 km OR GIS km. Use ±{wfs_pad_m:.0f} m WFS query window."
        )

    # Build 50 m Street View coverage schedule on the calibrated (or GIS) centerline
    coverage_rows: list[dict[str, Any]] = []
    k = km_s
    while k <= km_e + 0.01:
        s = to_s(k)
        lat, lon, brg = interp_at_s(pts, cum, s)
        rev = (brg + 180.0) % 360.0
        coverage_rows.append({
            "station_km": fmt_km(k),
            "lat": lat,
            "lon": lon,
            "heading_fwd": brg,
            "heading_rev": round(rev, 1),
            "turn_60m_deg": local_turn_deg(pts, cum, s),
            "cal_mode": cal["mode"],
            "sv_url_fwd": street_view_url(lat, lon, brg, pitch=-15, fov=80),
            "sv_url_rev": street_view_url(lat, lon, rev, pitch=-15, fov=80),
            "sat_url": satellite_url(lat, lon, 21),
            "status": "",
            "image_date": "",
            "distress_code": "",
            "notes": "",
        })
        k += interval_m

    cs_pts = _select_straight_cs_stations(pts, cum, to_s, km_s, km_e, count=5)

    cl_coords = []
    kk = km_s
    while kk <= km_e + 0.01:
        la, lo, _ = interp_at_s(pts, cum, to_s(kk))
        cl_coords.append([lo, la])
        kk += 25.0
    geojson_features.insert(0, {
        "type": "Feature",
        "properties": {
            "kind": "centerline",
            "route": route,
            "control": control,
            "km_range": f"{fmt_km(km_s)}-{fmt_km(km_e)}",
            "cal_mode": cal["mode"],
        },
        "geometry": {"type": "LineString", "coordinates": cl_coords},
    })

    for idx, cp in enumerate(cs_pts, 1):
        perp_l = (cp["bearing"] - 90.0) % 360.0
        perp_r = (cp["bearing"] + 90.0) % 360.0
        llat, llon = offset_latlon(cp["lat"], cp["lon"], perp_l, 25.0)
        rlat, rlon = offset_latlon(cp["lat"], cp["lon"], perp_r, 25.0)
        rev = (cp["bearing"] + 180.0) % 360.0
        cp["transect_id"] = f"T{idx}"
        cp["sat_url_z21"] = satellite_url(cp["lat"], cp["lon"], 21)
        cp["sv_url_fwd"] = street_view_url(cp["lat"], cp["lon"], cp["bearing"], pitch=-12, fov=80)
        cp["sv_url_rev"] = street_view_url(cp["lat"], cp["lon"], rev, pitch=-12, fov=80)
        cp["sv_check_note"] = "Check BOTH fwd & rev SV (reject hatched flares, checkpoints, driveways, side-track snaps)."
        cp["perp_line_50m"] = {"left": [llat, llon], "right": [rlat, rlon]}
        geojson_features.append({
            "type": "Feature",
            "properties": {
                "kind": "transect_90deg",
                "id": f"T{idx}",
                "km": cp["km"],
                "cal_mode": cal["mode"],
                "turn_60m_deg": cp["turn_60m_deg"],
                "tangent_ok": cp["is_tangent_ok"],
            },
            "geometry": {"type": "LineString", "coordinates": [[llon, llat], [rlon, rlat]]},
        })

    out_dir.mkdir(parents=True, exist_ok=True)
    row_m = lookup_row_from_db(route, control, (km_s + km_e) / 2.0)

    plan = {
        "route": route,
        "control": control,
        "km_start": fmt_km(km_s),
        "km_end": fmt_km(km_e),
        "length_m": round(km_e - km_s, 1),
        "gis_meta": meta,
        "calibration": cal,
        "roadnet_km_check": {
            "wfs_query_pad_m": wfs_pad_m,
            "roadnet_minus_gis_median_m": rn_minus_gis_med,
            "roadnet_minus_phys_median_m": rn_minus_phys_med,
            "in_scope_priority_count": sum(1 for h in priority_sv if h["in_project_scope_est"]),
            "out_of_scope_priority_count": sum(1 for h in priority_sv if not h["in_project_scope_est"]),
            "warning": rn_km_warn,
        },
        "row_total_m_db": row_m,
        "roadnet_aadt": rn_aadt,
        "roadnet_lanes": rn_lanes,
        "cross_section_transects": cs_pts,
        "priority_hotspot_sv_count": len(priority_sv),
        "priority_hotspots": priority_sv,
        "all_hotspots": all_hotspots_out,
        "coverage_station_count": len(coverage_rows),
        "hotspot_counts": hotspot_counts_override or {k: len(v) for k, v in rn_hotspots.items()},
    }

    (out_dir / "survey_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "transects.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": geojson_features}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with open(out_dir / "coverage_template.csv", "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(coverage_rows[0].keys()))
        w.writeheader()
        w.writerows(coverage_rows)
    with open(out_dir / "soft_spots_template.csv", "w", encoding="utf-8-sig", newline="") as fh:
        fn = ["id", "class", "km", "side", "roadnet_metric", "length_low_m", "length_high_m", "width_low_m", "width_high_m", "image_date", "sv_url", "notes"]
        w = csv.DictWriter(fh, fieldnames=fn)
        w.writeheader()
        w.writerows(soft_spot_rows)

    first_lane = rn_lanes[0] if rn_lanes else {}
    cs_tmpl = {
        "project": {"route": route, "control": control, "km": f"{fmt_km(km_s)} - {fmt_km(km_e)}"},
        "roadnet": {
            "aadt": rn_aadt.get("aadt"),
            "lane_count": first_lane.get("lane_count"),
            "lane_count_geoserver": first_lane.get("lane_count_geoserver"),
            "pave_width_m": first_lane.get("pave_width_m"),
            "shoulder_left_m": first_lane.get("shoulder_left_m"),
            "shoulder_right_m": first_lane.get("shoulder_right_m"),
            "divide_width_m": first_lane.get("divide_width_m") or 0,
        },
        "row_total_m": row_m,
        "street_view_verified": False,
        "satellite_transects": [
            {
                "id": cp["transect_id"],
                "km": cp["km"],
                "lat": cp["lat"],
                "lon": cp["lon"],
                "cal_mode": cal["mode"],
                "lane_count": None,
                "shoulder_left_m": None,
                "shoulder_right_m": None,
                "shoulder_surface_left": "",
                "shoulder_surface_right": "",
                "median_m": 0,
                "total_paved_m": None,
                "flare_or_obstruction": "",
                "imagery_date": "",
                "source": "Google Maps 21z Measure distance",
            }
            for cp in cs_pts
        ],
    }
    (out_dir / "cs_baseline_input_template.json").write_text(json.dumps(cs_tmpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return plan


def run_offline_test() -> int:
    assert fmt_km(parse_km("41+385")) == "41+385"
    assert abs(bearing_deg(16.0, 104.0, 16.001, 104.0) - 0.0) < 0.5
    assert abs(bearing_deg(16.0, 104.0, 16.0, 104.001) - 90.0) < 0.5
    la, lo = offset_latlon(16.2695, 104.9734, 90.0, 25.0)
    assert abs(haversine_m(16.2695, 104.9734, la, lo) - 25.0) < 0.5

    meta2116, pts2116, cum2116 = load_centerline("2116", 160750, 162000)
    assert meta2116["road_code"] and len(pts2116) > 2 and cum2116[-1] > 1000

    # Verify physical KM post calibration on ทล.2034 (42, 43, 44 from GIS_milestone_review_4_projects.md)
    meta2034, pts2034, cum2034 = load_centerline("2034", 41385, 44500)
    phys_anchors = [
        {"km": "42+000", "km_m": 42000.0, "lat": 16.2606341, "lon": 104.9828143, "source": "sv_2025-04"},
        {"km": "43+000", "km_m": 43000.0, "lat": 16.2544583, "lon": 104.9894274, "source": "sv_2025-04"},
        {"km": "44+000", "km_m": 44000.0, "lat": 16.2469934, "lon": 104.9941476, "source": "sv_2015-03"},
    ]
    _, to_k_phys, cal = build_calibration(pts2034, cum2034, meta2034["km_start"], meta2034["km_end"], 41385, 44500, phys_anchors)
    assert cal["mode"] == "ANCHORED_PIECEWISE_MARKERS" and cal["extrapolation_warning"] is not None
    # Verify RN 41+795 checkpoint GPS actually sits around physical ~40+595 (~+1,200 m RN shift!)
    xtrack, s_rn41795, brg_cp = project_latlon_to_s(pts2034, cum2034, 16.2695, 104.9734)
    k_est = to_k_phys(s_rn41795)
    assert xtrack < 10.0 and 40500.0 <= k_est <= 40700.0, (xtrack, k_est)
    # Verify curve bearing fix at 44+020 (must be ~134°, NOT ~163°!)
    x44, _, brg44 = project_latlon_to_s(pts2034, cum2034, 16.2556, 104.9882)
    assert x44 < 10.0 and 130.0 <= brg44 <= 138.0, (x44, brg44)

    print(
        f"OFFLINE TEST OK: 2116 len={meta2116['gis_length_m']}m | "
        f"2034 GIS-PHYS med={cal['gis_minus_marker_median_m']:+.1f}m | "
        f"RN 41+795 checkpoint -> PHYS~{fmt_km(k_est)} (brg@44+020={brg44}°)"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--route")
    ap.add_argument("--control")
    ap.add_argument("--km-start")
    ap.add_argument("--km-end")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--interval", type=int, default=50)
    ap.add_argument("--wfs-pad", type=float, default=1500.0, help="Pad WFS query range (m) to catch shifted Roadnet3 km labels.")
    ap.add_argument("--with-roadnet", action="store_true", help="Pull live Roadnet3 lanes, AADT, and WFS hotspots (uses env/Keychain).")
    ap.add_argument("--from-roadnet-json", type=Path, help="Replay Roadnet3 data offline from an existing survey_plan.json.")
    ap.add_argument("--anchor", action="append", default=[], type=parse_anchor_arg, help="Verified physical กม. post anchor km,lat,lon (repeatable).")
    ap.add_argument("--offline-test", action="store_true")
    args = ap.parse_args()
    if args.offline_test:
        return run_offline_test()
    if not all((args.route, args.control, args.km_start, args.km_end, args.out)):
        ap.error("Provide --route, --control, --km-start, --km-end, and --out (or --offline-test).")
    plan = generate_plan(
        args.route,
        args.control,
        args.km_start,
        args.km_end,
        args.out,
        interval_m=args.interval,
        with_roadnet=args.with_roadnet,
        from_roadnet_json=args.from_roadnet_json,
        manual_anchors=args.anchor or None,
        wfs_pad_m=args.wfs_pad,
    )
    print(json.dumps({
        "out_dir": str(args.out),
        "calibration_mode": plan["calibration"]["mode"],
        "gis_minus_marker_median_m": plan["calibration"].get("gis_minus_marker_median_m"),
        "roadnet_km_check": plan["roadnet_km_check"],
        "coverage_stations": plan["coverage_station_count"],
        "cs_transects": len(plan["cross_section_transects"]),
        "hotspot_counts": plan["hotspot_counts"],
        "roadnet_aadt": plan["roadnet_aadt"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
