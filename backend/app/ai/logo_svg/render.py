"""SVG -> PNG with resvg-py (prebuilt wheels, no system libraries).

Every SVG is run through sanitize_svg(normalize=False) first, so even a
caller that forgets to sanitise can't make resvg load an external file
(<image>, href) or system fonts (<text>); system fonts are skipped anyway.
The PNG is then decoded and re-encoded by image_postprocess (dimension
check, metadata dropped), like every other generated image.

No timeout thread: resvg is native code that a Python thread can't stop,
so the cost is bounded by the inputs instead (sanitize's size, node and
depth caps, plus the pixel cap here).
"""

from __future__ import annotations

import resvg_py

from app.ai import image_postprocess
from app.ai.logo_svg.sanitize import SvgRejected, parse_clean, sanitize_svg

MIN_SIDE = 16
MAX_SIDE = 2048
MAX_RENDER_PIXELS = 4096 * 1024


class SvgRenderError(ValueError):
    """The SVG could not be rendered (bad size, renderer error)."""


def _view_box_size(clean_svg: str) -> tuple[float, float]:
    parts = parse_clean(clean_svg).get("viewBox", "0 0 256 256").split()
    return float(parts[2]), float(parts[3])


def render_png(svg_text: str, size: int, *, height: int | None = None) -> bytes:
    """Transparent PNG `size` px wide; the height follows the viewBox
    aspect unless given. Raises SvgRenderError (or SvgRejected for an SVG
    the sanitiser refuses)."""
    clean = sanitize_svg(svg_text, normalize=False)
    try:
        vb_w, vb_h = _view_box_size(clean)
        width = int(size)
        out_h = int(height) if height is not None else max(1, round(width * vb_h / vb_w))
    except (ArithmeticError, ValueError, IndexError) as exc:
        raise SvgRenderError("Requested render size is out of range.") from exc
    if not (MIN_SIDE <= width <= MAX_SIDE * 4 and 1 <= out_h <= MAX_SIDE) or width * out_h > MAX_RENDER_PIXELS:
        raise SvgRenderError("Requested render size is out of range.")
    try:
        data = resvg_py.svg_to_bytes(
            svg_string=clean, width=width, height=out_h, skip_system_fonts=True,
        )
    except Exception as exc:  # the native renderer raises plain exceptions
        raise SvgRenderError("The SVG could not be rendered.") from exc
    try:
        img = image_postprocess.load_image(bytes(data))
        return image_postprocess.to_png_bytes(img)
    except image_postprocess.ImagePostprocessError as exc:
        raise SvgRenderError("The rendered image was invalid.") from exc


__all__ = ["render_png", "SvgRenderError", "SvgRejected"]
