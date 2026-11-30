"""Vector lockup (symbol + exact brand name) and one-colour symbol variants.

The brand name is never `<text>`: each character is looked up in the font's
cmap and its glyph outline is drawn to `<path>` data with fontTools, so the
spelling is exactly the string we were given and the SVG renders the same
everywhere. The heading font comes from backend/assets/fonts/ via
image_postprocess.resolve_font_file; a character the heading font lacks is
taken from Inter (bundled), and a character neither font has raises
LockupError rather than silently dropping it. Variable fonts are drawn at
weight 700 when they have a wght axis. Kerning is not applied (plain
advance widths); at logo sizes this is barely visible.

symbol_variants and recolor are adapted from logo-design-skill's
scripts/export_variants.py (MIT, Copyright (c) 2026 kaankiziltug; see
LICENSE-logo-design-skill).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

from app.ai import image_postprocess
from app.ai.logo_svg import svglib
from app.ai.logo_svg.render import render_png
from app.ai.logo_svg.sanitize import CANVAS, SVG_NS, parse_clean, sanitize_svg

FALLBACK_FAMILY = "Inter"
THEMES = ("light", "dark")
INK = {"light": "#111111", "dark": "#ffffff"}
FONT_SIZE = round(CANVAS * 0.42)  # name size in the 256-high lockup
GAP = round(CANVAS * 0.2)
PAD = round(CANVAS * 0.08)
BOLD_WEIGHT = 700
_PAINT_ATTR = re.compile(r'\b(fill|stroke|stop-color)="([^"]*)"')
_ROOT_SKIP = ("xmlns", "viewBox", "width", "height")


class LockupError(ValueError):
    """The lockup can't be built (no font, empty name, missing glyphs)."""

    def __init__(self, message: str, missing: list[str] | None = None):
        super().__init__(message)
        self.missing = missing or []


@dataclass
class _Font:
    glyph_set: object
    cmap: dict[int, str]
    upm: int
    cap_height: int


@lru_cache(maxsize=16)
def _load_font(path: str) -> _Font:
    font = TTFont(path)
    location = None
    if "fvar" in font:
        for axis in font["fvar"].axes:
            if axis.axisTag == "wght":
                location = {"wght": max(axis.minValue, min(axis.maxValue, BOLD_WEIGHT))}
    glyph_set = font.getGlyphSet(location=location) if location else font.getGlyphSet()
    upm = font["head"].unitsPerEm
    cap = getattr(font["OS/2"], "sCapHeight", 0) or round(upm * 0.7)
    return _Font(glyph_set, font.getBestCmap() or {}, upm, cap)


def _fmt(n: float) -> str:
    return f"{round(n, 2):g}"


@dataclass
class NamePaths:
    paths: list[str] = field(default_factory=list)  # one path data string per inked glyph
    width: float = 0.0
    missing: list[str] = field(default_factory=list)


def name_to_paths(name: str, font_family: str | None, *, x: float = 0.0, font_size: float = FONT_SIZE,
                  fonts_dir: Path | None = None) -> NamePaths:
    """Glyph outlines of `name`, baseline-centred for a CANVAS-high lockup,
    starting at x. Characters neither font has are listed in .missing."""
    primary_path = image_postprocess.resolve_font_file(font_family, fonts_dir)
    fallback_path = image_postprocess.resolve_font_file(FALLBACK_FAMILY, fonts_dir)
    fonts = [_load_font(str(p)) for p in (primary_path, fallback_path) if p is not None]
    if not fonts:
        raise LockupError("No font file is available for the lockup.")
    main = fonts[0]
    baseline = (CANVAS + main.cap_height * font_size / main.upm) / 2
    out = NamePaths()
    cursor = x
    for ch in name:
        font = next((f for f in fonts if ord(ch) in f.cmap), None)
        if font is None:
            if ch not in out.missing:
                out.missing.append(ch)
            continue
        glyph = font.glyph_set[font.cmap[ord(ch)]]
        s = font_size / font.upm
        pen = SVGPathPen(font.glyph_set, ntos=_fmt)
        glyph.draw(TransformPen(pen, (s, 0, 0, -s, cursor, baseline)))
        d = pen.getCommands()
        if d:
            out.paths.append(d)
        cursor += glyph.width * s
    out.width = cursor - x
    return out


