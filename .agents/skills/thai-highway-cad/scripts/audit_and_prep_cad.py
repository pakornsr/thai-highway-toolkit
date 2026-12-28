#!/usr/bin/env python3
"""Audit Thai Highway DXF/DWG drawings for common CAD issues and prepare safe CADCraft launchers.

Never modifies source .dwg/.dxf files! DWG inputs are converted into a temp folder via `dwg2dxf`.

Checks common recurring issues in Thai highway CAD drawings:
1. DXF version (AC1009/AC1015/newer) & `THAI_UNI` style check
2. `thai_uni.shx` co-location beside the DXF
3. Legacy SHX fonts unsupported natively by CADCraft (generates fallback note)
4. Empty junk MTEXT entities
5. Far-away stray duplicate entities (`|x|` or `|y| > 8000` relative to median cluster)
6. Leftover template / typo strings (`สำรวจโดยงานไฟฟ้า`, `ผังการเดินสายไฟ`, `ระหว่าง ที่`)
7. Outdated history-table years (`2564–2567`) when newer FY years are expected
8. Installed Thai TTF fonts on macOS for CADCraft launch script (`--make-launcher`)

Usage:
  python3 audit_and_prep_cad.py drawing.dxf [--json] [--make-launcher /path/to/out_dir]
  python3 audit_and_prep_cad.py --offline-test
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import ezdxf

CADCRAFT_BIN = Path("cadcraft")
FONT_DIRS = (Path.home() / "Library" / "Fonts", Path("/Library/Fonts"))
UNSUPPORTED_SHX_WARN = (
    "thai_uni.shx", "thai.shx", "cordia.shx", "cordia2.shx", "angsana.shx",
    "romans.shx", "txt.shx", "thai-eng1.shx", "วชิรพันธ์.shx", "rid_te",
)
LEFTOVER_PATTERNS: list[tuple[str, str]] = [
    ("สำรวจโดยงานไฟฟ้า", "Leftover electrical template note"),
    ("ผังการเดินสายไฟ", "Leftover electrical layout note"),
    ("ระหว่าง ที่", "Typo double preposition 'ระหว่าง ที่'"),
]


def decode_u(s: str) -> str:
    return re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s or "")


def find_thai_ttfs() -> list[str]:
    hits = []
    for d in FONT_DIRS:
        if not d.exists():
            continue
        for fp in d.iterdir():
            if fp.suffix.lower() in (".ttf", ".otf") and re.search(r"sarabun|thonburi|cordia|angsana", fp.name, re.I):
                hits.append(fp.name)
    return sorted(set(hits))


def _entity_xy(e: Any) -> tuple[float, float] | None:
    for attr in ("insert", "start", "center"):
        if e.dxf.hasattr(attr):
            p = getattr(e.dxf, attr)
            return float(p.x), float(p.y)
    return None


def _convert_dwg_to_temp_dxf(dwg_path: Path, tmp_dir: Path) -> Path:
    dwg2dxf = shutil.which("dwg2dxf")
    if not dwg2dxf:
        raise RuntimeError("dwg2dxf not found in PATH — convert DWG to DXF first.")
    out_dxf = tmp_dir / (dwg_path.stem + ".dxf")
    r = subprocess.run([dwg2dxf, "-o", str(out_dxf), str(dwg_path)], capture_output=True, text=True)
    if r.returncode != 0 or not out_dxf.exists():
        raise RuntimeError(f"dwg2dxf failed: {r.stderr[:300]}")
    return out_dxf


def audit_dxf(src_path: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        dxf_path = src_path
        converted_from_dwg = False
        if src_path.suffix.lower() == ".dwg":
            dxf_path = _convert_dwg_to_temp_dxf(src_path, Path(td))
            converted_from_dwg = True

        doc = ezdxf.readfile(str(dxf_path))
        msp = doc.modelspace()
        ver = doc.dxfversion
        warnings: list[str] = []
        info: dict[str, Any] = {}

        # 1. Styles & SHX compatibility
        styles = []
        shx_fonts = []
        has_thai_uni_style = False
        for st in doc.styles:
            fn = (st.dxf.get("font") or "").strip()
            styles.append({"name": st.dxf.name, "font": fn, "bigfont": (st.dxf.get("bigfont") or "").strip()})
            if "thai_uni" in st.dxf.name.lower() or "thai_uni" in fn.lower():
                has_thai_uni_style = True
            if fn and (fn.lower().endswith(".shx") or fn.lower() in UNSUPPORTED_SHX_WARN):
                shx_fonts.append(fn)
        shx_fonts = sorted(set(shx_fonts))
        if shx_fonts:
            warnings.append(f"CADCraft 0.22.1 cannot natively render SHX font(s): {shx_fonts} — launch with CADCRAFT_FONTALT=Sarabun")
        if not has_thai_uni_style:
            warnings.append("Missing THAI_UNI style pointing to thai_uni.shx")

        # 2. thai_uni.shx co-location check (on original source directory)
        shx_colocated = (src_path.parent / "thai_uni.shx").exists()
        if not shx_colocated:
            warnings.append(f"thai_uni.shx not found beside {src_path.name} (required for 450 DPI plotter / AutoCAD)")

        # 3. Entity checks
        empty_mtext = 0
        leftover_hits = []
        old_years = []
        xs, ys = [], []
        entity_count = 0
        text_count = 0
        layer_counts: dict[str, int] = {}

        for e in msp:
            entity_count += 1
            lay = getattr(e.dxf, "layer", "0")
            layer_counts[lay] = layer_counts.get(lay, 0) + 1
            xy = _entity_xy(e)
            if xy is not None:
                xs.append(xy[0])
                ys.append(xy[1])
            et = e.dxftype()
            if et == "MTEXT":
                text_count += 1
                txt = decode_u(e.text).strip()
                if not txt:
                    empty_mtext += 1
            elif et == "TEXT":
                text_count += 1
                txt = decode_u(e.dxf.text).strip()
            else:
                continue

            for pat, reason in LEFTOVER_PATTERNS:
                if pat in txt:
                    leftover_hits.append({"handle": e.dxf.handle, "pattern": pat, "reason": reason})
            if re.fullmatch(r"256[4-7]", txt):
                old_years.append({"handle": e.dxf.handle, "year": txt})

        # 4. Far-away outlier entities (catches stray giant duplicate maps)
        outlier_count = 0
        bbox_main = None
        if xs and ys:
            mx, my = statistics.median(xs), statistics.median(ys)
            in_x, in_y = [], []
            for x, y in zip(xs, ys):
                if abs(x - mx) > 8000 or abs(y - my) > 8000:
                    outlier_count += 1
                else:
                    in_x.append(x)
                    in_y.append(y)
            if in_x and in_y:
                bbox_main = [round(min(in_x), 1), round(min(in_y), 1), round(max(in_x), 1), round(max(in_y), 1)]

        if empty_mtext:
            warnings.append(f"{empty_mtext} empty junk MTEXT entity(ies)")
        if outlier_count:
            warnings.append(f"{outlier_count} far-away stray entity(ies) (>8000 units from main cluster — check duplicate map!)")
        if leftover_hits:
            warnings.append(f"{len(leftover_hits)} leftover template/typo string(s): {[h['pattern'] for h in leftover_hits[:5]]}")
        if old_years:
            warnings.append(f"{len(old_years)} potentially outdated history year label(s): {sorted({h['year'] for h in old_years})}")

        # 5. Detect Thai TTFs installed for CADCraft
        ttfs = find_thai_ttfs()
        font_alt = "Sarabun" if any("Sarabun-Regular" in f for f in ttfs) else ("THSarabunNew" if any("THSarabunNew" in f for f in ttfs) else "Thonburi")

        return {
            "file": str(src_path),
            "converted_from_dwg": converted_from_dwg,
            "dxf_version": ver,
            "entity_count": entity_count,
            "text_count": text_count,
            "style_count": len(styles),
            "has_thai_uni_style": has_thai_uni_style,
            "thai_uni_shx_colocated": shx_colocated,
            "shx_fonts_needing_fallback": shx_fonts,
            "empty_mtext_count": empty_mtext,
            "outlier_entity_count": outlier_count,
            "leftover_hits": leftover_hits,
            "old_year_labels": old_years,
            "main_bbox": bbox_main,
            "top_layers": sorted(layer_counts.items(), key=lambda kv: -kv[1])[:10],
            "cadcraft_bin_exists": CADCRAFT_BIN.exists(),
            "recommended_fontalt": font_alt,
            "warnings": warnings,
            "status": "WARN" if warnings else "PASS",
        }


def write_cadcraft_launcher(target_drawing: Path, out_dir: Path, font_alt: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    launcher = out_dir / f"open_{re.sub(r'[^0-9A-Za-zก-๙_]+', '_', target_drawing.stem)}.sh"
    script = f"""#!/usr/bin/env zsh
