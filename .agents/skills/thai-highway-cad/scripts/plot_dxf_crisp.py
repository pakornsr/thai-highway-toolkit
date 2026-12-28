#!/usr/bin/env python3
"""Reusable Monochrome A3 DXF-to-PNG Vector Plotter for Thai Highway CAD (300 or 450 DPI, 2x supersampled).

- Thai + digits 0-9 + ( ) , - . / = @ : pure vector strokes from `thai_uni.shx`
- English A-Z, a-z & symbols (+ % : " ' _ & # * [ ] ! ? ° ± Ø – —): matching single-stroke AutoCAD Simplex
- Proper draw order: road/hatch -> SHIELD_BG white polygons -> TEXT/MTEXT
- Auto-detects standard A3 sheet frames (`[0,0,420,297]`, `+470 mm` slots),
  or plots explicit `--window x1,y1,x2,y2`.

Usage:
  python3 plot_dxf_crisp.py drawing.dxf --out-dir /path/to/plots [--dpi 300|450]
  python3 plot_dxf_crisp.py drawing.dxf --window 0,0,420,297 --out /path/to/sheet1.png
  python3 plot_dxf_crisp.py --offline-test
"""
from __future__ import annotations

import argparse
import math
import re
import tempfile
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf.fonts import shapefile
from ezdxf.path import make_path
from PIL import Image, ImageDraw

DEFAULT_SHX_CANDIDATES = (
    Path(__file__).resolve().parents[4] / "assets" / "fonts" / "thai_uni.shx",
    Path("assets/fonts/thai_uni.shx"),
)

STANDARD_A3_SLOTS: list[tuple[str, tuple[float, float, float, float]]] = [
    ("plot_00_แผนที่ควบคุม.png", (-456.0, 4.0, -42.0, 293.0)),
    ("plot_01_แผนที่สังเขป.png", (0.0, 0.0, 420.0, 297.0)),
    ("plot_02_ก่อนการปรับปรุง.png", (470.0, 0.0, 890.0, 297.0)),
    ("plot_03_หลังการปรับปรุง.png", (940.0, 0.0, 1360.0, 297.0)),
    ("plot_04_สายรอง_แผนที่สังเขป.png", (1410.0, 0.0, 1830.0, 297.0)),
    ("plot_05_สายรอง_ก่อนการปรับปรุง.png", (1880.0, 0.0, 2300.0, 297.0)),
    ("plot_06_สายรอง_หลังการปรับปรุง.png", (2350.0, 0.0, 2770.0, 297.0)),
]


def _arc(cx: float, cy: float, rx: float, ry: float, a0: float, a1: float, steps: int = 12) -> list[tuple[float, float]]:
    return [
        (cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
         cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / steps)))
        for i in range(steps + 1)
    ]


