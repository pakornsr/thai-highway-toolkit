#!/usr/bin/env python3
"""Validate & assemble a Cross-Section Baseline JSON from Roadnet3, satellite transects, and DOH standards.

Usage:
  python3 build_cs_baseline.py input.json [--out output.json]
  python3 build_cs_baseline.py --offline-test
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any

# General DOH design reference bands (sanity checks only; verify current Standard Drawing before final design).
STANDARD_LANE_CANDIDATES = (3.00, 3.25, 3.50, 3.60)
STANDARD_SHOULDER_CANDIDATES = (1.00, 1.50, 2.00, 2.50, 3.00)
SNAP_TOLERANCE_M = 0.35
VARIES_SPREAD_M = 0.50


def classify_highway_by_aadt(aadt: float | None) -> dict[str, Any]:
    if aadt is None:
        return {"class": "UNKNOWN", "typical_lane_m": 3.50, "typical_shoulder_outer_m": (1.50, 2.50)}
    if aadt > 8000:
        return {"class": "Special / Motorway or Multi-lane", "typical_lane_m": 3.50, "typical_shoulder_outer_m": (2.50, 3.00)}
    if aadt >= 4000:
        return {"class": "Class 1", "typical_lane_m": 3.50, "typical_shoulder_outer_m": (2.50, 2.50)}
    if aadt >= 2000:
        return {"class": "Class 2", "typical_lane_m": 3.50, "typical_shoulder_outer_m": (1.50, 2.50)}
    if aadt >= 1000:
        return {"class": "Class 3", "typical_lane_m": 3.25, "typical_shoulder_outer_m": (1.50, 2.00)}
    if aadt >= 300:
        return {"class": "Class 4", "typical_lane_m": 3.00, "typical_shoulder_outer_m": (1.00, 1.50)}
    return {"class": "Class 5", "typical_lane_m": 3.00, "typical_shoulder_outer_m": (1.00, 1.00)}


def nearest_standard(val: float | None, candidates: tuple[float, ...]) -> dict[str, Any] | None:
    if val is None:
        return None
    best = min(candidates, key=lambda c: abs(c - val))
    delta = val - best
    return {
        "measured_m": round(val, 2),
        "nearest_standard_m": best,
        "delta_m": round(delta, 2),
        "within_snap_tol": abs(delta) <= SNAP_TOLERANCE_M,
    }


def _stat(vals: list[float]) -> dict[str, Any] | None:
    if not vals:
        return None
    mn, mx = min(vals), max(vals)
    spread = mx - mn
    return {
        "n": len(vals),
        "mean_m": round(statistics.mean(vals), 2),
        "min_m": round(mn, 2),
        "max_m": round(mx, 2),
        "spread_m": round(spread, 2),
        "or_varies": spread > VARIES_SPREAD_M,
    }


def build_baseline(inp: dict[str, Any]) -> dict[str, Any]:
    flags: list[str] = []
    warnings: list[str] = []

    rn = inp.get("roadnet") or {}
    aadt = rn.get("aadt")
    cls_info = classify_highway_by_aadt(float(aadt) if aadt is not None else None)
    rn_lanes = rn.get("lane_count")
    rn_gs_lanes = rn.get("lane_count_geoserver")
    rn_lane_w = rn.get("pave_width_m")
    rn_sh_l = rn.get("shoulder_left_m")
    rn_sh_r = rn.get("shoulder_right_m")
    rn_med = rn.get("divide_width_m") or 0.0
    row_m = inp.get("row_total_m")

    if rn_lanes is not None and rn_gs_lanes is not None and rn_lanes != rn_gs_lanes:
        flags.append(f"ROADNET_LANE_MISMATCH: lane_count={rn_lanes} vs geoserver={rn_gs_lanes}")
    if rn_lane_w is not None and (rn_lane_w < 2.75 or rn_lane_w > 4.0):
        flags.append(f"ROADNET_PAVE_WIDTH_ANOMALY: {rn_lane_w}m")
    if rn_lane_w is None:
        warnings.append("Roadnet3 pave_width missing — relying on satellite transects.")
    if rn_sh_l is None and rn_sh_r is None:
        warnings.append("Roadnet3 shoulder widths missing — relying on satellite transects.")

    # Aggregate satellite transects (exclude flares / checkpoints / shadows from typical mean!)
    all_transects = inp.get("satellite_transects") or []
    transects: list[dict[str, Any]] = []
    excluded_transects: list[dict[str, Any]] = []
    for t in all_transects:
        reason = (t.get("flare_or_obstruction") or "").strip()
        if t.get("exclude_from_typical") or reason:
            excluded_transects.append({"id": t.get("id"), "km": t.get("km"), "reason": reason or "exclude_from_typical"})
        else:
            transects.append(t)

    if excluded_transects:
        warnings.append(
            f"Excluded {len(excluded_transects)} non-typical transect(s) from width mean/spread: "
            + ", ".join(f"{e.get('km') or e.get('id')} ({e['reason']})" for e in excluded_transects)
        )

    sat_total = _stat([float(t["total_paved_m"]) for t in transects if t.get("total_paved_m") is not None])
    sat_sh_l = _stat([float(t["shoulder_left_m"]) for t in transects if t.get("shoulder_left_m") is not None])
    sat_sh_r = _stat([float(t["shoulder_right_m"]) for t in transects if t.get("shoulder_right_m") is not None])
    sat_med = _stat([float(t["median_m"]) for t in transects if t.get("median_m") is not None])
    sat_lane_counts = sorted({int(t["lane_count"]) for t in transects if t.get("lane_count") is not None})
    sh_surf_l = sorted({str(t["shoulder_surface_left"]).strip() for t in transects if t.get("shoulder_surface_left")})
    sh_surf_r = sorted({str(t["shoulder_surface_right"]).strip() for t in transects if t.get("shoulder_surface_right")})

    if len(transects) < 3:
        warnings.append(f"Only {len(transects)} usable typical satellite transect(s); recommend >= 3 clean perpendicular transects.")
    if sat_lane_counts and rn_lanes is not None and sat_lane_counts != [int(rn_lanes)]:
        flags.append(f"LANE_COUNT_DISAGREES: satellite={sat_lane_counts} vs roadnet={rn_lanes}")
    if sat_total and sat_total["or_varies"]:
        flags.append(f"OR_VARIES_TOTAL_WIDTH: spread={sat_total['spread_m']}m ({sat_total['min_m']}-{sat_total['max_m']}m)")

    # Derive implied lane width from satellite if carriageway & shoulders are present
    implied_lane_w = None
    eff_lanes = sat_lane_counts[0] if len(sat_lane_counts) == 1 else rn_lanes
    if sat_total and eff_lanes and eff_lanes > 0:
        sh_l_val = sat_sh_l["mean_m"] if sat_sh_l else (rn_sh_l or 0.0)
        sh_r_val = sat_sh_r["mean_m"] if sat_sh_r else (rn_sh_r or 0.0)
        med_val = sat_med["mean_m"] if sat_med else rn_med
        cw = sat_total["mean_m"] - sh_l_val - sh_r_val - med_val
        if cw > 0:
            implied_lane_w = cw / eff_lanes

    implied_lane_check = nearest_standard(implied_lane_w, STANDARD_LANE_CANDIDATES)
    if implied_lane_w is not None and rn_lane_w is not None:
        if abs(implied_lane_w - float(rn_lane_w)) > SNAP_TOLERANCE_M:
            flags.append(
                f"ROADNET_VS_SATELLITE_LANE_WIDTH_DIFF: satellite_implied={implied_lane_w:.2f}m/lane vs roadnet={float(rn_lane_w):.2f}m/lane"
            )

    # Roadnet theoretical total paved width (if Roadnet has pave_width)
    rn_theoretical_total = None
    if rn_lanes and rn_lane_w:
        rn_theoretical_total = round(
            rn_lanes * rn_lane_w + (rn_sh_l or 0.0) + (rn_sh_r or 0.0) + rn_med, 2
        )

    # Check R.O.W. clearance (simple check: paved total + 2 × 2.0m basic slope/drain allowance)
    footprint_ref = sat_total["max_m"] if sat_total else rn_theoretical_total
    row_check = None
    if row_m is not None and footprint_ref is not None:
        side_allow = float(inp.get("side_slope_allowance_total_m", 4.0))
        needed = round(footprint_ref + side_allow, 2)
        ok_row = needed <= float(row_m)
        row_check = {
            "row_total_m": float(row_m),
            "paved_max_m": footprint_ref,
            "with_slope_allowance_m": needed,
            "fits_row": ok_row,
        }
        if not ok_row:
            flags.append(f"ROW_CONFLICT: {needed}m (incl. allowance) > ROW {row_m}m")

    # Determine honest confidence status
    sv_verified = bool(inp.get("street_view_verified"))
    if flags:
        status = "FIELD_REQUIRED"
    elif sv_verified and sat_total and len(transects) >= 3:
        status = "PROVISIONAL_SV"
    else:
        status = "CONCEPT_SAT_ONLY"

    return {
        "project": inp.get("project") or {},
        "status": status,
        "highway_class_ref": cls_info,
        "recommended_cross_slope": {
            "travelled_way_pct": 2.0,
            "shoulder_pct": "3.0-4.0",
            "side_slope_note": "1:1.5 to 1:2 (cut/fill) or 1:4 foreslope; verify by survey",
        },
        "roadnet_summary": {
            "lane_count": rn_lanes,
            "lane_count_geoserver": rn_gs_lanes,
            "pave_width_m": rn_lane_w,
            "shoulder_left_m": rn_sh_l,
            "shoulder_right_m": rn_sh_r,
            "divide_width_m": rn_med,
            "theoretical_total_m": rn_theoretical_total,
        },
        "satellite_summary": {
            "transect_count_total": len(all_transects),
            "transect_count": len(transects),
            "excluded_transects": excluded_transects,
            "lane_counts_seen": sat_lane_counts,
            "total_paved": sat_total,
            "shoulder_left": sat_sh_l,
            "shoulder_right": sat_sh_r,
            "shoulder_surface_left": sh_surf_l,
            "shoulder_surface_right": sh_surf_r,
            "median": sat_med,
            "implied_lane_width_check": implied_lane_check,
        },
        "shoulder_checks": {
            "left": nearest_standard(sat_sh_l["mean_m"] if sat_sh_l else rn_sh_l, STANDARD_SHOULDER_CANDIDATES),
            "right": nearest_standard(sat_sh_r["mean_m"] if sat_sh_r else rn_sh_r, STANDARD_SHOULDER_CANDIDATES),
        },
        "row_check": row_check,
        "flags": flags,
        "warnings": warnings,
        "drawing_disclaimer": "รูปตัดเบื้องต้นอ้างอิง Roadnet3 + ภาพดาวเทียม ยังไม่ได้สำรวจระดับและชั้นทางจริง (ไม่ถือเป็นแบบก่อสร้างสุดท้าย)",
    }


def run_offline_test() -> int:
    # Case 1: Clean 2-lane 2116-0402 with 3 consistent satellite transects + SV verified -> PROVISIONAL_SV
    c1 = build_baseline({
        "project": {"route": "2116", "control": "0402", "km": "160+750 - 162+000"},
        "roadnet": {"aadt": 2202, "lane_count": 2, "lane_count_geoserver": 2, "pave_width_m": 3.5, "divide_width_m": 0},
        "row_total_m": 30.0,
        "street_view_verified": True,
        "satellite_transects": [
            {"km": "160+900", "lane_count": 2, "shoulder_left_m": 1.5, "shoulder_right_m": 1.5, "total_paved_m": 10.1},
            {"km": "161+350", "lane_count": 2, "shoulder_left_m": 1.5, "shoulder_right_m": 1.5, "total_paved_m": 10.0},
            {"km": "161+850", "lane_count": 2, "shoulder_left_m": 1.6, "shoulder_right_m": 1.5, "total_paved_m": 10.2},
        ],
    })
    assert c1["status"] == "PROVISIONAL_SV", c1
    assert c1["highway_class_ref"]["class"] == "Class 2", c1
    assert c1["satellite_summary"]["implied_lane_width_check"]["nearest_standard_m"] == 3.50, c1

    # Case 2: Anomaly in Roadnet3 (0212-0401 Conc. pave_width=4.75) -> FIELD_REQUIRED
    c2 = build_baseline({
        "project": {"route": "0212", "control": "0401", "km": "423+998 - 424+198"},
        "roadnet": {"aadt": 14398, "lane_count": 4, "lane_count_geoserver": 4, "pave_width_m": 4.75, "shoulder_left_m": 3.4, "shoulder_right_m": 3.4, "divide_width_m": 4.2},
        "row_total_m": 60.0,
    })
    assert c2["status"] == "FIELD_REQUIRED", c2
    assert any("ANOMALY" in f for f in c2["flags"]), c2["flags"]

    # Case 3: Lane mismatch + OR VARIES -> FIELD_REQUIRED
    c3 = build_baseline({
        "project": {"route": "2034", "control": "0102", "km": "31+500 - 33+700"},
        "roadnet": {"aadt": 2053, "lane_count": 6, "lane_count_geoserver": 4, "divide_width_m": 4.0},
        "satellite_transects": [
            {"km": "31+600", "lane_count": 4, "total_paved_m": 21.0},
            {"km": "32+500", "lane_count": 4, "total_paved_m": 22.2},
        ],
    })
    assert c3["status"] == "FIELD_REQUIRED", c3
    assert any("ROADNET_LANE_MISMATCH" in f for f in c3["flags"])
    assert any("LANE_COUNT_DISAGREES" in f for f in c3["flags"])
    assert any("OR_VARIES" in f for f in c3["flags"])

    # Case 4: ROW conflict -> FIELD_REQUIRED
    c4 = build_baseline({
        "roadnet": {"aadt": 12000, "lane_count": 4, "lane_count_geoserver": 4, "pave_width_m": 3.5, "shoulder_left_m": 2.5, "shoulder_right_m": 2.5, "divide_width_m": 4.2},
        "row_total_m": 25.0,
    })
    assert c4["row_check"]["fits_row"] is False and c4["status"] == "FIELD_REQUIRED"

    # Case 5: Flare / hatched widening transect excluded cleanly (like 2116-0402 161+425!)
    c5 = build_baseline({
        "project": {"route": "2116", "control": "0402", "km": "160+750 - 162+000"},
        "roadnet": {"aadt": 2202, "lane_count": 2, "lane_count_geoserver": 2, "pave_width_m": 3.5, "divide_width_m": 0},
        "row_total_m": 20.0,
        "street_view_verified": True,
        "satellite_transects": [
            {"id": "T1", "km": "160+850", "lane_count": 2, "shoulder_left_m": 1.5, "shoulder_right_m": 1.5, "shoulder_surface_left": "paved_ac", "shoulder_surface_right": "paved_ac", "total_paved_m": 10.0},
            {"id": "T2", "km": "161+250", "lane_count": 2, "shoulder_left_m": 1.5, "shoulder_right_m": 1.5, "shoulder_surface_left": "paved_ac", "shoulder_surface_right": "paved_ac", "total_paved_m": 10.1},
            {"id": "T3", "km": "161+425", "lane_count": 2, "shoulder_left_m": 1.6, "shoulder_right_m": 2.4, "total_paved_m": 11.0, "flare_or_obstruction": "hatched_widening_flare"},
            {"id": "T4", "km": "161+500", "lane_count": 2, "shoulder_left_m": 1.5, "shoulder_right_m": 1.5, "shoulder_surface_left": "paved_ac", "shoulder_surface_right": "paved_ac", "total_paved_m": 10.0},
        ],
    })
    assert c5["status"] == "PROVISIONAL_SV", c5
    assert c5["satellite_summary"]["transect_count"] == 3
    assert len(c5["satellite_summary"]["excluded_transects"]) == 1
    assert c5["satellite_summary"]["total_paved"]["mean_m"] == 10.03, c5
    assert c5["satellite_summary"]["shoulder_surface_left"] == ["paved_ac"]

    # Case 6: Real 2116-0402 satellite anomaly (8.0m total vs Roadnet3 3.50m/lane -> FIELD_REQUIRED!)
    c6 = build_baseline({
        "project": {"route": "2116", "control": "0402", "km": "160+750 - 162+000"},
        "roadnet": {"aadt": 2202, "lane_count": 2, "lane_count_geoserver": 2, "pave_width_m": 3.5, "divide_width_m": 0},
        "row_total_m": 20.0,
        "street_view_verified": True,
        "satellite_transects": [
            {"id": "T1", "km": "160+850", "lane_count": 2, "shoulder_left_m": 0.97, "shoulder_right_m": 0.98, "shoulder_surface_left": "paved_ac", "shoulder_surface_right": "paved_ac", "total_paved_m": 8.02},
            {"id": "T2", "km": "161+250", "lane_count": 2, "shoulder_left_m": 1.02, "shoulder_right_m": 1.09, "shoulder_surface_left": "paved_ac", "shoulder_surface_right": "paved_ac", "total_paved_m": 8.06},
            {"id": "T3", "km": "161+425", "lane_count": 2, "shoulder_left_m": 1.6, "shoulder_right_m": 2.4, "total_paved_m": 11.0, "flare_or_obstruction": "hatched_widening_flare"},
            {"id": "T4", "km": "161+500", "lane_count": 2, "shoulder_left_m": 1.03, "shoulder_right_m": 1.02, "shoulder_surface_left": "paved_ac", "shoulder_surface_right": "paved_ac", "total_paved_m": 7.85},
        ],
    })
    assert c6["status"] == "FIELD_REQUIRED", c6
    assert any("LANE_WIDTH_DIFF" in f for f in c6["flags"]), c6["flags"]

    print("OFFLINE TESTS PASSED (6 scenarios)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input_json", nargs="?", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--offline-test", action="store_true")
    args = ap.parse_args()
    if args.offline_test:
        return run_offline_test()
    if not args.input_json:
        ap.print_help()
        return 2
    data = json.loads(args.input_json.read_text(encoding="utf-8"))
    out = build_baseline(data)
    text = json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"Saved baseline -> {args.out} (status={out['status']})")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
