"""Deterministic post-processing for AI-generated brand images (Phase 2, M2).

Pillow only: no network, no DB, no AI. Every function takes a PIL image and
returns a new one (inputs are never modified), so they are unit-testable with
in-memory fixtures.

Every input is treated as untrusted: dimensions are checked against
brand_assets_service.MAX_PIXELS before any pixel work, and any mode (P, LA,
L, CMYK, I, ...) is normalised to RGBA first.

What is here:
- remove_flat_background: near-white background -> transparent, with a small
  inward edge feather. A plain threshold, not rembg (the plan only adds rembg
  if the M0 trial shows the threshold fails). Limitation: near-white pixels
  *inside* the mark go transparent too, because the logo prompt asks for a
  flat symbol on pure white.
- trim_and_square, logo_variants, transparency_coverage, mark_bbox_ok.
- crop_to_ratio, fit_size (upscale at most once, up to 2x; else
  ImageTooSmallError).
- render_logo_full (mark left, site name right, transparent background).
- make_favicons (32/48 transparent PNGs, 180 apple-touch-icon on a solid
  background, since iOS ignores alpha and would show black).
- to_png_bytes / to_webp_bytes (metadata is never carried over).
"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path

from PIL import (
    Image,
    ImageChops,
    ImageColor,
    ImageDraw,
    ImageFilter,
    ImageFont,
    ImageStat,
    UnidentifiedImageError,
)

from app.services.brand_assets_service import MAX_PIXELS

# Alpha at or below this counts as "transparent" for coverage/bbox checks.
_TRANSPARENT_ALPHA = 16
# Max upscale fit_size allows ("slightly small" images only).
MAX_UPSCALE = 2.0
_MAX_SITE_NAME_CHARS = 60


class ImagePostprocessError(ValueError):
    """The image can't be processed (too large, unreadable, bad argument)."""


class ImageTooSmallError(ImagePostprocessError):
    """The image is below the minimum size for its slot, even after the one
    allowed upscale."""


# --- input handling -------------------------------------------------------


