#!/usr/bin/env python3
"""Health check, syntax validator, and portable ZIP exporter for Thai Highway Engineering AI Skills.

Usage:
  python3 scripts/audit_skills.py
  python3 scripts/audit_skills.py --export-pack outputs/thai_highway_skills.zip
"""
from __future__ import annotations

import argparse
import py_compile
import re
import zipfile
from pathlib import Path

TOOLKIT_ROOT = Path(__file__).resolve().parents[1]
TOOLKIT_SKILLS = TOOLKIT_ROOT / ".agents" / "skills"

SIZE_WARN_BYTES = 16 * 1024
GENERIC_SECRET_PATTERNS = (
    (r"AIza[0-9A-Za-z_-]{35}", "Google API key"),
    (r"ghp_[0-9A-Za-z]{36}", "GitHub PAT"),
    (r"sk-[0-9A-Za-z]{20,}", "API secret key"),
)
LOCKIN_PATTERNS = re.compile(r"\b(Library skill|load_workspace_dependencies|write_stdin|Spreadsheets)\b", re.I)


def audit_all() -> int:
    issues = 0
    warnings = 0

    print("=== SKILL HEALTH AUDIT ===")
    for md in sorted(TOOLKIT_SKILLS.glob("*/SKILL.md")):
        name = md.parent.name
        if name.startswith("."):
            continue
        txt = md.read_text(encoding="utf-8")
        sz = md.stat().st_size
        flags: list[str] = []
        if not (txt.startswith("---\n") and "\nname:" in txt[:400] and "\ndescription:" in txt[:1000]):
            flags.append("ERR:frontmatter")
            issues += 1
        if sz > SIZE_WARN_BYTES:
            flags.append(f"WARN:size={sz}B>{SIZE_WARN_BYTES}B")
            warnings += 1
        locks = sorted(set(m.group(0) for m in LOCKIN_PATTERNS.finditer(txt)))
        if locks:
            flags.append(f"WARN:vendor_lock={locks}")
            warnings += 1
        for m in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", txt):
            href = m.group(1)
            if href.startswith(("http://", "https://", "#")):
                continue
            if not (md.parent / href).resolve().exists():
                flags.append(f"ERR:broken_link={href}")
                issues += 1
        for pat, desc in GENERIC_SECRET_PATTERNS:
            if re.search(pat, txt):
                flags.append(f"ERR:{desc}")
                issues += 1
        sdir = md.parent / "scripts"
        if sdir.exists():
            for py in sdir.glob("*.py"):
                try:
                    py_compile.compile(str(py), doraise=True)
                except py_compile.PyCompileError as exc:
                    flags.append(f"ERR:py_compile({py.name}):{exc.msg}")
                    issues += 1
        status = "ERR" if any(f.startswith("ERR:") for f in flags) else ("WARN" if flags else "OK")
        print(f"  [{status:4s}] {name:30s} {sz:6d}B {' | '.join(flags)}")

    print(f"\nSUMMARY: errors={issues}, warnings={warnings}")
    return 1 if issues else 0


def export_pack(out_zip: Path) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    added = 0
    skill_count = 0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for top in (TOOLKIT_ROOT / "AGENTS.md", TOOLKIT_ROOT / "SKILL_PORTABILITY_AND_MODELS.md"):
            if top.exists():
                zf.write(top, top.name)
                added += 1
        for sdir in sorted(TOOLKIT_SKILLS.iterdir()):
            if not sdir.is_dir() or sdir.name.startswith(".") or not (sdir / "SKILL.md").exists():
                continue
            skill_count += 1
            for fp in sorted(sdir.rglob("*")):
                if not fp.is_file() or fp.name == ".DS_Store" or "__pycache__" in fp.parts or fp.suffix == ".pyc":
                    continue
                rel = Path("skills") / sdir.name / fp.relative_to(sdir)
                zf.write(fp, str(rel))
                added += 1
    print(f"Exported portable skill pack: {out_zip} ({added} files, {skill_count} skills)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--export-pack", type=Path, help="Create a clean model-portable zip bundle.")
    args = ap.parse_args()
    if args.export_pack:
        export_pack(args.export_pack)
    return audit_all()


if __name__ == "__main__":
    raise SystemExit(main())
