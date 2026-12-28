#!/usr/bin/env python3
"""CGD Multi-Source Material Price Matcher & Auditor for Thai Highway Excel (`แหล่ง_ราคาวัสดุ`).

Reads material rows from ANY DOH `.xlsm` (read-only via lxml.etree; zero file mutation!) or from
a JSON list, then checks prices across the official CGD source waterfall:
  1. TPSO Local Province (`--province <ชื่อจังหวัด>`)
  2. TPSO Adjacent Provinces (`--fallback-provinces <จ.1,จ.2,...>`)
  3. TPSO Central (`ส่วนกลาง` code 10 via `--cgd-cascade`)
  4. Optional `--quotes-csv` (vendor quotes >= 3 suppliers per CGD rule)
  5. Optional `--cgd-csv` (DOH regional office / refinery asphalt / PEA price lists)
  6. Optional `--benchmark-json` (historical reference JSON — REFERENCE_ONLY)

Usage:
  python3 cgd_lookup.py --xlsm /path/to/file.xlsm --province ขอนแก่น --out /tmp/out
  python3 cgd_lookup.py --xlsm /path/to/file.xlsm --province ขอนแก่น --fallback-provinces มหาสารคาม,กาฬสินธุ์ --cgd-cascade \
                        --quotes-csv quotes.csv --cgd-csv doh_office.csv --out /tmp/out
  python3 cgd_lookup.py --offline-test
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
import zipfile
from pathlib import Path
from typing import Any

import lxml.etree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import prices as tp  # type: ignore

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

# Keyword rules grounded in หลักเกณฑ์การคำนวณราคากลางฯ 2569 Section 5.1–5.4
# Order matters: check aggregate/local rock (`หินผสมแอสฟัลต์คอนกรีต`) BEFORE asphalt binder (`ยางแอสฟัลต์`)!
SOURCE_CLASS_RULES: list[tuple[str, tuple[str, ...], str]] = [
    ("DOH_OFFICE_LOCAL", ("ดินถม", "ลูกรัง", "วัสดุคัดเลือก", "หินคลุก", "ทรายถม", "ทรายหยาบ", "ทรายผสมคอนกรีต", "หินผสม", "หินเรียง", "หน้าดิน"),
     "ข้อ 5.1: สืบสำนักงานทางหลวง/แขวงฯ + พาณิชย์จังหวัด (ระวัง ex-quarry vs บวกค่าขนส่งแล้ว!)"),
    ("ASPHALT_REFINERY", ("ยางแอสฟัลต์", "ยาง css", "ยาง eap", "ยาง crs", "ac 60", "ac-60", "crs-2", "crs - 2", "css - 1", "css-1", "rejuvenator", "ra5"),
     "ข้อ 5.4: สืบโรงกลั่น/ผู้ผลิต (ทิปโก้โคราช, ไทยออยล์/เอสโซ่/เชลล์ศรีราชา, SPRC/เรย์โคลระยอง) หรือประกาศ สทล."),
    ("STEEL_CEMENT", ("เหล็ก", "ตะแกรงเหล็ก", "ลวดผูกเหล็ก", "ปูนซีเมนต์", "คอนกรีต", "steel"),
     "ข้อ 5.2–5.3 / 1.2: TPSO จังหวัด → ใกล้เคียง → ส่วนกลาง (10); เหล็ก/ปูนคิดขนส่งจากแหล่งจริง"),
    ("ELECTRICAL_LIGHTING", ("สายไฟฟ้า", "iec", "nyy", "thw", "โคม", "led", "หลอด"),
     "TPSO ส่วนกลาง (10) หรือสืบผู้ผลิต/กฟภ. ≥3 ราย"),
]

# Synonym queries to improve TPSO matching from DOH Excel labels
TPSO_QUERY_MAP: list[tuple[tuple[str, ...], list[str]]] = [
    (("คอนกรีตผสมเสร็จ", "30 - 40"), ["คอนกรีตผสมเสร็จ 300", "คอนกรีตผสมเสร็จ 320", "คอนกรีตผสมเสร็จ 280"]),
    (("คอนกรีตผสมเสร็จ", "< 30"), ["คอนกรีตผสมเสร็จ 240", "คอนกรีตผสมเสร็จ 210"]),
    (("ปูนซีเมนต์", "ไฮดรอลิก"), ["ปูนซีเมนต์ไฮดรอลิก", "ปูนซีเมนต์"]),
    (("ปูนซีเมนต์", "ประเภท 1"), ["ปูนซีเมนต์ ปอร์ตแลนด์", "ปูนซีเมนต์"]),
    (("เหล็ก", "12"), ["เหล็กเส้นกลม 12", "เหล็กข้ออ้อย 12"]),
    (("เหล็ก", "16"), ["เหล็กข้ออ้อย 16", "เหล็กเส้นกลม 16"]),
    (("เหล็ก", "9"), ["เหล็กเส้นกลม 9"]),
    (("เหล็ก", "6"), ["เหล็กเส้นกลม 6"]),
    (("เหล็ก", "15"), ["เหล็กเส้นกลม 15"]),
    (("เหล็ก", "32"), ["เหล็กข้ออ้อย 32"]),
    (("ตะแกรงเหล็ก",), ["ตะแกรงเหล็ก"]),
    (("ลวดผูกเหล็ก",), ["ลวดผูกเหล็ก"]),
    (("หินคลุก",), ["หินคลุก"]),
    (("หินผสมคอนกรีต",), ["หินย่อย", "หินผสมคอนกรีต", "หิน 3/4"]),
    (("ทรายผสมคอนกรีต",), ["ทรายหยาบ", "ทรายผสมคอนกรีต"]),
    (("ทรายหยาบ",), ["ทรายหยาบ"]),
    (("ทรายถม",), ["ทรายถม"]),
    (("ท่อ คสล.", "0.60"), ["ท่อคอนกรีต 0.60", "ท่อ คสล 0.60"]),
    (("ท่อ คสล.", "1.00"), ["ท่อคอนกรีต 1.00", "ท่อ คสล 1.00"]),
    (("ท่อ คสล.", "0.30"), ["ท่อคอนกรีต 0.30", "ท่อ คสล 0.30"]),
    (("ท่อ pvc", "1\""), ["ท่อ PVC 1"]),
    (("ท่อ pvc", "2\""), ["ท่อ PVC 2"]),
    # Also map steel angles / plates accurately before generic steel fallback
    (("เหล็กฉาก", "50"), ["เหล็กฉาก 50"]),
    (("เหล็กฉาก", "100"), ["เหล็กฉาก 100"]),
    (("แผ่นเหล็ก",), ["เหล็กแผ่นเรียบ"]),
    (("สีกันสนิม",), ["สีกันสนิม"]),
    (("สีน้ำพลาสติก",), ["สีน้ำพลาสติก"]),
    (("สีน้ำมัน",), ["สีน้ำมัน"]),
    (("สายไฟฟ้า", "nyy"), ["สายไฟ NYY"]),
    (("สายไฟฟ้า", "thw"), ["สายไฟ THW", "IEC 01"]),
]


def classify_material(name: str) -> tuple[str, str]:
    low = name.lower()
    for cls, kws, note in SOURCE_CLASS_RULES:
        if any(k in low for k in kws):
            return cls, note
    return "GENERAL_COMMERCE", "TPSO จังหวัด → ใกล้เคียง → ส่วนกลาง (10) → สืบราคา ≥3 ราย"


def build_tpso_queries(name: str) -> list[str]:
    low = name.lower()
    for req_kws, queries in TPSO_QUERY_MAP:
        if all(k in low for k in req_kws):
            return queries
    # Clean fallback: drop parentheses/symbols and keep first 2 meaningful words
    cleaned = re.sub(r"\([^)]*\)|[Øø×x\"'=:,./]", " ", name)
    tokens = [t for t in cleaned.split() if len(t) >= 2 and t.lower() not in ("cm", "mm", "sq", "min", "for", "of", "thb")]
    return [" ".join(tokens[:2])] if tokens else [name]


def _canon_unit(u: str) -> str:
    s = re.sub(r"\s+", "", (u or "").lower()).replace(".", "")
    if s in ("ลบม", "cum", "m3"): return "m3"
    if s in ("ตรม", "sqm", "m2"): return "m2"
    if s in ("ตน", "ton", "t", "ตัน"): return "ton"
    if s in ("กก", "kg"): return "kg"
    if s in ("ทอน", "ท่อน"): return "pcs"
    if s in ("มวน", "ม้วน"): return "roll"
    if s in ("ลตร", "ลิตร", "l"): return "liter"
    if s in ("แกลลอน", "gal"): return "gallon"
    if s in ("ถง", "ถัง"): return "bucket"
    return s


def _unit_compatible(u1: str, u2: str) -> bool:
    return bool(u1 and u2 and _canon_unit(u1) == _canon_unit(u2))


# Standard engineering unit conversions (explicitly flagged, NEVER applied silently!)
ANGLE_BAR_KG_PER_6M = {
    ("50", "50", "4"): 18.36,
    ("50", "50", "6"): 26.58,
    ("75", "75", "6"): 40.86,
    ("100", "100", "7"): 63.84,
}


def try_convert_tpso_to_excel_unit(excel_unit: str, tpso_unit: str, tpso_price: float, tpso_name: str) -> tuple[float, str] | None:
    """Return (converted_price_per_excel_unit, transparent_formula_note) when exact physical factor is known."""
    eu, tu = _canon_unit(excel_unit), _canon_unit(tpso_unit)
    if eu == tu:
        return None
    if eu == "kg" and tu == "ton":
        return round(tpso_price / 1000.0, 2), "÷1000 (ตัน→กก.)"
    if eu == "ton" and tu == "kg":
        return round(tpso_price * 1000.0, 2), "×1000 (กก.→ตัน)"
    if eu == "liter" and tu == "gallon":
        return round(tpso_price / 3.785, 2), "÷3.785 (แกลลอน→ลิตร)"
    if eu == "liter" and tu == "bucket":
        m = re.search(r"(\d+(?:\.\d+)?)\s*ลิตร", tpso_name)
        liters = float(m.group(1)) if m else 18.925
        return round(tpso_price / liters, 2), f"÷{liters} (ถัง→ลิตร)"
    if eu == "kg" and tu == "pcs":
        # Check explicit weight in TPSO description (e.g. 'หนัก 47 กก.') or standard equal-angle 6m weight
        mw = re.search(r"หนัก\s*(\d+(?:\.\d+)?)\s*กก", tpso_name)
        if mw:
            kg = float(mw.group(1))
            return round(tpso_price / kg, 2), f"÷{kg} กก./ชิ้น"
        ma = re.search(r"(\d+)\s*[xX×]\s*(\d+)\s*มม", tpso_name)
        mt = re.search(r"หนา\s*(\d+)\s*มม", tpso_name)
        if ma and mt:
            key = (ma.group(1), ma.group(2), mt.group(1))
            if key in ANGLE_BAR_KG_PER_6M:
                kg = ANGLE_BAR_KG_PER_6M[key]
                return round(tpso_price / kg, 2), f"÷{kg} กก./ท่อน 6ม. (เหล็กฉาก {key[0]}x{key[1]}x{key[2]})"
    return None


def extract_materials_from_xlsm(xlsm_path: Path) -> tuple[list[dict[str, Any]], str]:
    """Read visible rows from `แหล่ง_ราคาวัสดุ` (read-only via lxml.etree)."""
    rows: list[dict[str, Any]] = []
    oil_basis = ""
    with zipfile.ZipFile(xlsm_path, "r") as zf:
        ss = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ss = ["".join(t.text or "" for t in si.findall(".//m:t", NS)) for si in sst.findall("m:si", NS)]
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        rels = {el.get("Id"): el.get("Target") for el in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))}
        smap = {}
        for el in wb.findall(".//m:sheet", NS):
            nm = el.get("name") or ""
            rid = el.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            tgt = (rels.get(rid) or "").lstrip("/")
            if tgt and not tgt.startswith("xl/"):
                tgt = "xl/" + tgt
            smap[nm] = tgt
        if "แหล่ง_ราคาวัสดุ" not in smap:
            raise ValueError(f"Sheet 'แหล่ง_ราคาวัสดุ' not found in {xlsm_path.name}")
        root = ET.fromstring(zf.read(smap["แหล่ง_ราคาวัสดุ"]))

        oil_c = root.find(".//m:c[@r='I4']", NS)
        if oil_c is not None:
            v = oil_c.find("m:v", NS)
            if v is not None and v.text:
                oil_basis = ss[int(v.text)] if oil_c.get("t") == "s" else v.text
                oil_basis = re.sub(r"\s+", " ", oil_basis).strip()

        for row_el in root.findall(".//m:row", NS):
            if row_el.get("hidden") in ("1", "true"):
                continue
            rn = row_el.get("r")
            d: dict[str, str] = {}
            for c in row_el.findall("m:c", NS):
                col = re.match(r"([A-Z]+)", c.get("r") or "").group(1)  # type: ignore
                v = c.find("m:v", NS)
                if v is None or v.text is None:
                    continue
                d[col] = ss[int(v.text)] if c.get("t") == "s" else v.text
            if d.get("B", "").strip().isdigit() and d.get("C") and d.get("J"):
                try:
                    price = float(d["J"])
                except ValueError:
                    continue
                haul = 0.0
                for hc in ("Q", "K"):
                    if d.get(hc):
                        try:
                            haul = float(d[hc])
                            break
                        except ValueError:
                            pass
                rows.append({
                    "excel_row": int(rn) if rn and rn.isdigit() else 0,
                    "item_no": int(d["B"].strip()),
                    "material": re.sub(r"\s+", " ", d["C"]).replace("_x000C_", " ").strip(),
                    "unit": d.get("I", "").strip(),
                    "excel_price_thb": round(price, 2),
                    "excel_haul_km": round(haul, 2),
                    "excel_note": re.sub(r"\s+", " ", d.get("R", "")).strip(),
                })
    return rows, oil_basis


def load_csv_sources(path: Path | None) -> list[dict[str, str]]:
    if not path or not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def load_benchmark(path: Path | None = None) -> list[dict[str, Any]]:
    if not path or not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("rows") or []


def match_item_across_sources(
    item: dict[str, Any],
    tpso_pools: list[tuple[str, str, int, int, list[dict[str, Any]]]],
    quotes: list[dict[str, str]],
    cgd_rows: list[dict[str, str]],
    benchmark: list[dict[str, Any]],
) -> dict[str, Any]:
    name = item["material"]
    unit = item["unit"]
    excel_p = item.get("excel_price_thb")
    cls, cls_note = classify_material(name)
    queries = build_tpso_queries(name)
    flags: list[str] = []

    # 1. TPSO cascade (LOCAL -> ADJACENT -> CENTRAL_10)
    tpso_hits: list[dict[str, Any]] = []
    if cls != "ASPHALT_REFINERY":
        for tier, pname, yr, mo, pool in tpso_pools:
            found = tp.match_rows(pool, queries, [])
            if found:
                for r in found[:12]:
                    u_ok = _unit_compatible(unit, r.get("unitName", ""))
                    tpso_hits.append({
                        "tier": tier,
                        "province": pname,
                        "period": f"{mo}/{yr}",
                        "code": r["commodityCode"],
                        "name": r["commodityNameTH"],
                        "unit": r["unitName"],
                        "unit_compatible": u_ok,
                        "priceCur": r["priceCur"],
                        "priceVAT": r["priceVAT"],
                        "vat_status": tp.vat_status(r),
                    })
                if any(h["unit_compatible"] for h in tpso_hits):
                    break  # stop cascade at highest-priority tier with unit-matched hit

    # 2. Vendor quotes (>= 3 recommended for non-TPSO items)
    norm_nm = tp.norm(name)
    q_hits = [q for q in quotes if tp.norm(q.get("item_key", "")) and (tp.norm(q["item_key"]) in norm_nm or norm_nm in tp.norm(q["item_key"]))]
    cgd_hits = [c for c in cgd_rows if tp.norm(c.get("item_key", "")) and (tp.norm(c["item_key"]) in norm_nm or norm_nm in tp.norm(c["item_key"]))]

    # 3. Internal FY2571 benchmark
    bm_hits = [b for b in benchmark if tp.norm(b["material"]) == norm_nm]
    bm_prices = [float(b["price_thb"]) for b in bm_hits if b.get("unit") == unit]
    bm_summary = None
    if bm_prices:
        mn, mx = min(bm_prices), max(bm_prices)
        bm_summary = {"n": len(bm_prices), "min": mn, "median": round(statistics.median(bm_prices), 2), "max": mx}
        if mn > 0 and (mx - mn) / mn > 0.30:
            flags.append(f"BENCHMARK_WIDE_SPREAD({mn:.0f}-{mx:.0f}: check ex-quarry vs delivered)")

    # 4. Flags & recommended source tier (never silently pick candidate #0 when multiple specs match!)
    compat_hits = [h for h in tpso_hits if h["unit_compatible"] and h.get("priceCur") is not None]
    best_tpso = None
    if compat_hits:
        if excel_p is not None and len(compat_hits) > 1:
            best_tpso = min(compat_hits, key=lambda h: abs(float(h["priceCur"]) - excel_p))
            flags.append(f"MULTIPLE_CANDIDATES({len(compat_hits)}:confirm_spec_closest_shown)")
        else:
            best_tpso = compat_hits[0]
    elif tpso_hits:
        best_tpso = tpso_hits[0]
    delta_pct = None
    converted_ref = None
    if cgd_hits:
        rec_src = "CGD_DOH_LIST_CSV"
    elif q_hits:
        rec_src = f"VENDOR_QUOTES({len(q_hits)})"
        if len(q_hits) < 3:
            flags.append(f"ONLY_{len(q_hits)}_QUOTE(need>=3 per CGD)")
    elif best_tpso:
        rec_src = f"TPSO_{best_tpso['tier']}({best_tpso['province']})"
        if not best_tpso["unit_compatible"]:
            flags.append(f"UNIT_MISMATCH(excel={unit} vs tpso={best_tpso['unit']})")
            if best_tpso.get("priceCur") is not None:
                conv = try_convert_tpso_to_excel_unit(unit, best_tpso["unit"], float(best_tpso["priceCur"]), best_tpso["name"])
                if conv:
                    converted_ref = {"price_per_excel_unit": conv[0], "formula": conv[1]}
                    if excel_p and conv[0] > 0:
                        delta_pct = round((excel_p - conv[0]) / conv[0] * 100.0, 1)
                        if abs(delta_pct) > 20.0:
                            flags.append(f"DELTA_{delta_pct:+.1f}%_VS_CONVERTED_TPSO({conv[0]:,.2f} {conv[1]})")
        if best_tpso["vat_status"] == "PRICE_VAT_NULL_CHECK_SOURCE":
            flags.append("TPSO_PRICEVAT_NULL")
        ref_p = best_tpso.get("priceCur")
        if ref_p and excel_p and best_tpso["unit_compatible"]:
            delta_pct = round((excel_p - float(ref_p)) / float(ref_p) * 100.0, 1)
            if abs(delta_pct) > 20.0:
                flags.append(f"DELTA_{delta_pct:+.1f}%_VS_TPSO")
    else:
        rec_src = "NEED_QUOTE_OR_DOH_OFFICE"
        if cls == "ASPHALT_REFINERY":
            flags.append("ASPHALT_USE_REFINERY_OR_DOH")
        elif cls == "DOH_OFFICE_LOCAL":
            flags.append("CHECK_DOH_OFFICE_SECTION_5_1")
        else:
            flags.append("NOT_IN_TPSO_NEED_3_QUOTES")

    return {
        **item,
        "cgd_class": cls,
        "cgd_rule_note": cls_note,
        "tpso_queries_used": queries,
        "recommended_source": rec_src,
        "best_tpso": best_tpso,
        "converted_tpso_ref": converted_ref,
        "tpso_candidates": tpso_hits[:12],
        "quote_hits": q_hits,
        "cgd_list_hits": cgd_hits,
        "fy2571_benchmark": bm_summary,
        "delta_vs_tpso_pct": delta_pct,
        "flags": flags,
    }


def run_offline_test() -> int:
    # Verify classifier + synonym queries + unit match + waterfall with synthetic pool
    assert classify_material("ยางแอสฟัลต์ AC 60/70")[0] == "ASPHALT_REFINERY"
    assert classify_material("หินคลุก")[0] == "DOH_OFFICE_LOCAL"
    assert classify_material("เหล็ก Ø 12 มม.")[0] == "STEEL_CEMENT"
    assert _unit_compatible("ลบ.ม.", "ลบ.ม.") and _unit_compatible("ตัน", "ton")
    assert not _unit_compatible("ตัน", "เส้น")

    fake_pool = [
        ("LOCAL_PROVINCE", "ขอนแก่น", 2569, 11, [
            {"commodityCode": "0401", "commodityNameTH": "หินคลุก", "unitName": "ลบ.ม.", "priceCur": 480.0, "priceVAT": 513.6},
        ]),
        ("CENTRAL_10", "ส่วนกลาง", 2569, 11, [
            {"commodityCode": "0405", "commodityNameTH": "ตะแกรงเหล็กเส้นกลม 6 มม.", "unitName": "ตร.ม.", "priceCur": 74.0, "priceVAT": None},
        ]),
    ]
    r1 = match_item_across_sources(
        {"excel_row": 52, "item_no": 4, "material": "หินคลุก", "unit": "ลบ.ม.", "excel_price_thb": 487.0, "excel_haul_km": 145.0, "excel_note": ""},
        fake_pool, [], [], [],
    )
    assert r1["recommended_source"] == "TPSO_LOCAL_PROVINCE(ขอนแก่น)" and r1["delta_vs_tpso_pct"] == 1.5, r1

    r2 = match_item_across_sources(
        {"excel_row": 20, "item_no": 5, "material": "ตะแกรงเหล็ก (FOR CONCRETE SLAB)", "unit": "ตร.ม.", "excel_price_thb": 98.0, "excel_haul_km": 0, "excel_note": ""},
        fake_pool, [], [], [],
    )
    assert r2["recommended_source"] == "TPSO_CENTRAL_10(ส่วนกลาง)" and "TPSO_PRICEVAT_NULL" in r2["flags"], r2

    r3 = match_item_across_sources(
        {"excel_row": 9, "item_no": 1, "material": "ยางแอสฟัลต์ AC 60/70", "unit": "ตัน", "excel_price_thb": 43800.0, "excel_haul_km": 422.0, "excel_note": ""},
        fake_pool,
        [{"item_key": "AC 60/70", "vendor": "A", "price_excl_vat": "43000"}],
        [], [],
    )
    assert r3["recommended_source"] == "VENDOR_QUOTES(1)" and any("NEED>=3" in f.upper() for f in r3["flags"]), r3
    assert try_convert_tpso_to_excel_unit("ลิตร", "แกลลอน", 971.96, "สีน้ำมัน")[0] == 256.79
    assert try_convert_tpso_to_excel_unit("กก.", "ท่อน", 671.96, "เหล็กฉาก หนา 6 มม. ยาว 6 เมตร ขนาด 50 x 50 มม.")[0] == 25.28
    print("OFFLINE TEST OK: CGD 2569 classifier, TPSO local->central cascade, unit conversion, priceVAT=null flag, and 3-quote rule PASSED!")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--xlsm", type=Path, help="DOH .xlsm workbook containing sheet 'แหล่ง_ราคาวัสดุ'")
    ap.add_argument("--province", default="ส่วนกลาง", help="Primary province name or TPSO code (e.g. ขอนแก่น, เชียงใหม่, ส่วนกลาง)")
    ap.add_argument("--fallback-provinces", help="Comma-separated adjacent/fallback provinces")
    ap.add_argument("--cgd-cascade", action="store_true", help="Append ส่วนกลาง (10) after primary & fallback provinces")
    ap.add_argument("--year", type=int)
    ap.add_argument("--month", type=int)
    ap.add_argument("--quotes-csv", type=Path, help="Optional CSV: item_key,vendor,price_excl_vat,price_incl_vat,unit,quote_date,ref")
    ap.add_argument("--cgd-csv", type=Path, help="Optional CSV: item_key,source,price_excl_vat,unit,effective_date,ref")
    ap.add_argument("--benchmark-json", type=Path, help="Optional historical benchmark JSON (REFERENCE_ONLY)")
    ap.add_argument("--no-tpso", action="store_true", help="Skip live TPSO calls (offline benchmark + CSVs only)")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--offline-test", action="store_true")
    args = ap.parse_args()

    if args.offline_test:
        return run_offline_test()
    if not args.xlsm or not args.out:
        ap.error("Provide --xlsm and --out (or --offline-test)")

    items, oil_basis = extract_materials_from_xlsm(args.xlsm)
    quotes = load_csv_sources(args.quotes_csv)
    cgd_rows = load_csv_sources(args.cgd_csv)
    benchmark = load_benchmark(args.benchmark_json)

    tpso_pools: list[tuple[str, str, int, int, list[dict[str, Any]]]] = []
    if not args.no_tpso:
        master, _ = tp.fetch_cached("master_data", "/OpenApi/CmiPrice/Month/MasterData", refresh=args.refresh)
        provs = [args.province]
        if args.fallback_provinces:
            provs.extend(x.strip() for x in args.fallback_provinces.split(",") if x.strip())
        if args.cgd_cascade:
            provs.append("ส่วนกลาง")
        seen: set[str] = set()
        for idx, pn in enumerate(provs):
            pr = tp.resolve_province(master, pn)
            if pr["code"] in seen:
                continue
            seen.add(pr["code"])
            tier = "LOCAL_PROVINCE" if idx == 0 else ("CENTRAL_10" if pr["code"] == "10" else "ADJACENT_PROVINCE")
            res = tp.fetch_province_month(master, pn, year=args.year, month=args.month, refresh=args.refresh, sleep_s=0.6)
            tpso_pools.append((tier, pr["name"], res["year"], res["month"], res["rows"]))

    results = [match_item_across_sources(it, tpso_pools, quotes, cgd_rows, benchmark) for it in items]
    args.out.mkdir(parents=True, exist_ok=True)
    payload = {
        "source_xlsm": str(args.xlsm),
        "oil_basis_in_xlsm": oil_basis,
        "tpso_provinces_loaded": [{"tier": t, "province": p, "period": f"{m}/{y}", "rows": len(r)} for t, p, y, m, r in tpso_pools],
        "item_count": len(results),
        "results": results,
    }
    (args.out / "cgd_price_matrix.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    csv_fields = ["excel_row", "item_no", "material", "unit", "excel_price_thb", "excel_haul_km", "cgd_class", "recommended_source", "tpso_code", "tpso_name", "tpso_priceCur", "tpso_priceVAT", "delta_vs_tpso_pct", "bm_min", "bm_max", "flags"]
    with (args.out / "cgd_price_matrix.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields)
        w.writeheader()
        for r in results:
            bt = r.get("best_tpso") or {}
            bm = r.get("fy2571_benchmark") or {}
            w.writerow({
                "excel_row": r["excel_row"],
                "item_no": r["item_no"],
                "material": r["material"],
                "unit": r["unit"],
                "excel_price_thb": r["excel_price_thb"],
                "excel_haul_km": r["excel_haul_km"],
                "cgd_class": r["cgd_class"],
                "recommended_source": r["recommended_source"],
                "tpso_code": bt.get("code", ""),
                "tpso_name": bt.get("name", ""),
                "tpso_priceCur": bt.get("priceCur", ""),
                "tpso_priceVAT": bt.get("priceVAT", ""),
                "delta_vs_tpso_pct": r["delta_vs_tpso_pct"] if r["delta_vs_tpso_pct"] is not None else "",
                "bm_min": bm.get("min", ""),
                "bm_max": bm.get("max", ""),
                "flags": "; ".join(r["flags"]),
            })

    lines = [
        f"# เทียบราคาวัสดุตามบัญชีกรมบัญชีกลาง 2569 — `{args.xlsm.name}`",
        f"- ฐานน้ำมันใน Excel: `{oil_basis or '-'}`",
        f"- พื้นที่ TPSO ที่โหลด: " + (", ".join(f"{p} {m}/{y} ({len(r)} รายการ)" for _, p, y, m, r in tpso_pools) or "ไม่ได้ดึง TPSO"),
        "",
        "| แถว | รายการวัสดุ | หน่วย | ราคาใน Excel | แหล่งแนะนำ | TPSO (`priceCur` / `priceVAT`) | ต่าง % | อ้างอิง FY2571 | ธงเตือน |",
        "|---:|---|---|---:|---|---:|---:|---|---|",
    ]
    for r in results:
        bt = r.get("best_tpso")
        if bt and bt.get("priceCur") is not None:
            pv_s = f"{bt['priceVAT']:,.2f}" if bt.get("priceVAT") is not None else "null"
            tpso_s = f"{bt['priceCur']:,.2f} / {pv_s} ({bt['province']} {bt['period']})"
        else:
            tpso_s = "-"
        bm = r.get("fy2571_benchmark")
        bm_s = f"{bm['min']:,.0f}–{bm['max']:,.0f}" if bm else "-"
        dp = f"{r['delta_vs_tpso_pct']:+.1f}%" if r["delta_vs_tpso_pct"] is not None else "-"
        lines.append(f"| {r['excel_row']} | {r['material'].replace('|','/')} | {r['unit']} | {r['excel_price_thb']:,.2f} | {r['recommended_source']} | {tpso_s} | {dp} | {bm_s} | {', '.join(r['flags']) or 'OK'} |")
    (args.out / "cgd_price_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Matched {len(results)} material row(s) -> {args.out / 'cgd_price_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