def _check_dimensions(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise ImagePostprocessError("Image has no pixels.")
    if width * height > MAX_PIXELS:
        raise ImagePostprocessError("Image dimensions are too large.")


def load_image(data: bytes) -> Image.Image:
    """Decodes untrusted bytes into an RGBA image, checking the dimensions
    before the pixel data is decoded."""
    try:
        with Image.open(BytesIO(data)) as source:
            _check_dimensions(*source.size)
            source.load()
            return _as_rgba(source)
    except ImagePostprocessError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
        raise ImagePostprocessError("Image could not be decoded.") from exc


def _as_rgba(img: Image.Image) -> Image.Image:
    _check_dimensions(*img.size)
    if img.mode == "RGBA":
        return img.copy()
    if img.mode == "P":
        # Palette images may carry transparency; RGBA keeps it.
        return img.convert("RGBA")
    if img.mode in ("I", "I;16", "I;16B", "I;16L", "F"):
        # High bit-depth greyscale: scale to 8 bit before converting.
        return img.point(lambda v: v / 256).convert("L").convert("RGBA")
    return img.convert("RGBA")


def _alpha_bbox(img_rgba: Image.Image) -> tuple[int, int, int, int] | None:
    alpha = img_rgba.getchannel("A").point(lambda a: 255 if a > _TRANSPARENT_ALPHA else 0)
    return alpha.getbbox()


def _parse_color(value: str | None) -> tuple[int, int, int] | None:
    if not value:
        return None
    try:
        rgb = ImageColor.getrgb(value.strip())
    except (ValueError, AttributeError):
        return None
    return rgb[:3]


def _luminance(rgb: tuple[int, int, int]) -> float:
    r, g, b = rgb
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255


# --- logo mark ------------------------------------------------------------


def remove_flat_background(img: Image.Image, *, threshold: int = 240, feather_px: int = 1) -> Image.Image:
    """Makes near-white pixels (every channel >= threshold) transparent.
    The feather only softens the mark's own edge pixels (inward), so no
    white halo is left around the mark. Existing transparency is kept."""
    rgba = _as_rgba(img)
    r, g, b, a = rgba.split()
    min_channel = ImageChops.darker(ImageChops.darker(r, g), b)
    mark_mask = min_channel.point(lambda v: 0 if v >= threshold else 255)
    if feather_px > 0:
        blurred = mark_mask.filter(ImageFilter.BoxBlur(feather_px))
        mark_mask = ImageChops.darker(mark_mask, blurred)
    rgba.putalpha(ImageChops.darker(a, mark_mask))
    return rgba


def trim_and_square(img: Image.Image, size: int = 1024, margin_ratio: float = 0.08) -> Image.Image:
    """Crops to the visible mark and centres it on a transparent size x size
    canvas, keeping its aspect ratio, with margin_ratio padding on each side.
    A fully transparent input gives an empty canvas."""
    if size <= 0 or not 0 <= margin_ratio < 0.5:
        raise ImagePostprocessError("Invalid size or margin.")
    rgba = _as_rgba(img)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bbox = _alpha_bbox(rgba)
    if bbox is None:
        return canvas
    mark = rgba.crop(bbox)
    inner = max(1, round(size * (1 - 2 * margin_ratio)))
    scale = inner / max(mark.size)
    new_size = (max(1, round(mark.width * scale)), max(1, round(mark.height * scale)))
    mark = mark.resize(new_size, Image.LANCZOS)
    canvas.alpha_composite(mark, ((size - mark.width) // 2, (size - mark.height) // 2))
    return canvas


def _recolor(img_rgba: Image.Image, rgb: tuple[int, int, int]) -> Image.Image:
    solid = Image.new("RGBA", img_rgba.size, (*rgb, 255))
    solid.putalpha(img_rgba.getchannel("A"))
    return solid


def _mean_opaque_luminance(img_rgba: Image.Image) -> float | None:
    mask = img_rgba.getchannel("A").point(lambda a: 255 if a > 127 else 0)
    if mask.getbbox() is None:
        return None
    mean = ImageStat.Stat(img_rgba.convert("RGB"), mask=mask).mean
    return _luminance((round(mean[0]), round(mean[1]), round(mean[2])))


def logo_variants(img_rgba: Image.Image, palette: list[str] | None = None) -> tuple[Image.Image, Image.Image]:
    """(light, dark): light is for light headers, dark for dark headers.

    light is the mark as generated, except when the mark itself is so light
    it would vanish on a light header (mean luminance > 0.85): then it is
    recoloured to the darkest palette colour (or near-black).
    dark is the mark recoloured white, keeping its alpha."""
    rgba = _as_rgba(img_rgba)
    light = rgba.copy()
    lum = _mean_opaque_luminance(rgba)
    if lum is not None and lum > 0.85:
        colors = [c for c in (_parse_color(p) for p in (palette or [])) if c is not None]
        darkest = min(colors, key=_luminance) if colors else None
        if darkest is None or _luminance(darkest) > 0.5:
            darkest = (17, 17, 17)
        light = _recolor(rgba, darkest)
    dark = _recolor(rgba, (255, 255, 255))
    return light, dark


def transparency_coverage(img: Image.Image) -> float:
    """Share (0..1) of pixels that are fully or mostly transparent."""
    rgba = _as_rgba(img)
    hist = rgba.getchannel("A").histogram()
    total = rgba.width * rgba.height
    return sum(hist[: _TRANSPARENT_ALPHA + 1]) / total


def mark_bbox_ok(img: Image.Image, *, min_share: float = 0.15, max_center_offset: float = 0.15) -> bool:
    """True when the visible mark isn't tiny (its longer side is at least
    min_share of the image's matching side) and its centre is within
    max_center_offset (as a share of width/height) of the image centre."""
    rgba = _as_rgba(img)
    bbox = _alpha_bbox(rgba)
    if bbox is None:
        return False
    left, top, right, bottom = bbox
    width, height = rgba.size
    share = max((right - left) / width, (bottom - top) / height)
    if share < min_share:
        return False
    dx = abs((left + right) / 2 - width / 2) / width
    dy = abs((top + bottom) / 2 - height / 2) / height
    return dx <= max_center_offset and dy <= max_center_offset


# --- photos (hero / section) ----------------------------------------------


def _parse_ratio(ratio: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d{1,4})\s*:\s*(\d{1,4})\s*", ratio or "")
    if not match:
        raise ImagePostprocessError(f"Invalid ratio {ratio!r}.")
    rw, rh = int(match.group(1)), int(match.group(2))
    if rw == 0 or rh == 0:
        raise ImagePostprocessError(f"Invalid ratio {ratio!r}.")
    return rw, rh


def _crop_to(img: Image.Image, rw: int, rh: int) -> Image.Image:
    width, height = img.size
    if width * rh > height * rw:  # too wide
        new_w, new_h = height * rw // rh, height
    else:  # too tall (or exact)
        new_w, new_h = width, width * rh // rw
    new_w, new_h = max(1, new_w), max(1, new_h)
    left = (width - new_w) // 2
    top = (height - new_h) // 2
    return img.crop((left, top, left + new_w, top + new_h))


def crop_to_ratio(img: Image.Image, ratio: str) -> Image.Image:
    """Centre-crops to the given "W:H" ratio (e.g. "16:9")."""
    _check_dimensions(*img.size)
    rw, rh = _parse_ratio(ratio)
    return _crop_to(img.copy(), rw, rh)


def fit_size(img: Image.Image, target: tuple[int, int], min_side: int) -> Image.Image:
    """Centre-crops to target's ratio, then resizes to exactly target.

    Downscaling is always fine. Upscaling happens at most once and only by
    up to MAX_UPSCALE (2x). Raises ImageTooSmallError when the image's
    shorter side is below min_side, or when reaching target would need more
    than a 2x upscale."""
    _check_dimensions(*img.size)
    tw, th = target
    if tw <= 0 or th <= 0:
        raise ImagePostprocessError("Invalid target size.")
    if min(img.size) < min_side:
        raise ImageTooSmallError(f"Image is {img.width}x{img.height}; the minimum side is {min_side}px.")
    cropped = _crop_to(img.copy(), tw, th)
    scale = tw / cropped.width
    if scale > MAX_UPSCALE:
        raise ImageTooSmallError(f"Image is {img.width}x{img.height}; too small for {tw}x{th}.")
    if cropped.size == (tw, th):
        return cropped
    return cropped.resize((tw, th), Image.LANCZOS)


# --- full logo + favicons -------------------------------------------------


def _load_font(font_path: Path | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if font_path is not None:
        try:
            path = Path(font_path)
            if path.is_file():
                return ImageFont.truetype(str(path), size)
        except OSError:
            pass
    # Pillow >= 10.1 ships a scalable default font (needs FreeType).
    return ImageFont.load_default(size=size)


# Local font files for render_logo_full (backend/assets/fonts/, see the
# README there). Nothing is ever downloaded; with no matching file the
# lockup uses Pillow's bundled default font.
FONTS_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"
_FONT_SUFFIXES = (".ttf", ".otf")
# Preferred weights for a logo lockup, best first ("" = no weight in the name).
_FONT_WEIGHT_ORDER = ("bold", "semibold", "extrabold", "medium", "black", "", "regular")


def _font_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def resolve_font_file(family: str | None, fonts_dir: Path | None = None) -> Path | None:
    """A TTF/OTF in fonts_dir whose family matches `family` (e.g. "Inter
    Tight" -> InterTight-Bold.ttf, "Inter Tight.ttf", InterTight[wght].ttf),
    preferring bold weights. The family name is only compared, never used to
    build a path, and a match must resolve inside fonts_dir. None when
    nothing matches or the folder doesn't exist."""
    wanted = _font_key(family or "")
    base = Path(fonts_dir) if fonts_dir is not None else FONTS_DIR
    if not wanted or not base.is_dir():
        return None
    base = base.resolve()
    matches: list[tuple[int, str, Path]] = []
    for path in base.iterdir():
        if path.suffix.lower() not in _FONT_SUFFIXES:
            continue
        stem = re.sub(r"\[.*?\]", "", path.stem)
        family_part, _, weight_part = stem.partition("-")
        if _font_key(family_part) != wanted:
            continue
        resolved = path.resolve()
        if not resolved.is_relative_to(base) or not resolved.is_file():
            continue
        weight = _font_key(weight_part.replace("Italic", "").replace("italic", ""))
        if "italic" in weight_part.lower():
            rank = len(_FONT_WEIGHT_ORDER) + 1
        elif weight in _FONT_WEIGHT_ORDER:
            rank = _FONT_WEIGHT_ORDER.index(weight)
        else:
            rank = len(_FONT_WEIGHT_ORDER)
        matches.append((rank, path.name.lower(), resolved))
    return min(matches)[2] if matches else None


def _clean_site_name(site_name: str | None) -> str:
    name = re.sub(r"\s+", " ", site_name or "").strip()
    name = "".join(ch for ch in name if ch.isprintable())
    return name[:_MAX_SITE_NAME_CHARS]


def render_logo_full(
    mark_rgba: Image.Image,
    site_name: str,
    font_path: Path | None = None,
    *,
    height: int = 256,
    text_color: str = "#111111",
) -> Image.Image:
    """Horizontal lockup: the mark on the left, the site name on the right,
    on a transparent background. font_path is a font file already resolved
    by the caller; missing/unreadable falls back to Pillow's bundled font.
    An empty site name gives the trimmed mark alone."""
    if height <= 0:
        raise ImagePostprocessError("Invalid height.")
    mark = trim_and_square(mark_rgba, size=height, margin_ratio=0.04)
    name = _clean_site_name(site_name)
    if not name:
        return mark
    color = _parse_color(text_color) or (17, 17, 17)
    font = _load_font(font_path, max(8, round(height * 0.45)))
    left, top, right, bottom = font.getbbox(name)
    text_w, text_h = right - left, bottom - top
    gap = round(height * 0.2)
    pad = round(height * 0.08)
    width = height + gap + text_w + pad
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.alpha_composite(mark, (0, 0))
    draw = ImageDraw.Draw(canvas)
    x = height + gap - left
    y = (height - text_h) // 2 - top
    draw.text((x, y), name, font=font, fill=(*color, 255))
    return canvas


def make_favicons(mark_rgba: Image.Image, *, background: str = "#FFFFFF") -> dict[str, bytes]:
    """favicon-32.png / favicon-48.png (transparent) and a 180px
    apple-touch-icon.png flattened onto `background` (white by default; the
    caller may pass the light palette colour), since iOS ignores alpha."""
    out: dict[str, bytes] = {}
    for px in (32, 48):
        out[f"favicon-{px}.png"] = to_png_bytes(trim_and_square(mark_rgba, size=px, margin_ratio=0.04))
    bg = _parse_color(background) or (255, 255, 255)
    touch = Image.new("RGBA", (180, 180), (*bg, 255))
    touch.alpha_composite(trim_and_square(mark_rgba, size=180, margin_ratio=0.12))
    out["apple-touch-icon.png"] = to_png_bytes(touch.convert("RGB"))
    return out


# --- encoding -------------------------------------------------------------


def to_png_bytes(img: Image.Image) -> bytes:
    _check_dimensions(*img.size)
    image = img.copy()
    image.info = {}
    buf = BytesIO()
    image.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def to_webp_bytes(img: Image.Image, quality: int = 82) -> bytes:
    _check_dimensions(*img.size)
    image = img if img.mode in ("RGB", "RGBA") else _as_rgba(img)
    image = image.copy()
    image.info = {}
    buf = BytesIO()
    image.save(buf, "WEBP", quality=quality)
    return buf.getvalue()
