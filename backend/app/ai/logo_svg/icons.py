"""Web/PWA icon set from a sanitised symbol, adapted from logo-design-skill's
scripts/export_variants.py `--web-icons` and `square_wrap` (MIT, Copyright
(c) 2026 kaankiziltug; see LICENSE-logo-design-skill).

Output (file name -> bytes): favicon.ico (16/32/48), apple-touch-icon.png
(180, solid tile: iOS ignores alpha), icon-192.png, icon-512.png,
maskable-512.png, site.webmanifest and head-snippet.html. The favicon is
the mark alone, tightly padded on a transparent canvas. The tiles put the
mark at 66% of the side; the maskable icon uses 56% so that even a square
mark's corners stay inside the 80% safe circle that launchers crop to.
"""

from __future__ import annotations

import json
from io import BytesIO

from app.ai import image_postprocess
from app.ai.logo_svg import svglib
from app.ai.logo_svg.lockup import recolor, symbol_parts
from app.ai.logo_svg.render import render_png
from app.ai.logo_svg.sanitize import CANVAS, SVG_NS, parse_clean, sanitize_svg

TILE_SCALE = 0.66
MASKABLE_SCALE = 0.56
FAVICON_PADDING = 0.02
ICO_SIZES = (16, 32, 48)
HEAD_SNIPPET = (
    '<link rel="icon" href="/favicon.ico" sizes="16x16 32x32 48x48">\n'
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png">\n'
    '<link rel="manifest" href="/site.webmanifest">\n'
    '<meta name="theme-color" content="{theme}">\n'
)


def square_wrap(symbol_svg: str, *, scale: float, background: str | None = None,
                foreground: str | None = None) -> str:
    """The symbol's real bounding box centred on a 256x256 canvas at
    `scale` of the side, optionally recoloured and on a square tile."""
    symbol = sanitize_svg(symbol_svg)
    if foreground:
        symbol = recolor(symbol, foreground)
    bb = svglib.document_geometry(parse_clean(symbol)).bbox or (0, 0, CANVAS, CANVAS)
    w, h = max(bb[2] - bb[0], 1e-6), max(bb[3] - bb[1], 1e-6)
    s = CANVAS * scale / max(w, h)
    tx = (CANVAS - w * s) / 2 - bb[0] * s
    ty = (CANVAS - h * s) / 2 - bb[1] * s
    attrs, inner = symbol_parts(symbol)
    tile = f'<rect width="{CANVAS}" height="{CANVAS}" fill="{background}"/>' if background else ""
    return sanitize_svg(
        f'<svg xmlns="{SVG_NS}" viewBox="0 0 {CANVAS} {CANVAS}">{tile}'
        f'<g transform="translate({tx:.3f} {ty:.3f}) scale({s:.4f})"{attrs}>{inner}</g></svg>'
    )


def _ico(png_256: bytes) -> bytes:
    img = image_postprocess.load_image(png_256)
    buf = BytesIO()
    img.save(buf, "ICO", sizes=[(s, s) for s in ICO_SIZES])
    return buf.getvalue()


def web_icon_set(symbol_svg: str, *, name: str, background: str = "#ffffff",
                 foreground: str | None = None) -> dict[str, bytes]:
    """background: tile colour (apple-touch, PWA icons, theme colour);
    foreground: recolour the mark on tiles (None keeps its colours)."""
    bg = svglib.normalize_color(background) or "#ffffff"
    fg = svglib.normalize_color(foreground) if foreground else None
    favicon = square_wrap(symbol_svg, scale=1 - 2 * FAVICON_PADDING)
    tile = square_wrap(symbol_svg, scale=TILE_SCALE, background=bg, foreground=fg)
    maskable = square_wrap(symbol_svg, scale=MASKABLE_SCALE, background=bg, foreground=fg)
    manifest = {
        "name": image_postprocess._clean_site_name(name) or "Website",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "theme_color": bg,
        "background_color": bg,
        "display": "standalone",
    }
    return {
        "favicon.ico": _ico(render_png(favicon, 256)),
        "apple-touch-icon.png": render_png(tile, 180),
        "icon-192.png": render_png(tile, 192),
        "icon-512.png": render_png(tile, 512),
        "maskable-512.png": render_png(maskable, 512),
        "site.webmanifest": json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
        "head-snippet.html": HEAD_SNIPPET.format(theme=bg).encode("utf-8"),
    }