SIMPLEX: dict[str, tuple[float, list[list[tuple[float, float]]]]] = {
    'A': (0.78, [[(0.0, 0.0), (0.32, 1.0), (0.64, 0.0)], [(0.11, 0.34), (0.53, 0.34)]]),
    'B': (0.76, [[(0.0, 0.0), (0.0, 1.0), (0.38, 1.0)] + _arc(0.38, 0.76, 0.22, 0.24, 90, -90, 10) + [(0.0, 0.52)],
                 [(0.38, 0.52)] + _arc(0.38, 0.26, 0.24, 0.26, 90, -90, 10) + [(0.0, 0.0)]]),
    'C': (0.76, [_arc(0.34, 0.50, 0.34, 0.50, 35, 325, 18)]),
    'D': (0.78, [[(0.0, 0.0), (0.0, 1.0), (0.28, 1.0)] + _arc(0.28, 0.50, 0.36, 0.50, 90, -90, 14) + [(0.0, 0.0)]]),
    'E': (0.72, [[(0.56, 1.0), (0.0, 1.0), (0.0, 0.0), (0.58, 0.0)], [(0.0, 0.52), (0.46, 0.52)]]),
    'F': (0.68, [[(0.54, 1.0), (0.0, 1.0), (0.0, 0.0)], [(0.0, 0.52), (0.44, 0.52)]]),
    'G': (0.80, [_arc(0.35, 0.50, 0.35, 0.50, 35, 360, 18) + [(0.70, 0.44), (0.42, 0.44)]]),
    'H': (0.78, [[(0.0, 0.0), (0.0, 1.0)], [(0.62, 0.0), (0.62, 1.0)], [(0.0, 0.52), (0.62, 0.52)]]),
    'I': (0.38, [[(0.19, 0.0), (0.19, 1.0)], [(0.06, 1.0), (0.32, 1.0)], [(0.06, 0.0), (0.32, 0.0)]]),
    'J': (0.66, [[(0.48, 1.0), (0.48, 0.26)] + _arc(0.24, 0.26, 0.24, 0.26, 0, -170, 10)]),
    'K': (0.76, [[(0.0, 0.0), (0.0, 1.0)], [(0.60, 1.0), (0.0, 0.38)], [(0.20, 0.58), (0.62, 0.0)]]),
    'L': (0.68, [[(0.0, 1.0), (0.0, 0.0), (0.56, 0.0)]]),
    'M': (0.90, [[(0.0, 0.0), (0.0, 1.0), (0.37, 0.05), (0.74, 1.0), (0.74, 0.0)]]),
    'N': (0.78, [[(0.0, 0.0), (0.0, 1.0), (0.62, 0.0), (0.62, 1.0)]]),
    'O': (0.82, [_arc(0.34, 0.50, 0.34, 0.50, 0, 360, 20)]),
    'P': (0.74, [[(0.0, 0.0), (0.0, 1.0), (0.36, 1.0)] + _arc(0.36, 0.74, 0.24, 0.26, 90, -90, 12) + [(0.0, 0.48)]]),
    'Q': (0.82, [_arc(0.34, 0.50, 0.34, 0.50, 0, 360, 20), [(0.42, 0.22), (0.70, -0.06)]]),
    'R': (0.76, [[(0.0, 0.0), (0.0, 1.0), (0.36, 1.0)] + _arc(0.36, 0.74, 0.24, 0.26, 90, -90, 12) + [(0.0, 0.48)], [(0.32, 0.48), (0.62, 0.0)]]),
    'S': (0.74, [_arc(0.30, 0.76, 0.28, 0.24, 25, 270, 12) + _arc(0.30, 0.26, 0.30, 0.26, 90, -155, 12)]),
    'T': (0.74, [[(0.0, 1.0), (0.64, 1.0)], [(0.32, 1.0), (0.32, 0.0)]]),
    'U': (0.78, [[(0.0, 1.0), (0.0, 0.30)] + _arc(0.31, 0.30, 0.31, 0.30, 180, 360, 12) + [(0.62, 1.0)]]),
    'V': (0.76, [[(0.0, 1.0), (0.32, 0.0), (0.64, 1.0)]]),
    'W': (0.96, [[(0.0, 1.0), (0.18, 0.0), (0.40, 0.72), (0.62, 0.0), (0.80, 1.0)]]),
    'X': (0.74, [[(0.0, 1.0), (0.60, 0.0)], [(0.60, 1.0), (0.0, 0.0)]]),
    'Y': (0.74, [[(0.0, 1.0), (0.32, 0.48), (0.64, 1.0)], [(0.32, 0.48), (0.32, 0.0)]]),
    'Z': (0.74, [[(0.0, 1.0), (0.60, 1.0), (0.0, 0.0), (0.60, 0.0)]]),
    'a': (0.66, [_arc(0.25, 0.34, 0.25, 0.34, 0, 360, 16), [(0.50, 0.68), (0.50, 0.0)]]),
    'b': (0.66, [[(0.0, 1.0), (0.0, 0.0)], _arc(0.25, 0.34, 0.25, 0.34, 0, 360, 16)]),
    'c': (0.62, [_arc(0.26, 0.34, 0.26, 0.34, 35, 325, 14)]),
    'd': (0.66, [[(0.50, 1.0), (0.50, 0.0)], _arc(0.25, 0.34, 0.25, 0.34, 0, 360, 16)]),
    'e': (0.64, [[(0.0, 0.36), (0.50, 0.36)] + _arc(0.25, 0.34, 0.25, 0.34, 5, 325, 14)]),
    'f': (0.46, [[(0.18, 0.0), (0.18, 0.84)] + _arc(0.30, 0.84, 0.12, 0.16, 180, 60, 8), [(0.02, 0.66), (0.36, 0.66)]]),
    'g': (0.66, [_arc(0.25, 0.34, 0.25, 0.34, 0, 360, 16), [(0.50, 0.68), (0.50, -0.10)] + _arc(0.25, -0.10, 0.25, 0.18, 0, -165, 10)]),
    'h': (0.64, [[(0.0, 1.0), (0.0, 0.0)], [(0.0, 0.48)] + _arc(0.24, 0.48, 0.24, 0.20, 180, 0, 10) + [(0.48, 0.0)]]),
    'i': (0.30, [[(0.15, 0.0), (0.15, 0.66)], _arc(0.15, 0.90, 0.03, 0.03, 0, 360, 6)]),
    'j': (0.34, [[(0.20, 0.66), (0.20, -0.12)] + _arc(0.06, -0.12, 0.14, 0.14, 0, -150, 8), _arc(0.20, 0.90, 0.03, 0.03, 0, 360, 6)]),
    'k': (0.60, [[(0.0, 1.0), (0.0, 0.0)], [(0.46, 0.66), (0.0, 0.24)], [(0.16, 0.38), (0.48, 0.0)]]),
    'l': (0.30, [[(0.15, 1.0), (0.15, 0.0)]]),
    'm': (0.88, [[(0.0, 0.68), (0.0, 0.0)], [(0.0, 0.50)] + _arc(0.18, 0.50, 0.18, 0.18, 180, 0, 8) + [(0.36, 0.0)], [(0.36, 0.50)] + _arc(0.54, 0.50, 0.18, 0.18, 180, 0, 8) + [(0.72, 0.0)]]),
    'n': (0.64, [[(0.0, 0.68), (0.0, 0.0)], [(0.0, 0.48)] + _arc(0.24, 0.48, 0.24, 0.20, 180, 0, 10) + [(0.48, 0.0)]]),
    'o': (0.66, [_arc(0.26, 0.34, 0.26, 0.34, 0, 360, 16)]),
    'p': (0.66, [[(0.0, 0.68), (0.0, -0.26)], _arc(0.25, 0.34, 0.25, 0.34, 0, 360, 16)]),
    'q': (0.66, [[(0.50, 0.68), (0.50, -0.26)], _arc(0.25, 0.34, 0.25, 0.34, 0, 360, 16)]),
    'r': (0.46, [[(0.0, 0.68), (0.0, 0.0)], [(0.0, 0.48)] + _arc(0.20, 0.48, 0.20, 0.20, 180, 40, 8)]),
    's': (0.60, [_arc(0.24, 0.51, 0.22, 0.17, 20, 270, 10) + _arc(0.24, 0.17, 0.23, 0.17, 90, -160, 10)]),
    't': (0.46, [[(0.18, 0.96), (0.18, 0.14)] + _arc(0.28, 0.14, 0.10, 0.14, 180, 290, 6), [(0.02, 0.66), (0.34, 0.66)]]),
    'u': (0.64, [[(0.0, 0.68), (0.0, 0.22)] + _arc(0.24, 0.22, 0.24, 0.22, 180, 360, 10) + [(0.48, 0.68)], [(0.48, 0.68), (0.48, 0.0)]]),
    'v': (0.60, [[(0.0, 0.68), (0.24, 0.0), (0.48, 0.68)]]),
    'w': (0.82, [[(0.0, 0.68), (0.16, 0.0), (0.34, 0.50), (0.52, 0.0), (0.68, 0.68)]]),
    'x': (0.60, [[(0.0, 0.68), (0.48, 0.0)], [(0.48, 0.68), (0.0, 0.0)]]),
    'y': (0.60, [[(0.0, 0.68), (0.24, 0.0)], [(0.48, 0.68), (0.12, -0.26)]]),
    'z': (0.58, [[(0.0, 0.68), (0.46, 0.68), (0.0, 0.0), (0.46, 0.0)]]),
    '+': (0.68, [[(0.06, 0.48), (0.56, 0.48)], [(0.31, 0.22), (0.31, 0.74)]]),
    '%': (0.86, [[(0.06, 0.0), (0.70, 1.0)], _arc(0.18, 0.84, 0.13, 0.14, 0, 360, 12), _arc(0.58, 0.16, 0.13, 0.14, 0, 360, 12)]),
    ':': (0.34, [_arc(0.17, 0.62, 0.04, 0.04, 0, 360, 8), _arc(0.17, 0.12, 0.04, 0.04, 0, 360, 8)]),
    ';': (0.34, [_arc(0.17, 0.62, 0.04, 0.04, 0, 360, 8), [(0.19, 0.14), (0.12, -0.06)]]),
    '"': (0.44, [[(0.12, 1.0), (0.12, 0.74)], [(0.28, 1.0), (0.28, 0.74)]]),
    "'": (0.28, [[(0.14, 1.0), (0.14, 0.74)]]),
    '_': (0.68, [[(0.0, -0.08), (0.60, -0.08)]]),
    '&': (0.82, [[(0.66, 0.0), (0.16, 0.64)] + _arc(0.28, 0.82, 0.16, 0.18, 220, -40, 12) + [(0.08, 0.28)] + _arc(0.28, 0.24, 0.22, 0.24, 180, 360, 10) + [(0.62, 0.42)]]),
    '#': (0.76, [[(0.16, 0.0), (0.28, 1.0)], [(0.46, 0.0), (0.58, 1.0)], [(0.04, 0.66), (0.66, 0.66)], [(0.0, 0.34), (0.62, 0.34)]]),
    '*': (0.56, [[(0.28, 0.34), (0.28, 0.86)], [(0.06, 0.46), (0.50, 0.74)], [(0.06, 0.74), (0.50, 0.46)]]),
    '[': (0.42, [[(0.30, 1.0), (0.10, 1.0), (0.10, -0.10), (0.30, -0.10)]]),
    ']': (0.42, [[(0.10, 1.0), (0.30, 1.0), (0.30, -0.10), (0.10, -0.10)]]),
    '!': (0.32, [[(0.16, 1.0), (0.16, 0.28)], _arc(0.16, 0.06, 0.04, 0.04, 0, 360, 8)]),
    '?': (0.66, [_arc(0.28, 0.78, 0.24, 0.22, 175, -60, 12) + [(0.28, 0.44), (0.28, 0.26)], _arc(0.28, 0.06, 0.04, 0.04, 0, 360, 8)]),
    '°': (0.44, [_arc(0.22, 0.86, 0.13, 0.13, 0, 360, 12)]),
    '±': (0.68, [[(0.06, 0.56), (0.56, 0.56)], [(0.31, 0.30), (0.31, 0.82)], [(0.06, 0.14), (0.56, 0.14)]]),
    'Ø': (0.80, [_arc(0.34, 0.50, 0.30, 0.42, 0, 360, 18), [(0.08, 0.0), (0.60, 1.0)]]),
    '–': (0.66, [[(0.06, 0.46), (0.56, 0.46)]]),
    '—': (0.76, [[(0.04, 0.46), (0.66, 0.46)]]),
}


