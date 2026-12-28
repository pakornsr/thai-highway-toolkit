#!/usr/bin/env python3
"""Generate a clean, standards-compliant Thai Highway A3 3-Sheet Starter DXF (AC1015, THAI_UNI).

Creates 3 landscape A3 sheets ready for AutoCAD / CADCraft:
- Sheet 1 [0,0,420,297]: แผนที่สังเขป + project location frame + 3-year history table + signer block
- Sheet 2 [470,0,890,297]: TYPICAL CROSS SECTION (ก่อนการปรับปรุง) + proportional schematic + signer block
- Sheet 3 [940,0,1360,297]: TYPICAL CROSS SECTION (หลังการปรับปรุง) + signer block

Optionally consumes `--baseline-json` (from `doh-cross-section-baseline/scripts/build_cs_baseline.py`),
automatically copies `thai_uni.shx` beside the output DXF, and writes a CADCraft launcher.

Usage:
  python3 dxf_scaffold.py --route 2 --control 0100 --section-name "ตัวอย่าง - ปลายทาง" \
    --km-start 10+000 --km-end 12+500 --work-code 24100 \
    --agency "แขวงทางหลวง..." --office "สำนักงานทางหลวงที่ ..." \
    --baseline-json baseline_out.json --out /path/to/starter.dxf
  python3 dxf_scaffold.py --offline-test
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import ezdxf

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import audit_and_prep_cad as ac  # type: ignore
import plot_dxf_crisp as pl  # type: ignore


def encode_u(s: str) -> str:
    return "".join(f"\\U+{ord(ch):04X}" if 0x0E00 <= ord(ch) <= 0x0E7F else ch for ch in s)


def add_txt(
    msp: Any,
    text: str,
    x: float,
    y: float,
    h: float,
    w: float = 0.90,
    layer: str = "TEXT",
    ha: int = 1,
    va: int = 0,
) -> Any:
    e = msp.add_text(
        encode_u(text),
        dxfattribs={"height": h, "width": w, "style": "THAI_UNI", "layer": layer, "halign": ha, "valign": va},
    )
    e.dxf.insert = (x, y)
    if ha != 0 or va != 0:
        e.dxf.align_point = (x, y)
    return e


def draw_border_and_header(
    msp: Any,
    x0: float,
    sheet_title: str,
    route: str,
    control: str,
    section_name: str,
    km_range: str,
    work_code: str,
    agency: str,
    office: str,
) -> None:
    msp.add_lwpolyline([(x0 + 8, 8), (x0 + 412, 8), (x0 + 412, 289), (x0 + 8, 289)], close=True, dxfattribs={"layer": "BORDER"})
    msp.add_lwpolyline([(x0 + 10, 10), (x0 + 410, 10), (x0 + 410, 287), (x0 + 10, 287)], close=True, dxfattribs={"layer": "BORDER"})
    add_txt(msp, agency, x0 + 365.0, 277.0, 2.90, 0.90, ha=1)
    add_txt(msp, office, x0 + 365.0, 270.0, 2.90, 0.90, ha=1)
    if work_code:
        add_txt(msp, f"รหัสงาน {work_code}", x0 + 18.0, 277.0, 2.90, 0.90, ha=0)
    cx = x0 + 210.0
    add_txt(msp, sheet_title, cx, 275.5, 4.50, 0.92, ha=1)
    add_txt(msp, f"ทางหลวงหมายเลข {route} ตอนควบคุม {control} ตอน {section_name}", cx, 267.0, 3.30, 0.90, ha=1)
    add_txt(msp, f"ระหว่าง กม.{km_range}", cx, 259.4, 3.30, 0.90, ha=1)


def draw_signers_map(msp: Any, x0: float, drafter: str, checker: str, deputy: str) -> None:
    h, w, dy = 2.50, 0.85, 6.2
    cx_t = x0 + 312.0
    add_txt(msp, "........................................", cx_t, 52.0, h, w, ha=1)
    add_txt(msp, "ตรวจ", cx_t + 26.0, 52.0, h, w, ha=0)
    add_txt(msp, deputy, cx_t, 52.0 - dy, h, w, ha=1)
    add_txt(msp, "รองผู้อำนวยการแขวงฯ (ฝ่ายวิศวกรรม)", cx_t, 52.0 - 2 * dy, 2.10, 0.82, ha=1)

    for cx, role, name, title in [
        (x0 + 266.0, "เขียน", drafter, "วิศวกรโยธา"),
        (x0 + 354.0, "ตรวจ", checker, "นายช่างโยธา"),
    ]:
        add_txt(msp, "....................................", cx, 30.0, h, w, ha=1)
        add_txt(msp, role, cx + 24.0, 30.0, h, w, ha=0)
        add_txt(msp, name, cx, 30.0 - dy, h, w, ha=1)
        add_txt(msp, title, cx, 30.0 - 2 * dy, h, w, ha=1)


def draw_signers_typical(
    msp: Any,
    x0: float,
    drafter: str,
    checker: str,
    deputy: str,
    director: str,
    regional_eng: str,
    approver: str,
) -> None:
    h, w, dy = 2.40, 0.82, 5.8
    msp.add_line((x0 + 18.0, 72.0), (x0 + 402.0, 72.0), dxfattribs={"layer": "DIM"})
    for cx, role, name, title in [
        (x0 + 55.0, "ตรวจ", deputy, "รอง ผอ.แขวงฯ (ว)"),
        (x0 + 178.0, "เห็นชอบ", director, "ผู้อำนวยการแขวงฯ"),
        (x0 + 272.0, "ตรวจ", regional_eng, "วิศวกรโยธาชำนาญการพิเศษ"),
        (x0 + 356.0, "อนุมัติ", approver, "ผู้อำนวยการสำนักงานทางหลวง"),
    ]:
        add_txt(msp, "....................................", cx, 56.0, h, w, ha=1)
        add_txt(msp, role, cx + 22.0, 56.0, h, w, ha=0)
        add_txt(msp, name, cx, 56.0 - dy, h, w, ha=1)
        add_txt(msp, title, cx, 56.0 - 2 * dy, 2.00, 0.80, ha=1)

    for cx, role, name, title in [
        (x0 + 55.0, "เขียน", drafter, "วิศวกรโยธา"),
        (x0 + 178.0, "ตรวจ", checker, "นายช่างโยธา"),
    ]:
        add_txt(msp, "....................................", cx, 30.0, h, w, ha=1)
        add_txt(msp, role, cx + 22.0, 30.0, h, w, ha=0)
        add_txt(msp, name, cx, 30.0 - dy, h, w, ha=1)
        add_txt(msp, title, cx, 30.0 - 2 * dy, h, w, ha=1)


def draw_history_table(msp: Any, x0: float, rows: list[dict[str, Any]]) -> None:
    tx, ty = x0 + 18.0, 74.0
    add_txt(msp, "ประวัติผลงานย้อนหลัง 3 ปี", tx, ty + 4.0, 2.30, 0.88, ha=0)
    cols = [0, 16, 36, 118, 178, 206]
    rh = 6.5
    n_rows = max(len(rows), 1) + 1
    for r in range(n_rows + 1):
        y = ty - r * rh
        msp.add_line((tx, y), (tx + cols[-1], y), dxfattribs={"layer": "DIM"})
    for cx in cols:
        msp.add_line((tx + cx, ty), (tx + cx, ty - n_rows * rh), dxfattribs={"layer": "DIM"})
    headers = ["ปีงบ", "รหัสงาน", "ลักษณะงาน", "ช่วง กม.", "งบ (ลบ.)"]
    for i, hd in enumerate(headers):
        add_txt(msp, hd, tx + (cols[i] + cols[i + 1]) / 2.0, ty - 4.6, 2.00, 0.85, ha=1)
    if not rows:
        add_txt(msp, "กรอกประวัติผลงานย้อนหลังตามทะเบียนสายทาง", tx + 103.0, ty - rh - 4.6, 1.90, 0.85, ha=1)
        return
    for idx, r in enumerate(rows[:7], 1):
        y = ty - idx * rh - 4.6
        bud = f"{r['budget_baht']/1e6:.2f}" if r.get("budget_baht") else "-"
        vals = [str(r.get("year_be", "")), str(r.get("work_code", "")), str(r.get("work_desc", ""))[:32], str(r.get("km_text", ""))[:24], bud]
        aligns = [1, 1, 0, 0, 1]
        for i, v in enumerate(vals):
            px = tx + (cols[i] + 2.0 if aligns[i] == 0 else (cols[i] + cols[i + 1]) / 2.0)
            add_txt(msp, v, px, y, 1.80, 0.82, ha=aligns[i])


def draw_cross_section_schematic(msp: Any, x0: float, baseline: dict[str, Any] | None, is_after: bool) -> None:
    """Draw a clean proportional cross-section from build_cs_baseline.py output (never fabricates depth)."""
    cx = x0 + 210.0
    y_cl = 158.0
    sat = (baseline or {}).get("satellite_summary") or {}
    rn = (baseline or {}).get("roadnet_summary") or {}
    row_chk = (baseline or {}).get("row_check") or {}

    lanes = (sat.get("lane_counts_seen") or [rn.get("lane_count") or 2])[0]
    sh_l = ((sat.get("shoulder_left") or {}).get("mean_m")) or rn.get("shoulder_left_m") or 1.5
    sh_r = ((sat.get("shoulder_right") or {}).get("mean_m")) or rn.get("shoulder_right_m") or 1.5
    imp_lane = ((sat.get("implied_lane_width_check") or {}).get("measured_m")) or rn.get("pave_width_m") or 3.5
    cw = lanes * imp_lane
    tot_pave = cw + sh_l + sh_r
    row_m = row_chk.get("row_total_m") or 30.0
    status = (baseline or {}).get("status") or "CONCEPT_DRAFT"

    sc = min(14.0, 260.0 / max(row_m, tot_pave + 8.0))
    half_cw = (cw / 2.0) * sc
    half_tot_l = half_cw + sh_l * sc
    half_tot_r = half_cw + sh_r * sc
    half_row = (row_m / 2.0) * sc

    msp.add_line((cx, y_cl - 38), (cx, y_cl + 52), dxfattribs={"layer": "CENTERLINE", "linetype": "CENTER"})
    add_txt(msp, "CL", cx, y_cl + 54.0, 2.50, 0.90, ha=1)
    for sx, lbl in ((cx - half_row, "EXISTING R.O.W."), (cx + half_row, "EXISTING R.O.W.")):
        msp.add_line((sx, y_cl - 35), (sx, y_cl + 45), dxfattribs={"layer": "RW_LINE", "linetype": "DASHED"})
        add_txt(msp, lbl, sx, y_cl + 47.0, 1.90, 0.85, ha=1)

    drop_cw = 1.6
    drop_sh = 3.0
    p_cl = (cx, y_cl)
    p_cwl = (cx - half_cw, y_cl - drop_cw)
    p_cwr = (cx + half_cw, y_cl - drop_cw)
    p_shl = (cx - half_tot_l, y_cl - drop_sh)
    p_shr = (cx + half_tot_r, y_cl - drop_sh)
    p_toel = (cx - half_tot_l - 18.0, y_cl - drop_sh - 9.0)
    p_toer = (cx + half_tot_r + 18.0, y_cl - drop_sh - 9.0)
    msp.add_lwpolyline([p_toel, p_shl, p_cwl, p_cl, p_cwr, p_shr, p_toer], dxfattribs={"layer": "ROAD_EXIST"})

    thk = 3.2 if is_after else 2.2
    msp.add_lwpolyline(
        [(p_shl[0], p_shl[1] - thk), (p_cwl[0], p_cwl[1] - thk), (cx, y_cl - thk),
         (p_cwr[0], p_cwr[1] - thk), (p_shr[0], p_shr[1] - thk)],
        dxfattribs={"layer": "ROAD_EXIST"},
    )
    if is_after:
        msp.add_solid([p_cwl, p_cl, (p_cwl[0], p_cwl[1] - thk), (cx, y_cl - thk)], dxfattribs={"layer": "PAVE_SOLID"})
        msp.add_solid([p_cl, p_cwr, (cx, y_cl - thk), (p_cwr[0], p_cwr[1] - thk)], dxfattribs={"layer": "PAVE_SOLID"})

    y_dim1, y_dim2, y_dim3 = y_cl + 16.0, y_cl + 27.0, y_cl + 37.0

    def dim_seg(xa: float, xb: float, yd: float, lbl: str) -> None:
        msp.add_line((xa, yd), (xb, yd), dxfattribs={"layer": "DIM"})
        msp.add_line((xa, yd - 2.0), (xa, yd + 2.0), dxfattribs={"layer": "DIM"})
        msp.add_line((xb, yd - 2.0), (xb, yd + 2.0), dxfattribs={"layer": "DIM"})
        add_txt(msp, lbl, (xa + xb) / 2.0, yd + 1.8, 2.00, 0.85, ha=1)

    dim_seg(cx - half_tot_l, cx - half_cw, y_dim1, f"{sh_l:.2f}")
    dim_seg(cx - half_cw, cx, y_dim1, f"{cw/2:.2f}")
    dim_seg(cx, cx + half_cw, y_dim1, f"{cw/2:.2f}")
    dim_seg(cx + half_cw, cx + half_tot_r, y_dim1, f"{sh_r:.2f}")
    dim_seg(cx - half_tot_l, cx + half_tot_r, y_dim2, f"TOTAL PAVED = {tot_pave:.2f} M. (NOT TO SCALE)")
    dim_seg(cx - half_row, cx + half_row, y_dim3, f"EXISTING R.O.W. = {row_m:.2f} M.")

    add_txt(msp, "2.0%", cx - half_cw / 2.0, y_cl - 7.5, 1.80, 0.85, ha=1)
    add_txt(msp, "2.0%", cx + half_cw / 2.0, y_cl - 7.5, 1.80, 0.85, ha=1)
    add_txt(msp, "3.0-4.0%", cx - (half_cw + half_tot_l) / 2.0 - 1.5, y_cl - 11.5, 1.60, 0.82, ha=1)
    add_txt(msp, "3.0-4.0%", cx + (half_cw + half_tot_r) / 2.0 + 1.5, y_cl - 11.5, 1.60, 0.82, ha=1)
    add_txt(msp, "1:2", p_toel[0] + 4.0, p_toel[1] + 5.5, 1.75, 0.85, ha=1)
    add_txt(msp, "1:2", p_toer[0] - 4.0, p_toer[1] + 5.5, 1.75, 0.85, ha=1)

    note_y = 110.0
    add_txt(msp, f"หมายเหตุ (สถานะฐานข้อมูล: {status}):", x0 + 20.0, note_y, 2.20, 0.88, ha=0)
    add_txt(msp, "- รูปตัดเบื้องต้นอ้างอิง Roadnet3 + ภาพดาวเทียม/Street View ยังไม่ได้สำรวจระดับและชั้นทางจริง", x0 + 22.0, note_y - 6.0, 1.95, 0.85, ha=0)
    if is_after:
        add_txt(msp, "- โครงสร้างชั้นทางหลังดำเนินการ: ระบุความหนา/มาตรฐาน ทล.-ม. ตาม BOQ โครงการจริงก่อนส่งอนุมัติ", x0 + 22.0, note_y - 12.0, 1.95, 0.85, ha=0)
    else:
        add_txt(msp, "- ความหนาชั้นทางเดิมและค่าระดับ: ต้องสำรวจภาคสนาม/ขุดเปิดหลุมก่อนทำแบบก่อสร้างสุดท้าย", x0 + 22.0, note_y - 12.0, 1.95, 0.85, ha=0)
    flags = (baseline or {}).get("flags") or []
    if flags:
        add_txt(msp, f"- ธงตรวจสอบ: {'; '.join(flags)[:110]}", x0 + 22.0, note_y - 18.0, 1.85, 0.82, ha=0)


def build_scaffold(
    route: str,
    control: str,
    section_name: str,
    km_start: str,
    km_end: str,
    work_code: str,
    out_dxf: Path,
    baseline_json: Path | None = None,
    history_json: Path | None = None,
    agency: str = "แขวงทางหลวง (ระบุชื่อหน่วยงาน)",
    office: str = "สำนักงานทางหลวง (ระบุเขต)",
    drafter: str = "(ชื่อผู้เขียนแบบ)",
    checker: str = "(ชื่อผู้ตรวจ)",
    deputy: str = "(ชื่อรองผู้อำนวยการแขวงฯ)",
    director: str = "(ชื่อผู้อำนวยการแขวงฯ)",
    regional_eng: str = "(ชื่อวิศวกรผู้ตรวจ สทล.)",
    approver: str = "(ชื่อผู้อำนวยการ สทล.)",
) -> dict[str, Any]:
    shx_src = pl.find_shx(out_dxf)
    baseline = json.loads(baseline_json.read_text(encoding="utf-8")) if (baseline_json and baseline_json.exists()) else None
    hist_rows = json.loads(history_json.read_text(encoding="utf-8")) if (history_json and history_json.exists()) else []

    doc = ezdxf.new("R2000")
    doc.styles.add("THAI_UNI", font="thai_uni.shx")
    for lt_name, pattern in (("DASHED", [6.0, 4.0, -2.0]), ("CENTER", [12.0, 8.0, -2.0, 2.0, -2.0])):
        if lt_name not in doc.linetypes:
            doc.linetypes.add(lt_name, pattern=pattern)
    for lay in ("BORDER", "TEXT", "DIM", "ROAD_EXIST", "PAVE_SOLID", "CENTERLINE", "RW_LINE", "GROUND"):
        if lay not in doc.layers:
            doc.layers.add(lay)

    msp = doc.modelspace()
    km_range = f"{km_start} - {km_end}"

    # Sheet 1: แผนที่สังเขป
    draw_border_and_header(msp, 0.0, "แผนที่สังเขป", route, control, section_name, km_range, work_code, agency, office)
    msp.add_lwpolyline([(24, 92), (396, 92), (396, 252), (24, 252)], close=True, dxfattribs={"layer": "DIM"})
    add_txt(msp, f"[ พื้นที่วางแนวสายทาง ทล.{route} ตอนควบคุม {control} กม.{km_range} ]", 210.0, 174.0, 3.20, 0.88, ha=1)
    add_txt(msp, "แนะนำ: วางแนว centerline จาก GIS / transects.geojson และจุดเริ่ม-สิ้นสุดโครงการ", 210.0, 165.0, 2.20, 0.86, ha=1)
    draw_history_table(msp, 0.0, hist_rows)
    draw_signers_map(msp, 0.0, drafter, checker, deputy)

    # Sheet 2: Typical Before
    draw_border_and_header(msp, 470.0, "TYPICAL CROSS SECTION (ก่อนการปรับปรุง)", route, control, section_name, km_range, work_code, agency, office)
    draw_cross_section_schematic(msp, 470.0, baseline, is_after=False)
    draw_signers_typical(msp, 470.0, drafter, checker, deputy, director, regional_eng, approver)

    # Sheet 3: Typical After
    draw_border_and_header(msp, 940.0, "TYPICAL CROSS SECTION (หลังการปรับปรุง)", route, control, section_name, km_range, work_code, agency, office)
    draw_cross_section_schematic(msp, 940.0, baseline, is_after=True)
    draw_signers_typical(msp, 940.0, drafter, checker, deputy, director, regional_eng, approver)

    out_dxf.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(out_dxf))
    shx_dst = out_dxf.parent / "thai_uni.shx"
    if not shx_dst.exists():
        shutil.copy2(shx_src, shx_dst)
    launcher = ac.write_cadcraft_launcher(out_dxf.resolve(), out_dxf.parent, "Sarabun")
    return {
        "dxf": str(out_dxf),
        "shx": str(shx_dst),
        "launcher": str(launcher),
        "sheets": 3,
        "history_rows_inserted": len(hist_rows),
    }


def run_offline_test() -> int:
    with tempfile.TemporaryDirectory() as td:
        out_dxf = Path(td) / "starter_test.dxf"
        res = build_scaffold("2", "0100", "ต้นทาง - ปลายทาง", "10+000", "12+500", "24100", out_dxf)
        rep = ac.audit_dxf(out_dxf)
        assert rep["thai_uni_shx_colocated"] is True
        assert rep["empty_mtext_count"] == 0
        assert rep["leftover_hits"] == [], rep["leftover_hits"]
        assert rep["outlier_entity_count"] == 0
        slots = pl.detect_populated_a3_slots(ezdxf.readfile(str(out_dxf)))
        assert len(slots) == 3 and slots[0][0] == "plot_01_แผนที่สังเขป.png", slots
    print(f"OFFLINE TEST OK: 3-sheet A3 starter DXF generated and audited ({res['sheets']} sheets)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--route")
    ap.add_argument("--control", default="0100")
    ap.add_argument("--section-name", default="")
    ap.add_argument("--km-start")
    ap.add_argument("--km-end")
    ap.add_argument("--work-code", default="")
    ap.add_argument("--agency", default="แขวงทางหลวง (ระบุชื่อหน่วยงาน)")
    ap.add_argument("--office", default="สำนักงานทางหลวง (ระบุเขต)")
    ap.add_argument("--drafter", default="(ชื่อผู้เขียนแบบ)")
    ap.add_argument("--checker", default="(ชื่อผู้ตรวจ)")
    ap.add_argument("--deputy", default="(ชื่อรองผู้อำนวยการแขวงฯ)")
    ap.add_argument("--director", default="(ชื่อผู้อำนวยการแขวงฯ)")
    ap.add_argument("--regional-eng", default="(ชื่อวิศวกรผู้ตรวจ สทล.)")
    ap.add_argument("--approver", default="(ชื่อผู้อำนวยการ สทล.)")
    ap.add_argument("--baseline-json", type=Path)
    ap.add_argument("--history-json", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--plot-dpi", type=int, default=0, help="If >0 (e.g. 300), also plot all sheets to PNG")
    ap.add_argument("--offline-test", action="store_true")
    args = ap.parse_args()

    if args.offline_test:
        return run_offline_test()
    if not all((args.route, args.km_start, args.km_end, args.out)):
        ap.error("Provide --route, --km-start, --km-end, and --out (or --offline-test).")

    res = build_scaffold(
        args.route, args.control, args.section_name, args.km_start, args.km_end,
        args.work_code, args.out, baseline_json=args.baseline_json, history_json=args.history_json,
        agency=args.agency, office=args.office, drafter=args.drafter, checker=args.checker,
        deputy=args.deputy, director=args.director, regional_eng=args.regional_eng, approver=args.approver,
    )
    if args.plot_dpi > 0:
        doc = ezdxf.readfile(str(args.out))
        plotter = pl.CrispPlotter(pl.find_shx(args.out), dpi=args.plot_dpi)
        res["plots"] = [str(plotter.render_window(doc, bb, args.out.parent / fn)) for fn, bb in pl.detect_populated_a3_slots(doc)]
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
