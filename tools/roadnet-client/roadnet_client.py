#!/usr/bin/env python3
"""Read-only CLI client for Thailand Department of Highways (DOH) Roadnet3.

Supports AADT/%HV, 1-km IRI/Rutting/MPD graph data, point-level WFS hotspots
(IRI > 3.5, Rutting > 15 mm, MPD, 5-year accidents), route multi-year averages,
assets, curves, and survey years for any DOH highway district (`--district` or `ROADNET_DISTRICT`).

Zero plaintext credentials are ever stored in code or logs.
Auth order: env ROADNET_USER/ROADNET_PASS -> macOS Keychain -> hidden getpass prompt.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import lxml.html as lxml_html
import requests

BASE_URL = "https://roadnet3.doh.go.th"
DEFAULT_DISTRICT_CODE = os.environ.get("ROADNET_DISTRICT", "").strip()
KEYCHAIN_SERVICE = "roadnet3.doh.go.th"
DEFAULT_SECTIONS_FILE = Path(os.environ.get("ROADNET_SECTIONS_FILE", "sections.json"))

WFS_LAYERS = {
    "iri": "roadnet:23_layer_geoserver_value_iri",
    "rutting": "roadnet:23_layer_geoserver_value_rutt",
    "mpd": "roadnet:23_layer_geoserver_value_mpd",
    "accidents": "roadnet:v_acccase",
}
SURFACE_LANE_LAYER = "roadnet:surface_lane"


def parse_km_meters(km_str: Any) -> float | None:
    """Parse '42+0450000000000017', '49+4699999999999989', '42+045', or '42045' into meters."""
    if km_str is None:
        return None
    txt = str(km_str).strip().replace(",", "")
    if not txt:
        return None
    if "+" in txt:
        left, right = txt.split("+", 1)
        # Roadnet3 WFS omits the decimal point in float meter strings (e.g. '42+0450000000000017').
        if "." not in right and right.isdigit() and len(right) > 3:
            right = f"{right[:3]}.{right[3:]}"
        try:
            return int(float(left)) * 1000.0 + float(right)
        except ValueError:
            return None
    try:
        return float(txt)
    except ValueError:
        return None


def format_km(meters: float | None) -> str:
    if meters is None:
        return "-"
    rounded = int(round(meters))
    sign = "-" if rounded < 0 else ""
    rounded = abs(rounded)
    return f"{sign}{rounded // 1000}+{rounded % 1000:03d}"


def normalize_route(route: str) -> list[str]:
    r = str(route).strip()
    cands = [r]
    stripped = r.lstrip("0")
    if stripped and stripped not in cands:
        cands.append(stripped)
    if stripped and stripped.isdigit() and len(stripped) < 4:
        padded = stripped.zfill(4)
        if padded not in cands:
            cands.append(padded)
    return cands


def _keychain_get_user() -> str | None:
    if not Path("/usr/bin/security").exists():
        return None
    proc = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        if '"acct"<blob>=' in line:
            part = line.split("=", 1)[1].strip()
            return part[1:-1] if part.startswith('"') and part.endswith('"') else part
    return None


def _keychain_get_creds() -> tuple[str, str] | None:
    user = _keychain_get_user()
    if not user:
        return None
    proc = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", user, "-w"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return None
    pw = proc.stdout.rstrip("\r\n")
    return (user, pw) if pw else None


def _keychain_save(user: str, pw: str) -> None:
    if not Path("/usr/bin/security").exists():
        raise RuntimeError("macOS /usr/bin/security not available.")
    q = lambda v: '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    cmd = f"add-generic-password -U -s {q(KEYCHAIN_SERVICE)} -a {q(user)} -w {q(pw)}\n"
    proc = subprocess.run(["/usr/bin/security", "-i"], input=cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError("Failed to save Roadnet3 credentials to macOS Keychain.")


def resolve_creds(prompt_if_missing: bool = True) -> tuple[str, str, str]:
    eu = os.environ.get("ROADNET_USER", "").strip()
    ep = os.environ.get("ROADNET_PASS", "")
    if eu and ep:
        return eu, ep, "env"
    kc = _keychain_get_creds()
    if kc:
        return kc[0], kc[1], "keychain"
    if not prompt_if_missing:
        raise RuntimeError("No Roadnet3 credentials found (env ROADNET_USER/ROADNET_PASS or Keychain).")
    user = input("Roadnet3 Username: ").strip()
    pw = getpass.getpass("Roadnet3 Password (hidden): ")
    if not user or not pw:
        raise RuntimeError("Username and password must be non-empty.")
    return user, pw, "prompt"


def login_session(prompt_if_missing: bool = True) -> tuple[requests.Session, str]:
    user, pw, src = resolve_creds(prompt_if_missing=prompt_if_missing)
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    r0 = s.get(BASE_URL + "/", timeout=25)
    r0.raise_for_status()
    forms = lxml_html.fromstring(r0.text).xpath('//form[@id="user-login"]')
    if not forms:
        raise RuntimeError("Could not find Drupal #user-login form on Roadnet3.")
    payload = {i.get("name"): i.get("value", "") for i in forms[0].xpath(".//input[@name]") if i.get("name")}
    payload["name"] = user
    payload["pass"] = pw
    try:
        r1 = s.post(BASE_URL + "/?destination=home", data=payload, timeout=25, allow_redirects=True)
    finally:
        payload.clear()
        pw = ""
    if "/home" not in r1.url and "logout" not in r1.text.lower() and "ออกจากระบบ" not in r1.text:
        raise RuntimeError("Roadnet3 login failed (check credentials or account status).")
    return s, src


def lookup_section(s: requests.Session, route: str, control: str, district_code: str = "") -> dict[str, Any]:
    rcands = normalize_route(route)
    ctrl = str(control).strip().zfill(4)
    dcode = str(district_code or DEFAULT_DISTRICT_CODE).strip()
    matches: list[dict[str, Any]] = []
    for kw in (f"{rcands[-1]}{ctrl}", f"{rcands[0]}{ctrl}", rcands[0]):
        data = s.post(f"{BASE_URL}/ajax/search-highway/", data={
            "keyword": kw, "department": dcode, "lane": "", "pavement": "",
            "provcode": "", "checkpavement": "", "checkpolygon": "", "budget": "", "plancode": "",
        }, timeout=25).json() or {}
        for rg in (data.get("roadgroup") or []):
            for c in (rg.get("consec") or []):
                if (not dcode or str(c.get("dcode")) == dcode) and str(c.get("csno")).startswith(ctrl[:4]):
                    c = dict(c)
                    c["rid"] = data.get("rid")
                    c["rname"] = data.get("rname")
                    matches.append(c)
        if matches:
            break
    if not matches:
        raise ValueError(f"Section {route}-{ctrl} not found (district={dcode or 'any'}).")
    primary = matches[0]
    primary["_all_part_ids"] = [m.get("section_part_id") for m in matches]
    return primary


def fetch_wfs_hotspots(
    s: requests.Session,
    route: str,
    control: str,
    km_start_m: float | None = None,
    km_end_m: float | None = None,
    max_features: int = 500,
) -> dict[str, list[dict[str, Any]]]:
    rcands = normalize_route(route)
    route_expr = " OR ".join(f"route='{r}'" for r in rcands)
    cql = f"({route_expr}) AND control='{str(control).strip().zfill(4)}'"
    out: dict[str, list[dict[str, Any]]] = {}
    for key, layer in WFS_LAYERS.items():
        r = s.get(f"{BASE_URL}/geoserver/roadnet/ows", params={
            "service": "WFS", "version": "1.0.0", "request": "GetFeature",
            "typeName": layer, "outputFormat": "application/json",
            "maxFeatures": str(max_features), "CQL_FILTER": cql,
        }, timeout=30)
        items: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        if r.status_code == 200 and r.text.strip().startswith("{"):
            for feat in (r.json().get("features") or []):
                props = feat.get("properties") or {}
                km_m = parse_km_meters(props.get("km"))
                if km_start_m is not None and km_m is not None and km_m < km_start_m:
                    continue
                if km_end_m is not None and km_m is not None and km_m > km_end_m:
                    continue
                km_lbl = format_km(km_m)
                dedupe_key = (
                    km_lbl,
                    props.get("detail_type"),
                    props.get("year"),
                    props.get("iri"),
                    props.get("rutting"),
                    props.get("texture"),
                    props.get("dead"),
                )
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                coords = (feat.get("geometry") or {}).get("coordinates") or [None, None]
                items.append({
                    "km": km_lbl,
                    "km_m": round(km_m, 1) if km_m is not None else None,
                    "detail_type": props.get("detail_type"),
                    "year": props.get("year"),
                    "iri": props.get("iri"),
                    "rutting": props.get("rutting"),
                    "texture": props.get("texture"),
                    "dead": props.get("dead"),
                    "status": props.get("detail_rutting") or props.get("detail_iri"),
                    "lon": coords[0],
                    "lat": coords[1],
                })
        items.sort(key=lambda x: (x["km_m"] or 0, x["year"] or 0))
        out[key] = items
    return out


def cmd_section(args: argparse.Namespace) -> int:
    s, src = login_session(prompt_if_missing=not args.non_interactive)
    sec = lookup_section(s, args.route, args.control, district_code=args.district)
    part_id = sec["section_part_id"]
    csid = sec["csid"]
    dcode = str(args.district or sec.get("dcode") or DEFAULT_DISTRICT_CODE).strip()

    aadt_data = s.get(f"{BASE_URL}/ajax/get-aadt/{part_id}/{dcode}", timeout=20).json() or {}
    graph_data = s.get(f"{BASE_URL}/ajax/get-graph-data/{part_id}", timeout=20).json() or {}
    asset_data = s.get(f"{BASE_URL}/ajax/get-asset/summary", params={"csid": part_id, "dcode": dcode}, timeout=20).json() or {}
    curve_data = s.get(f"{BASE_URL}/ajax/get-curve-items/{part_id}", timeout=20).json() or {}
    survey_data = s.post(f"{BASE_URL}/ajax/survey_detail/{csid}", timeout=20).json() or {}

    result = {
        "auth_source": src,
        "section": sec,
        "aadt": aadt_data.get("result") or [],
        "graph_status": graph_data.get("status"),
        "graph_rows_count": sum(len(v) for v in (graph_data.get("data") or {}).values() if isinstance(v, list)) if isinstance(graph_data.get("data"), dict) else 0,
        "graph_data": graph_data.get("data") if args.json else None,
        "assets": asset_data.get("result") or [],
        "curve_count": len(((curve_data.get("result") or {}).get("curve_list")) or []),
        "survey_roadnet_years": list((survey_data.get("roadnet") or {}).keys()) if isinstance(survey_data.get("roadnet"), dict) else [],
        "survey_miis_years": list((survey_data.get("miis") or {}).keys()) if isinstance(survey_data.get("miis"), dict) else [],
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print(f"=== ทล.{sec.get('roadno')} ตอน {sec.get('csno')} ({sec.get('csname')}) ===")
    print(f"IDs: rid={sec.get('rid')} | csid={csid} | section_part_id={part_id} (all={sec.get('_all_part_ids')}) | กม. {format_km(parse_km_meters(sec.get('start')))} - {format_km(parse_km_meters(sec.get('end')))} ({sec.get('length')} กม.)")
    if len(result["aadt"]) >= 15:
        print(f"AADT: {result['aadt'][13].get('volume')} คัน/วัน | %HV (*hvtot): {result['aadt'][14].get('volume')}%")
        veh = ", ".join(f"{r.get('veh_cat_code')}={r.get('volume')}" for r in result["aadt"][:13])
        print(f"  จำแนกประเภทรถ: {veh}")
    else:
        print("AADT: ไม่มีข้อมูล")
    print(f"Graph (IRI/Rut/MPD): status={result['graph_status']} rows={result['graph_rows_count']}")
    amap = {a["name"].replace("asset_", ""): a["count"] for a in result["assets"]}
    print(f"Assets: {amap} | Curves: {result['curve_count']}")
    print(f"Survey years: roadnet={result['survey_roadnet_years']} | miis={result['survey_miis_years']}")
    return 0


def cmd_hotspots(args: argparse.Namespace) -> int:
    s, _ = login_session(prompt_if_missing=not args.non_interactive)
    km_s = parse_km_meters(args.km_start) if args.km_start else None
    km_e = parse_km_meters(args.km_end) if args.km_end else None
    data = fetch_wfs_hotspots(s, args.route, args.control, km_start_m=km_s, km_end_m=km_e)
    if args.json:
        print(json.dumps({"route": args.route, "control": args.control, "km_start": args.km_start, "km_end": args.km_end, "hotspots": data}, ensure_ascii=False, indent=2))
        return 0
    print(f"=== Roadnet3 WFS Hotspots: ทล.{args.route}-{args.control} ({args.km_start or 'start'} .. {args.km_end or 'end'}) ===")
    for k, items in data.items():
        print(f"[{k.upper()}] {len(items)} จุด")
        for it in items[:20]:
            metric = f"IRI={it['iri']}" if it["iri"] is not None else (
                f"RUT={it['rutting']}mm" if it["rutting"] is not None else (
                    f"MPD={it['texture']}" if it["texture"] is not None else f"dead={it['dead']}"
                )
            )
            print(f"  กม.{it['km']:>8s} | yr={it['year']} | {metric:14s} | {it['status'] or ''} | {it['detail_type'] or ''} | ({it['lat']}, {it['lon']})")
        if len(items) > 20:
            print(f"  ... และอีก {len(items) - 20} จุด (ใส่ --json เพื่อดูครบ)")
    return 0


def cmd_route_summary(args: argparse.Namespace) -> int:
    s, _ = login_session(prompt_if_missing=not args.non_interactive)
    rcands = normalize_route(args.route)
    dcode = str(args.district or DEFAULT_DISTRICT_CODE).strip()
    rid = None
    for kw in rcands:
        data = s.post(f"{BASE_URL}/ajax/search-highway/", data={
            "keyword": kw, "department": dcode, "lane": "", "pavement": "",
            "provcode": "", "checkpavement": "", "checkpolygon": "", "budget": "", "plancode": "",
        }, timeout=20).json() or {}
        if data.get("rid"):
            rid = data["rid"]
            break
    if not rid:
        raise ValueError(f"Route {args.route} not found.")
    out = {}
    for yr in args.years:
        res = s.post(f"{BASE_URL}/ajax/get-roaddetail/{rid}", data={"year": yr}, timeout=20).json() or {}
        out[str(yr)] = res.get("average") or res
    if args.json:
        print(json.dumps({"route": args.route, "rid": rid, "years": out}, ensure_ascii=False, indent=2))
        return 0
    print(f"=== ค่าเฉลี่ยทั้งสายทาง ทล.{args.route} (rid={rid}) ===")
    for yr, avg in out.items():
        print(f"  ปี {yr}: {avg}")
    return 0


def fetch_surface_lanes(
    s: requests.Session,
    route: str,
    control: str,
    km_start_m: float | None = None,
    km_end_m: float | None = None,
) -> list[dict[str, Any]]:
    """Fetch cross-section lane/width/shoulder/median segments from WFS roadnet:surface_lane."""
    rcands = normalize_route(route)
    route_expr = " OR ".join(f"route='{r}'" for r in rcands)
    cql = f"({route_expr}) AND control='{str(control).strip().zfill(4)}'"
    r = s.get(f"{BASE_URL}/geoserver/roadnet/ows", params={
        "service": "WFS", "version": "1.0.0", "request": "GetFeature",
        "typeName": SURFACE_LANE_LAYER, "outputFormat": "application/json",
        "maxFeatures": "200", "CQL_FILTER": cql,
    }, timeout=25)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    if r.status_code == 200 and r.text.strip().startswith("{"):
        for feat in (r.json().get("features") or []):
            p = feat.get("properties") or {}
            ks = float(p["km_start"]) if p.get("km_start") is not None else None
            ke = float(p["km_end"]) if p.get("km_end") is not None else None
            if km_start_m is not None and ke is not None and ke < km_start_m:
                continue
            if km_end_m is not None and ks is not None and ks > km_end_m:
                continue
            sig = (ks, ke, p.get("name_type"), p.get("lane_count"), p.get("pave_width"),
                   p.get("shoulder_width_left"), p.get("shoulder_width_right"), p.get("divide_width"), p.get("surface_name"))
            if sig in seen:
                continue
            seen.add(sig)
            flags: list[str] = []
            lc, lcg = p.get("lane_count"), p.get("lane_count_geoserver")
            pw = p.get("pave_width")
            if lc is not None and lcg is not None and lc != lcg:
                flags.append(f"lane_mismatch:{lc}!={lcg}")
            if pw is None:
                flags.append("pave_width_missing")
            elif float(pw) < 2.75 or float(pw) > 4.0:
                flags.append(f"pave_width_anomaly:{pw}m")
            if p.get("shoulder_width_left") is None and p.get("shoulder_width_right") is None and p.get("shoulder_width") is None:
                flags.append("shoulder_missing")
            rows.append({
                "km_start": format_km(ks),
                "km_end": format_km(ke),
                "km_start_m": ks,
                "km_end_m": ke,
                "name_type": p.get("name_type"),
                "lane_count": lc,
                "lane_count_geoserver": lcg,
                "pave_width_m": pw,
                "shoulder_left_m": p.get("shoulder_width_left"),
                "shoulder_right_m": p.get("shoulder_width_right"),
                "shoulder_m": p.get("shoulder_width"),
                "divide_road": p.get("divide_road"),
                "divide_width_m": p.get("divide_width"),
                "row_width_m": p.get("row_width"),
                "surface_name": p.get("surface_name"),
                "flags": flags,
            })
    rows.sort(key=lambda x: (x["km_start_m"] or 0, x["km_end_m"] or 0))
    return rows


def cmd_lanes(args: argparse.Namespace) -> int:
    s, _ = login_session(prompt_if_missing=not args.non_interactive)
    km_s = parse_km_meters(args.km_start) if args.km_start else None
    km_e = parse_km_meters(args.km_end) if args.km_end else None
    rows = fetch_surface_lanes(s, args.route, args.control, km_start_m=km_s, km_end_m=km_e)
    if args.json:
        print(json.dumps({"route": args.route, "control": args.control, "segments": rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"=== Roadnet3 Lanes / Surface Width: ทล.{args.route}-{args.control} ({args.km_start or 'start'} .. {args.km_end or 'end'}) ===")
    if not rows:
        print("  ไม่พบข้อมูลใน roadnet:surface_lane")
        return 0
    for rw in rows:
        flag_txt = f"  [WARN: {', '.join(rw['flags'])}]" if rw["flags"] else ""
        print(
            f"  {rw['km_start']:>7s}-{rw['km_end']:<7s} | {rw['name_type'] or '-'} | "
            f"lanes={rw['lane_count']}(gs={rw['lane_count_geoserver']}) | "
            f"laneW={rw['pave_width_m']} | shL/R={rw['shoulder_left_m']}/{rw['shoulder_right_m']} | "
            f"med={rw['divide_width_m']} (div={rw['divide_road']}) | {rw['surface_name']}{flag_txt}"
        )
    return 0


def cmd_list_sections(args: argparse.Namespace) -> int:
    sf = Path(args.sections_file)
    if not sf.exists():
        raise FileNotFoundError(f"Sections JSON not found: {sf} (supply --sections-file or ROADNET_SECTIONS_FILE)")
    secs = json.loads(sf.read_text(encoding="utf-8"))
    for sm in secs:
        print(f"{sm['route_no']:>4s}-{sm['control_section']:<5s} | {sm['km_start_str']} - {sm['km_end_str']} ({sm['length_km']} กม.) | {sm['section_name']}")
    return 0


def cmd_auth_save(_args: argparse.Namespace) -> int:
    user = input("Roadnet3 Username (บันทึกใน macOS Keychain): ").strip()
    pw = getpass.getpass("Roadnet3 Password (hidden): ")
    _keychain_save(user, pw)
    print("บันทึกข้อมูลเข้าสู่ระบบ Roadnet3 ใน macOS Keychain เรียบร้อยแล้ว")
    return 0


def run_offline_check() -> int:
    assert format_km(parse_km_meters("42+0450000000000017")) == "42+045"
    assert format_km(parse_km_meters("49+4699999999999989")) == "49+470"
    assert format_km(parse_km_meters("41+385")) == "41+385"
    assert format_km(parse_km_meters("6+96999999999999975")) == "6+970"
    assert "0002" in normalize_route("2") and "2" in normalize_route("0002")
    print("OFFLINE CHECK OK")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--district", default=DEFAULT_DISTRICT_CODE, help="DOH district code (or set ROADNET_DISTRICT)")
    p.add_argument("--offline-check", action="store_true")
    p.add_argument("--non-interactive", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    sc = sub.add_parser("section", help="Fetch AADT/%HV, IRI/Rut/MPD graph count, assets, curves, survey years.")
    sc.add_argument("route")
    sc.add_argument("control")
    sc.add_argument("--json", action="store_true")

    hs = sub.add_parser("hotspots", help="Fetch WFS point-level IRI>3.5, Rutting>15, MPD, and 5yr accidents.")
    hs.add_argument("route")
    hs.add_argument("control")
    hs.add_argument("--km-start")
    hs.add_argument("--km-end")
    hs.add_argument("--json", action="store_true")

    rs = sub.add_parser("route-summary", help="Fetch multi-year route averages (get-roaddetail).")
    rs.add_argument("route")
    rs.add_argument("--years", nargs="+", type=int, default=[2569, 2568, 2567])
    rs.add_argument("--json", action="store_true")

    ln = sub.add_parser("lanes", help="Fetch lane count, lane/shoulder/median widths from WFS roadnet:surface_lane.")
    ln.add_argument("route")
    ln.add_argument("control")
    ln.add_argument("--km-start")
    ln.add_argument("--km-end")
    ln.add_argument("--json", action="store_true")

    ls_p = sub.add_parser("list-sections", help="List control sections from a local JSON export.")
    ls_p.add_argument("--sections-file", default=str(DEFAULT_SECTIONS_FILE))
    sub.add_parser("auth-save", help="Save Roadnet3 credentials into macOS Keychain.")

    args = p.parse_args()
    if args.offline_check:
        return run_offline_check()
    if not args.cmd:
        p.print_help()
        return 0
    return {
        "section": cmd_section,
        "hotspots": cmd_hotspots,
        "lanes": cmd_lanes,
        "route-summary": cmd_route_summary,
        "list-sections": cmd_list_sections,
        "auth-save": cmd_auth_save,
    }[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
