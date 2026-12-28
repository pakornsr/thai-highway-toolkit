#!/usr/bin/env python3
"""Read-only integrity, formula-cache, wrapText, and wording auditor for DOH `.xlsm` workbooks.

Usage:
  python3 audit_xlsm.py /path/to/file.xlsm [...] [--json] [--expected-budget 15000000]
                        [--expected-oil-band "40.00 - 40.99"] [--signer "ชื่อผู้ลงนาม"]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import lxml.etree as ET

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
MC_IGNORABLE = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Ignorable"
R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

FORBIDDEN_INTERNAL_TERMS = (
    "Online Plan",
    "onlineplan",
    "เกลี่ย",
    "จัดสรร",
    "BD7002",
    "15 ลบ",
    "ปรับลด",
    "Oil_No",
    "แคป 399",
    "แคป399",
)
KEY_SIGNER_SHEETS = (
    "Detail", "Cover", "ปกแผน", "สรุป (2)", "รายประมาณการ (2)", "Form1", "Form2", "Form3", "บก.01"
)
CALC_SHEET_KEYWORDS = ("รายละเอียดการคำนว", "รายการคำนว", "รายละเอียดคำนว")
PRINT_SHEET_CANDIDATES = (
    "ปกแผน", "สรุป (2)", "รายประมาณการ (2)", "ชนิดวัสดุ (2)", "Form1", "Form2", "Form3",
    "บก.01", "Cover", "แหล่ง_ราคาวัสดุ", "สรุปค่าวัสดุ",
)


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    return ["".join(t.text or "" for t in si.findall(".//m:t", NS)) for si in sst.findall("m:si", NS)]


def _sheet_map(zf: zipfile.ZipFile) -> list[tuple[str, str, str]]:
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_map = {el.get("Id"): el.get("Target") for el in rels}
    out: list[tuple[str, str, str]] = []
    for el in wb.findall(".//m:sheet", NS):
        name = el.get("name") or ""
        sid = el.get("sheetId") or ""
        tgt = (rel_map.get(el.get(R_ID)) or "").lstrip("/")
        if tgt and not tgt.startswith("xl/"):
            tgt = "xl/" + tgt
        if tgt in zf.namelist():
            out.append((sid, name, tgt))
    return out


def _read_style_wraps(zf: zipfile.ZipFile) -> set[int]:
    if "xl/styles.xml" not in zf.namelist():
        return set()
    st = ET.fromstring(zf.read("xl/styles.xml"))
    wrapped: set[int] = set()
    xfs = st.find("m:cellXfs", NS)
    if xfs is None:
        return wrapped
    for idx, xf in enumerate(xfs.findall("m:xf", NS)):
        al = xf.find("m:alignment", NS)
        if al is not None and al.get("wrapText") in ("1", "true"):
            wrapped.add(idx)
    return wrapped


def _cell_text(c: ET._Element, ss: list[str]) -> str | None:
    t = c.get("t")
    if t == "inlineStr":
        return "".join(x.text or "" for x in c.findall(".//m:t", NS))
    v = c.find("m:v", NS)
    if v is None or v.text is None:
        return None
    if t == "s":
        idx = int(v.text)
        return ss[idx] if 0 <= idx < len(ss) else None
    return v.text


def _cell_float(root: ET._Element, coord: str, ss: list[str]) -> float | None:
    c = root.find(f".//m:c[@r='{coord}']", NS)
    if c is None:
        return None
    txt = _cell_text(c, ss)
    if txt is None:
        return None
    try:
        return float(txt.replace(",", "").strip())
    except ValueError:
        return None


def _check_xml_ns_health(raw_bytes: bytes) -> list[str]:
    issues: list[str] = []
    text = raw_bytes.decode("utf-8", errors="replace")
    if re.search(r"<ns\d+:|\sxmlns:ns\d+=", text):
        issues.append("auto-renamed nsN prefix (xml.etree corruption risk)")
    try:
        root = ET.fromstring(raw_bytes)
    except ET.XMLSyntaxError as exc:
        return [f"XML syntax error: {exc}"]
    ign = root.get(MC_IGNORABLE)
    if ign:
        bound = set(k for k in root.nsmap.keys() if k is not None)
        for prefix in ign.split():
            if prefix not in bound:
                issues.append(f"unbound mc:Ignorable prefix '{prefix}'")
    return issues


def audit_file(
    path: Path,
    expected_budget: float | None = None,
    expected_oil_band: str | None = None,
    expected_signers: list[str] | None = None,
) -> dict[str, Any]:
    res: dict[str, Any] = {"file": str(path), "name": path.name, "exists": path.exists()}
    if not path.exists():
        res["ok"] = False
        res["errors"] = ["File not found"]
        return res

    errors: list[str] = []
    warnings: list[str] = []

    with zipfile.ZipFile(path, "r") as zf:
        bad_crc = zf.testzip()
        if bad_crc is not None:
            errors.append(f"ZIP CRC error in {bad_crc}")
        names = set(zf.namelist())
        res["has_vba"] = "xl/vbaProject.bin" in names

        # 1. XML namespace & mc:Ignorable health on core parts + sheets
        xml_targets = [n for n in names if n.startswith("xl/") and n.endswith(".xml") and ("worksheets/sheet" in n or n in ("xl/workbook.xml", "xl/styles.xml", "xl/calcChain.xml"))]
        xml_issues: dict[str, list[str]] = {}
        for nm in sorted(xml_targets):
            iss = _check_xml_ns_health(zf.read(nm))
            if iss:
                xml_issues[nm] = iss
        if xml_issues:
            errors.append(f"XML/ns issues in {len(xml_issues)} part(s): {list(xml_issues.items())[:3]}")
        res["xml_issues"] = xml_issues

        ss = _load_shared_strings(zf)
        sheets = _sheet_map(zf)
        by_name = {name: (sid, tgt) for sid, name, tgt in sheets}
        by_sid = {sid: (name, tgt) for sid, name, tgt in sheets}
        wrapped_styles = _read_style_wraps(zf)
        res["sheet_count"] = len(sheets)

        # Cache parsed sheet XML lazily
        parsed_cache: dict[str, ET._Element] = {}
        def get_root(tgt: str) -> ET._Element:
            if tgt not in parsed_cache:
                parsed_cache[tgt] = ET.fromstring(zf.read(tgt))
            return parsed_cache[tgt]

        # 2. calcChain.xml stale reference check (entries in calcChain without <f> in sheet)
        stale_calc: list[str] = []
        if "xl/calcChain.xml" in names:
            cc = ET.fromstring(zf.read("xl/calcChain.xml"))
            cur_sid = ""
            # Track shared-formula slave cells? Check any <c> with <f> OR skip if sheet has shared <f>
            formula_cells_by_sid: dict[str, set[str]] = {}
            for ch in cc.findall("m:c", NS):
                sid = ch.get("i") or cur_sid
                cur_sid = sid
                ref = ch.get("r")
                if not sid or not ref or sid not in by_sid:
                    continue
                if sid not in formula_cells_by_sid:
                    sname, tgt = by_sid[sid]
                    root = get_root(tgt)
                    formula_cells_by_sid[sid] = {
                        c.get("r") for c in root.findall(".//m:c", NS) if c.find("m:f", NS) is not None and c.get("r")
                    }
                if ref not in formula_cells_by_sid[sid]:
                    stale_calc.append(f"{by_sid[sid][0]}!{ref}")
        res["stale_calc_chain"] = stale_calc[:20]
        res["stale_calc_count"] = len(stale_calc)
        if stale_calc:
            errors.append(f"calcChain.xml has {len(stale_calc)} stale ref(s): {stale_calc[:5]}")

        # 3. Oil band, lengths, totals, signers
        def sheet_cell(sname: str, coord: str) -> str | None:
            if sname not in by_name:
                return None
            root = get_root(by_name[sname][1])
            c = root.find(f".//m:c[@r='{coord}']", NS)
            return _cell_text(c, ss) if c is not None else None

        oil_f1 = sheet_cell("Form1", "I4")
        oil_mat = sheet_cell("สรุปค่าวัสดุ", "E4")
        res["oil_form1"] = oil_f1
        res["oil_material"] = oil_mat
        if expected_oil_band:
            if not (oil_f1 and expected_oil_band in oil_f1 and oil_mat and expected_oil_band in oil_mat):
                warnings.append(f"Oil band '{expected_oil_band}' mismatch: Form1={oil_f1!r} | วัสดุ={oil_mat!r}")

        res["length_form2"] = sheet_cell("Form2", "R4")
        res["length_form3"] = sheet_cell("Form3", "H6")
        if res["length_form2"] and res["length_form3"] and res["length_form2"] != res["length_form3"]:
            warnings.append(f"Length mismatch: Form2!R4={res['length_form2']!r} vs Form3!H6={res['length_form3']!r}")

        totals: dict[str, float | None] = {}
        for sname, coord in (("Form2", "R511"), ("Form3", "G7"), ("Form3", "G534"), ("สรุป (2)", "G8")):
            if sname in by_name:
                totals[f"{sname}!{coord}"] = _cell_float(get_root(by_name[sname][1]), coord, ss)
        res["totals"] = totals
        if expected_budget is not None:
            mism = [k for k, v in totals.items() if v is not None and abs(v - expected_budget) >= 0.01]
            if mism:
                errors.append(f"Budget total mismatch vs {expected_budget:,.2f}: {mism}")

        if expected_signers:
            parts: list[str] = []
            for sname in KEY_SIGNER_SHEETS:
                if sname not in by_name:
                    continue
                for c in get_root(by_name[sname][1]).findall(".//m:c", NS):
                    txt = _cell_text(c, ss)
                    if txt:
                        parts.append(txt)
            joined = re.sub(r"\s+", " ", " ".join(parts))
            missing = [s for s in expected_signers if re.sub(r"\s+", " ", s) not in joined]
            res["missing_signers"] = missing
            if missing:
                warnings.append(f"Missing signer(s): {missing}")

        # 4. Newline without wrapText check on key print sheets
        nl_no_wrap: list[str] = []
        for sname in PRINT_SHEET_CANDIDATES:
            if sname not in by_name:
                continue
            root = get_root(by_name[sname][1])
            for c in root.findall(".//m:c", NS):
                txt = _cell_text(c, ss)
                if txt and "\n" in txt:
                    s_idx = int(c.get("s") or 0)
                    if s_idx not in wrapped_styles:
                        nl_no_wrap.append(f"{sname}!{c.get('r')}")
        res["nl_no_wrap_count"] = len(nl_no_wrap)
        res["nl_no_wrap_sample"] = nl_no_wrap[:10]
        if nl_no_wrap:
            warnings.append(f"{len(nl_no_wrap)} cell(s) have '\\n' without wrapText: {nl_no_wrap[:5]}")

        # 5. Forbidden internal terms inside calculation sheets
        forbidden_hits: list[str] = []
        for sid, sname, tgt in sheets:
            if not any(kw in sname for kw in CALC_SHEET_KEYWORDS):
                continue
            root = get_root(tgt)
            for c in root.findall(".//m:c", NS):
                txt = _cell_text(c, ss)
                if not txt:
                    continue
                for term in FORBIDDEN_INTERNAL_TERMS:
                    if term.lower() in txt.lower():
                        forbidden_hits.append(f"{sname}!{c.get('r')}:{term}")
                        break
        res["forbidden_calc_terms"] = forbidden_hits[:15]
        if forbidden_hits:
            warnings.append(f"Internal wording found in calc sheet(s): {forbidden_hits[:5]}")

    res["errors"] = errors
    res["warnings"] = warnings
    res["ok"] = not errors
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--expected-budget", type=float)
    ap.add_argument("--expected-oil-band")
    ap.add_argument("--signer", action="append")
    args = ap.parse_args()

    results = [
        audit_file(
            fp,
            expected_budget=args.expected_budget,
            expected_oil_band=args.expected_oil_band,
            expected_signers=args.signer,
        )
        for fp in args.files
    ]
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for r in results:
            status = "PASS" if r["ok"] and not r.get("warnings") else ("WARN" if r["ok"] else "FAIL")
            print(f"[{status}] {r['name']} | vba={r.get('has_vba')} sheets={r.get('sheet_count')} stale_calc={r.get('stale_calc_count')} nl_no_wrap={r.get('nl_no_wrap_count')} forbidden={len(r.get('forbidden_calc_terms', []))}")
            for e in r.get("errors", []):
                print(f"  ERR : {e}")
            for w in r.get("warnings", []):
                print(f"  WARN: {w}")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