def symbol_parts(symbol_svg: str) -> tuple[str, str]:
    """(root presentation attributes, inner markup without <title>) of a
    sanitised 256x256 symbol."""
    clean = sanitize_svg(symbol_svg)
    root = parse_clean(clean)
    attrs = "".join(f' {k}="{html.escape(v)}"' for k, v in root.attrib.items() if k not in _ROOT_SKIP)
    m = re.search(r"<svg\b[^>]*>(.*)</svg>", clean, re.S)
    inner = re.sub(r"<title>.*?</title>", "", m.group(1) if m else "", flags=re.S)
    return attrs, inner


def recolor(raw: str, color: str) -> str:
    """Every solid fill/stroke/stop colour -> color (gradients flatten
    because their stops change); unpainted shapes follow via a root fill."""
    def swap(m: re.Match) -> str:
        value = m.group(2).strip().lower()
        if value in ("none", "transparent") or value.startswith("url("):
            return m.group(0)
        return f'{m.group(1)}="{color}"'

    raw = _PAINT_ATTR.sub(swap, raw)
    return re.sub(r"<svg\b(?![^>]*\bfill=)", f'<svg fill="{color}"', raw, count=1)


def build_lockup(symbol_svg: str, brand_name: str, font_family: str | None, *, theme: str = "light",
                 png_height: int = 256, fonts_dir: Path | None = None) -> tuple[str, bytes]:
    """Horizontal lockup: symbol left, exact brand name right, transparent
    background. light = dark ink, dark = white ink (a symbol whose colours
    are all dark turns white too). Returns (svg_text, png_bytes)."""
    if theme not in THEMES:
        raise ValueError(f"Unknown theme {theme!r}")
    name = image_postprocess._clean_site_name(brand_name)
    if not name:
        raise LockupError("The brand name is empty.")
    symbol = sanitize_svg(symbol_svg)
    if theme == "dark":
        colors = svglib.collect_colors(parse_clean(symbol))
        # Near-black only (the skill's "black" family: HLS lightness < 0.2).
        if colors and all(svglib.lightness(c) < 0.2 for c in colors):
            symbol = recolor(symbol, "#ffffff")
    attrs, inner = symbol_parts(symbol)
    text = name_to_paths(name, font_family, x=CANVAS + GAP, fonts_dir=fonts_dir)
    if text.missing:
        raise LockupError("The font has no glyph for: " + "".join(text.missing), text.missing)
    width = round(CANVAS + GAP + text.width + PAD)
    paths = "".join(f'<path d="{d}"/>' for d in text.paths)
    svg = (f'<svg xmlns="{SVG_NS}" viewBox="0 0 {width} {CANVAS}" width="{width}" height="{CANVAS}">'
           f"<title>{html.escape(name)}</title><g{attrs}>{inner}</g>"
           f'<g fill="{INK[theme]}">{paths}</g></svg>')
    svg = sanitize_svg(svg, normalize=False)
    png = render_png(svg, max(16, round(width * png_height / CANVAS)), height=png_height)
    return svg, png


def symbol_variants(symbol_svg: str, mono_colors: list[str] | tuple[str, ...] = ()) -> dict[str, str]:
    """{"black": svg, "white": svg, "mono-<hex>": svg, ...} one-colour
    versions of a symbol (invalid mono colours are skipped)."""
    symbol = sanitize_svg(symbol_svg)
    out = {"black": recolor(symbol, "#000000"), "white": recolor(symbol, "#ffffff")}
    for color in mono_colors:
        hx = svglib.normalize_color(color)
        if hx:
            out[f"mono-{hx[1:]}"] = recolor(symbol, hx)
    return {k: sanitize_svg(v) for k, v in out.items()}