def find_shx(dxf_path: Path, explicit: Path | None = None) -> Path:
    if explicit and explicit.exists():
        return explicit
    beside = dxf_path.parent / "thai_uni.shx"
    if beside.exists():
        return beside
    for cand in DEFAULT_SHX_CANDIDATES:
        if cand.exists():
            return cand
    raise FileNotFoundError("thai_uni.shx not found beside DXF or in default toolkit assets/fonts/ path.")


def decode_dxf_text(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)
    return (
        s.replace("%%d", "°").replace("%%D", "°")
        .replace("%%p", "±").replace("%%P", "±")
        .replace("%%c", "Ø").replace("%%C", "Ø")
        .replace("%%u", "").replace("%%U", "")
    )


def clean_mtext(raw: str) -> list[str]:
    if not raw:
        return []
    s = raw.replace("\\P", "\n").replace("\\p", "\n")
    s = re.sub(r"\\[fFHWCQATp][^;]*;", "", s)
    s = re.sub(r"\\[LlOoKk~]", " ", s).replace("{", "").replace("}", "")
    return [line.strip() for line in decode_dxf_text(s).split("\n")]


class CrispPlotter:
    def __init__(self, shx_path: Path, dpi: int = 300):
        self.sf = shapefile.readfile(str(shx_path))
        self.above = float(getattr(self.sf, "above", 0) or 40.0)
        self.dpi = dpi
        self.out_w = int(round(420.0 / 25.4 * dpi))
        self.out_h = int(round(297.0 / 25.4 * dpi))
        self.ss = 2
        self.w = self.out_w * self.ss
        self.h = self.out_h * self.ss
        self.margin = int(round(self.out_w * 0.012)) * self.ss
        self._cache: dict[int, tuple[list[list[tuple[float, float]]], float]] = {}

    def glyph(self, ch: str) -> tuple[list[list[tuple[float, float]]], float]:
        if ch == " ":
            return [], 0.42
        code = ord(ch)
        if code in self.sf.shapes and code not in (10, 32):
            if code not in self._cache:
                p = self.sf.render_shape(code, stacked=False)
                sc = 1.0 / self.above
                polys = [[(v.x * sc, v.y * sc) for v in sp.flattening(0.25)] for sp in p.sub_paths()]
                polys = [pl for pl in polys if len(pl) >= 2]
                self._cache[code] = (polys, max(0.0, p.end.x * sc))
            return self._cache[code]
        if ch in SIMPLEX:
            adv, polys = SIMPLEX[ch]
            return polys, adv
        return [], 0.35

    def measure_px(self, text: str, h_px: float, wf: float = 1.0) -> float:
        return sum(self.glyph(ch)[1] * h_px * wf for ch in text)

    def draw_text(self, draw: ImageDraw.ImageDraw, text: str, px: float, py: float, h_px: float,
                  rot_deg: float = 0.0, halign: int = 0, valign: int = 0, wf: float = 1.0) -> None:
        if not text or h_px < 1.5:
            return
        tw = self.measure_px(text, h_px, wf)
        ox = -tw / 2.0 if halign in (1, 4) else (-tw if halign == 2 else 0.0)
        oy = -h_px * 0.45 if valign == 2 else (-h_px * 0.95 if valign == 3 else 0.0)
        rad = math.radians(rot_deg)
        cr, sr = math.cos(rad), math.sin(rad)
        sw = max(2, int(round(h_px * 0.078)))
        cx = ox
        for ch in text:
            polys, adv = self.glyph(ch)
            for poly in polys:
                pts = [(px + ((cx + vx * h_px * wf) * cr - (oy + vy * h_px) * sr),
                        py - ((cx + vx * h_px * wf) * sr + (oy + vy * h_px) * cr)) for vx, vy in poly]
                if len(pts) >= 2:
                    draw.line(pts, fill=(0, 0, 0), width=sw, joint="curve")
            cx += adv * h_px * wf

    @staticmethod
    def _dashed(draw: ImageDraw.ImageDraw, pts: list[tuple[float, float]], dash: float, gap: float, lw: int) -> None:
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            dist = math.hypot(x2 - x1, y2 - y1)
            if dist < 0.5:
                continue
            ux, uy = (x2 - x1) / dist, (y2 - y1) / dist
            pos = 0.0
            while pos < dist:
                e = min(dist, pos + dash)
                draw.line([(x1 + ux * pos, y1 + uy * pos), (x1 + ux * e, y1 + uy * e)], fill=(0, 0, 0), width=lw)
                pos += dash + gap

    @staticmethod
    def _iter_ents(entities: Any, depth: int = 0):
        if depth > 6:
            return
        for e in entities:
            if e.dxftype() in ("INSERT", "DIMENSION"):
                try:
                    yield from CrispPlotter._iter_ents(e.virtual_entities(), depth + 1)
                except Exception:
                    pass
            else:
                yield e

    def render_window(self, doc: Any, bbox: tuple[float, float, float, float], out_png: Path) -> Path:
        x1, y1, x2, y2 = bbox
        bw, bh = max(x2 - x1, 1e-6), max(y2 - y1, 1e-6)
        sc = min((self.w - 2 * self.margin) / bw, (self.h - 2 * self.margin) / bh)
        ox = (self.w - bw * sc) / 2.0 - x1 * sc
        oy = (self.h + bh * sc) / 2.0 + y1 * sc
        to_px = lambda x, y: (x * sc + ox, oy - y * sc)

        img = Image.new("RGB", (self.w, self.h), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        layer_lt = {l.dxf.name: getattr(l.dxf, "linetype", "CONTINUOUS").upper() for l in doc.layers}
        pad = max(bw, bh) * 0.05
        cx1, cy1, cx2, cy2 = x1 - pad, y1 - pad, x2 + pad, y2 + pad
        in_box = lambda x, y: cx1 <= x <= cx2 and cy1 <= y <= cy2

        base_lw = max(2, int(round(1.05 * self.ss * (self.dpi / 300.0))))
        thin_lw = max(1, int(round(0.70 * self.ss * (self.dpi / 300.0))))
        bold_lw = max(3, int(round(1.75 * self.ss * (self.dpi / 300.0))))
        dash_px = 12 * self.ss * (self.dpi / 300.0)
        gap_px = 7 * self.ss * (self.dpi / 300.0)

        texts, shields = [], []
        for e in self._iter_ents(doc.modelspace()):
            et = e.dxftype()
            if et in ("TEXT", "MTEXT"):
                texts.append(e)
                continue
            lay = getattr(e.dxf, "layer", "0")
            if et == "HATCH" and lay.upper() == "SHIELD_BG":
                shields.append(e)
                continue
            lt = getattr(e.dxf, "linetype", "BYLAYER").upper()
            if lt == "BYLAYER":
                lt = layer_lt.get(lay, "CONTINUOUS")
            dashed = any(k in lt for k in ("DASH", "HIDDEN", "DOT", "CENTER", "PHANTOM"))
            lw = bold_lw if lay.upper() in ("BORDER", "BARRIER") else (
                thin_lw if lay.upper() in ("DIM", "GROUND", "ROAD_EXIST", "CENTERLINE", "RW_LINE") else base_lw
            )
            try:
                if et == "LINE":
                    s, en = e.dxf.start, e.dxf.end
                    if max(s.x, en.x) < cx1 or min(s.x, en.x) > cx2 or max(s.y, en.y) < cy1 or min(s.y, en.y) > cy2:
                        continue
                    pts = [to_px(s.x, s.y), to_px(en.x, en.y)]
                    self._dashed(draw, pts, dash_px, gap_px, lw) if dashed else draw.line(pts, fill=(0, 0, 0), width=lw)
                elif et in ("LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE"):
                    p = make_path(e)
                    for sp in p.sub_paths():
                        vpts = list(sp.flattening(max(bw, bh) / 3500.0))
                        if len(vpts) < 2:
                            continue
                        xs, ys = [v.x for v in vpts], [v.y for v in vpts]
                        if max(xs) < cx1 or min(xs) > cx2 or max(ys) < cy1 or min(ys) > cy2:
                            continue
                        px_pts = [to_px(v.x, v.y) for v in vpts]
                        self._dashed(draw, px_pts, dash_px, gap_px, lw) if dashed else draw.line(px_pts, fill=(0, 0, 0), width=lw, joint="curve")
                elif et in ("SOLID", "3DFACE"):
                    vtx = [e.dxf.vtx0, e.dxf.vtx1, e.dxf.vtx2, getattr(e.dxf, "vtx3", e.dxf.vtx2)]
                    poly = [vtx[0], vtx[1], vtx[3], vtx[2]]
                    if max(v.x for v in poly) < cx1 or min(v.x for v in poly) > cx2 or max(v.y for v in poly) < cy1 or min(v.y for v in poly) > cy2:
                        continue
                    draw.polygon([to_px(v.x, v.y) for v in poly], fill=(0, 0, 0))
                elif et == "HATCH":
                    p = make_path(e)
                    for sp in p.sub_paths():
                        vpts = list(sp.flattening(max(bw, bh) / 2500.0))
                        if len(vpts) < 3:
                            continue
                        if max(v.x for v in vpts) < cx1 or min(v.x for v in vpts) > cx2 or max(v.y for v in vpts) < cy1 or min(v.y for v in vpts) > cy2:
                            continue
                        px_pts = [to_px(v.x, v.y) for v in vpts]
                        if e.dxf.solid_fill:
                            ld = decode_dxf_text(lay).lower()
                            col = (0, 0, 0) if ld in ("parea", "0", "สถิติ 1", "pave_solid") else (210, 210, 210)
                            draw.polygon(px_pts, fill=col, outline=(0, 0, 0))
                        else:
                            draw.line(px_pts, fill=(0, 0, 0), width=thin_lw)
            except Exception:
                pass

        for e in shields:
            try:
                for sp in make_path(e).sub_paths():
                    vpts = list(sp.flattening(max(bw, bh) / 3000.0))
                    if len(vpts) >= 3 and not (max(v.x for v in vpts) < cx1 or min(v.x for v in vpts) > cx2):
                        px_pts = [to_px(v.x, v.y) for v in vpts]
                        draw.polygon(px_pts, fill=(255, 255, 255), outline=(0, 0, 0))
                        draw.line(px_pts + [px_pts[0]], fill=(0, 0, 0), width=base_lw, joint="curve")
            except Exception:
                pass

        for e in texts:
            try:
                if e.dxftype() == "TEXT":
                    ha, va = getattr(e.dxf, "halign", 0), getattr(e.dxf, "valign", 0)
                    pos = e.dxf.align_point if ((ha or va) and e.dxf.hasattr("align_point")) else e.dxf.insert
                    if not in_box(pos.x, pos.y):
                        continue
                    self.draw_text(
                        draw, decode_dxf_text(e.dxf.text), *to_px(pos.x, pos.y),
                        e.dxf.height * sc, rot_deg=getattr(e.dxf, "rotation", 0.0),
                        halign=ha, valign=va, wf=(getattr(e.dxf, "width", 1.0) or 1.0),
                    )
                elif e.dxftype() == "MTEXT":
                    pos = e.dxf.insert
                    if not in_box(pos.x, pos.y):
                        continue
                    lines = clean_mtext(e.text)
                    h_px = e.dxf.char_height * sc
                    ap = getattr(e.dxf, "attachment_point", 1)
                    ha = {1: 0, 4: 0, 7: 0, 2: 1, 5: 1, 8: 1, 3: 2, 6: 2, 9: 2}.get(ap, 0)
                    lsp = h_px * 1.45
                    px0, py0 = to_px(pos.x, pos.y)
                    y0 = h_px * 0.95 if ap in (1, 2, 3) else (-((len(lines) - 1) * lsp) / 2.0 + h_px * 0.45 if ap in (4, 5, 6) else -((len(lines) - 1) * lsp))
                    for i, ln in enumerate(lines):
                        self.draw_text(draw, ln, px0, py0 + y0 + i * lsp, h_px, rot_deg=getattr(e.dxf, "rotation", 0.0), halign=ha)
            except Exception:
                pass

        out_png.parent.mkdir(parents=True, exist_ok=True)
        img.resize((self.out_w, self.out_h), Image.Resampling.LANCZOS).save(str(out_png), dpi=(self.dpi, self.dpi))
        return out_png


def detect_populated_a3_slots(doc: Any) -> list[tuple[str, tuple[float, float, float, float]]]:
    pts = []
    for e in doc.modelspace().query("TEXT"):
        ha = getattr(e.dxf, "halign", 0)
        p = e.dxf.align_point if (ha and e.dxf.hasattr("align_point")) else e.dxf.insert
        pts.append((float(p.x), float(p.y)))
    out = []
    for name, (x1, y1, x2, y2) in STANDARD_A3_SLOTS:
        cnt = sum(1 for x, y in pts if x1 <= x <= x2 and y1 <= y <= y2)
        if cnt >= 5:
            out.append((name, (x1, y1, x2, y2)))
    return out


def run_offline_test() -> int:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        dxf = d / "sample.dxf"
        doc = ezdxf.new("R2000")
        doc.styles.add("THAI_UNI", font="thai_uni.shx")
        msp = doc.modelspace()
        msp.add_lwpolyline([(10, 10), (410, 10), (410, 287), (10, 287)], close=True, dxfattribs={"layer": "BORDER"})
        for i in range(6):
            msp.add_text(f"ทดสอบ {i+1} AC 5 CM.", dxfattribs={"insert": (50, 250 - i * 15), "height": 4.0, "style": "THAI_UNI"})
        doc.saveas(str(dxf))
        shx = find_shx(dxf)
        pl = CrispPlotter(shx, dpi=150)
        slots = detect_populated_a3_slots(doc)
        assert len(slots) == 1 and slots[0][0] == "plot_01_แผนที่สังเขป.png", slots
        out_png = pl.render_window(doc, slots[0][1], d / "out.png")
        sz = out_png.stat().st_size
        assert out_png.exists() and sz > 1000
    print(f"OFFLINE TEST OK: CrispPlotter rendered vector Thai+Simplex PNG ({sz} bytes)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dxf", nargs="?", type=Path)
    ap.add_argument("--out-dir", type=Path, help="Output folder for auto-detected A3 sheet PNGs")
    ap.add_argument("--out", type=Path, help="Output PNG path when using --window")
    ap.add_argument("--window", help="Explicit plot window x1,y1,x2,y2")
    ap.add_argument("--dpi", type=int, default=300, choices=(150, 300, 450))
    ap.add_argument("--shx", type=Path, help="Path to thai_uni.shx")
    ap.add_argument("--offline-test", action="store_true")
    args = ap.parse_args()

    if args.offline_test:
        return run_offline_test()
    if not args.dxf or not args.dxf.exists():
        ap.error("Provide an existing DXF file (or --offline-test).")

    shx = find_shx(args.dxf, args.shx)
    doc = ezdxf.readfile(str(args.dxf))
    pl = CrispPlotter(shx, dpi=args.dpi)

    if args.window:
        coords = tuple(float(x) for x in args.window.split(","))
        if len(coords) != 4:
            ap.error("--window must be x1,y1,x2,y2")
        out_png = args.out or (args.dxf.parent / f"{args.dxf.stem}_plot.png")
        pl.render_window(doc, coords, out_png)
        print(f"Plotted ({args.dpi} DPI): {out_png}")
        return 0

    slots = detect_populated_a3_slots(doc)
    if not slots:
        raise SystemExit("No standard A3 sheets detected; supply --window x1,y1,x2,y2.")
    out_dir = args.out_dir or args.dxf.parent
    for fname, bbox in slots:
        p = pl.render_window(doc, bbox, out_dir / fname)
        print(f"Plotted ({args.dpi} DPI): {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