set -euo pipefail
# Safe launcher for CADCraft 0.22.1 with Thai TTF fallback (does NOT modify the drawing!)
export CADCRAFT_FONTALT='{font_alt}'
export CADCRAFT_FONTFALLBACK='{font_alt},THSarabunNew,Thonburi,Arial'
exec "{CADCRAFT_BIN}" "{target_drawing}"
"""
    launcher.write_text(script, encoding="utf-8")
    os.chmod(launcher, 0o755)
    return launcher


def run_offline_test() -> int:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "test_bugs.dxf"
        doc = ezdxf.new("R2000")
        doc.styles.add("OLD_CORDIA", font="cordia2.shx")
        msp = doc.modelspace()
        msp.add_text("สำรวจโดยงานไฟฟ้า", dxfattribs={"insert": (120, 60), "height": 2.0})
        msp.add_text("2566", dxfattribs={"insert": (130, 70), "height": 1.8})
        msp.add_mtext("", dxfattribs={"insert": (140, 80)})
        msp.add_line((-25000, 0), (-24900, 100))
        doc.saveas(str(p))

        rep = audit_dxf(p)
        assert rep["dxf_version"] == "AC1015"
        assert "cordia2.shx" in rep["shx_fonts_needing_fallback"], rep
        assert rep["empty_mtext_count"] == 1, rep
        assert rep["outlier_entity_count"] == 1, rep
        assert len(rep["leftover_hits"]) == 1, rep
        assert len(rep["old_year_labels"]) == 1, rep
        assert not rep["thai_uni_shx_colocated"], rep
        ln = write_cadcraft_launcher(p, Path(td) / "launch", rep["recommended_fontalt"])
        assert ln.exists() and "CADCRAFT_FONTALT=" in ln.read_text(encoding="utf-8")
    print("OFFLINE TEST OK: SHX fallback, empty MTEXT, stray outlier, leftover note, old year, launcher PASSED!")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("drawing", nargs="?", type=Path)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--make-launcher", type=Path, help="Directory to write open_*.sh launcher for CADCraft 0.22.1")
    ap.add_argument("--offline-test", action="store_true")
    args = ap.parse_args()
    if args.offline_test:
        return run_offline_test()
    if not args.drawing or not args.drawing.exists():
        ap.error("Provide an existing .dxf or .dwg path (or --offline-test).")

    rep = audit_dxf(args.drawing)
    if args.make_launcher:
        ln = write_cadcraft_launcher(args.drawing.resolve(), args.make_launcher, rep["recommended_fontalt"])
        rep["launcher_path"] = str(ln)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"[{rep['status']}] {Path(rep['file']).name} | {rep['dxf_version']} | entities={rep['entity_count']} texts={rep['text_count']} | thai_uni.shx={rep['thai_uni_shx_colocated']} | bbox={rep['main_bbox']}")
        for w in rep["warnings"]:
            print(f"  WARN: {w}")
        if rep.get("launcher_path"):
            print(f"  Launcher: {rep['launcher_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
