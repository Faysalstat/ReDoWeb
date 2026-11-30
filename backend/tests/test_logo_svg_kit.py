"""T10.3: resvg render, fontTools lockup, symbol variants and the web icon set."""

import json
from io import BytesIO

import pytest
from fontTools.ttLib import TTFont
from PIL import Image

from app.ai import image_postprocess
from app.ai.logo_svg import lockup as lockup_mod
from app.ai.logo_svg.icons import web_icon_set
from app.ai.logo_svg.lockup import LockupError, build_lockup, name_to_paths, symbol_variants
from app.ai.logo_svg.render import SvgRenderError, render_png
from app.ai.logo_svg.sanitize import SvgRejected

NS = 'xmlns="http://www.w3.org/2000/svg"'
SYMBOL = f'<svg {NS} viewBox="0 0 256 256"><title>Mark</title><path d="M40 216 L128 40 L216 216 Z" fill="#0f7c80"/></svg>'
DARK_SYMBOL = f'<svg {NS} viewBox="0 0 256 256"><circle cx="128" cy="128" r="90" fill="#111111"/></svg>'


def png(data: bytes) -> Image.Image:
    img = Image.open(BytesIO(data))
    img.load()
    return img


# --- render -------------------------------------------------------------------


def test_render_size_and_transparent_background():
    img = png(render_png(SYMBOL, 128))
    assert img.format == "PNG" and img.size == (128, 128) and img.mode == "RGBA"
    assert img.getpixel((0, 0))[3] == 0  # corner: transparent
    assert img.getpixel((64, 90))[3] == 255  # inside the triangle
    assert img.getpixel((64, 90))[:3] == (15, 124, 128)


def test_render_follows_the_viewbox_aspect_and_caps_sizes():
    wide = f'<svg {NS} viewBox="0 0 512 256"><rect width="512" height="256"/></svg>'
    assert png(render_png(wide, 400)).size == (400, 200)
    for size in (4, 100_000):
        with pytest.raises(SvgRenderError):
            render_png(SYMBOL, size)


@pytest.mark.parametrize("view_box", ["0 0 0.001 100000", "0 0 100000 0.001"])
def test_render_extreme_aspect_ratio_is_a_clean_error_or_a_valid_png(view_box):
    svg = f'<svg {NS} viewBox="{view_box}"><rect width="5" height="5"/></svg>'
    try:
        img = png(render_png(svg, 64))
    except SvgRenderError:
        return
    assert img.width == 64 and img.height >= 1


def test_render_tiny_viewbox_raises_a_known_error():
    with pytest.raises((SvgRejected, SvgRenderError)):
        render_png(f'<svg {NS} viewBox="0 0 0.00001 100"><rect width="5" height="5"/></svg>', 64)


def test_render_sanitises_first():
    hostile = SYMBOL.replace("</svg>", '<image href="file:///etc/passwd" width="256" height="256"/></svg>')
    assert png(render_png(hostile, 64)).size == (64, 64)
    with pytest.raises(SvgRejected):
        render_png('<!DOCTYPE x [<!ENTITY a "b">]><svg/>', 64)


# --- lockup -------------------------------------------------------------------


@pytest.mark.parametrize("family", ["Inter", "Poppins", "Playfair Display", "Montserrat", "Not A Bundled Font"])
def test_lockup_is_paths_only_and_spells_the_name(family):
    name = "Joe's Cafe 24"
    svg, data = build_lockup(SYMBOL, name, family)
    assert "<text" not in svg and "<tspan" not in svg
    # One path per inked glyph (spaces have no outline) + the symbol's path.
    inked = [ch for ch in name if not ch.isspace()]
    assert svg.count("<path") == len(inked) + 1
    assert f"<title>Joe&#x27;s Cafe 24</title>" in svg or "<title>Joe's Cafe 24</title>" in svg
    img = png(data)
    assert img.height == 256 and img.width > 256 and img.mode == "RGBA"
    assert img.getpixel((img.width - 1, 0))[3] == 0


def test_lockup_glyphs_come_from_the_fonts_cmap():
    # Every character of the name maps to a glyph in the heading font (or Inter).
    name = "Joe's Cafe 24"
    path = image_postprocess.resolve_font_file("Poppins")
    cmap = TTFont(str(path)).getBestCmap()
    assert all(ord(ch) in cmap for ch in name)
    out = name_to_paths(name, "Poppins")
    assert out.missing == [] and len(out.paths) == len([c for c in name if c != " "])


def test_lockup_width_grows_with_the_name():
    short = png(build_lockup(SYMBOL, "Ab", "Inter")[1]).width
    long = png(build_lockup(SYMBOL, "Abcdefghij Klmnop", "Inter")[1]).width
    assert long > short + 300


def test_light_and_dark_themes_differ():
    light_svg, light_png = build_lockup(DARK_SYMBOL, "Harbour", "Inter", theme="light")
    dark_svg, dark_png = build_lockup(DARK_SYMBOL, "Harbour", "Inter", theme="dark")
    assert light_svg != dark_svg and light_png != dark_png
    assert 'fill="#111111"' in light_svg and 'fill="#ffffff"' in dark_svg
    # A symbol whose colours are all dark turns white on the dark variant.
    assert png(dark_png).getpixel((128, 128))[:3] == (255, 255, 255)
    # A coloured symbol keeps its colour.
    coloured_dark, _ = build_lockup(SYMBOL, "Harbour", "Inter", theme="dark")
    assert "#0f7c80" in coloured_dark
    with pytest.raises(ValueError):
        build_lockup(SYMBOL, "Harbour", "Inter", theme="sepia")


def test_glyph_missing_from_heading_font_falls_back_to_inter():
    poppins = set(TTFont(str(image_postprocess.resolve_font_file("Poppins"))).getBestCmap())
    inter = set(TTFont(str(image_postprocess.resolve_font_file("Inter"))).getBestCmap())
    extra = next(cp for cp in sorted(inter - poppins) if chr(cp).isalpha())
    name = "Cafe" + chr(extra)
    out = name_to_paths(name, "Poppins")
    assert out.missing == [] and len(out.paths) == len(name)


def test_glyph_missing_from_every_font_is_reported():
    with pytest.raises(LockupError) as info:
        build_lockup(SYMBOL, "Cafe 漢", "Inter")
    assert info.value.missing == ["漢"]


@pytest.mark.parametrize("family", ["Inter", "Playfair Display"])
def test_max_length_name_stays_under_the_sanitiser_caps(family):
    from app.ai.logo_svg import sanitize as san

    name = ("W@&Mg%Q8" * 10)[: image_postprocess._MAX_SITE_NAME_CHARS]
    svg, data = build_lockup(SYMBOL, name, family)
    assert len(svg.encode()) < san.MAX_INPUT_BYTES
    assert svg.count("<") < san.MAX_NODES
    assert png(data).height == 256


def test_empty_name_and_missing_fonts_raise(tmp_path):
    with pytest.raises(LockupError):
        build_lockup(SYMBOL, "   ", "Inter")
    with pytest.raises(LockupError):
        build_lockup(SYMBOL, "Harbour", "Inter", fonts_dir=tmp_path)


def test_bundled_fonts_and_licences_are_present():
    for family in ("Inter", "Poppins", "Playfair Display", "Montserrat"):
        path = image_postprocess.resolve_font_file(family)
        assert path is not None, family
        stem = path.name.split("-")[0].split("[")[0]
        assert (image_postprocess.FONTS_DIR / f"{stem}-OFL.txt").is_file()
    assert image_postprocess.resolve_font_file(lockup_mod.FALLBACK_FAMILY) is not None


# --- variants -----------------------------------------------------------------


def test_symbol_variants_are_one_colour():
    gradient = (f'<svg {NS} viewBox="0 0 256 256"><defs><linearGradient id="g"><stop offset="0" stop-color="#f00"/>'
                '<stop offset="1" stop-color="#00f"/></linearGradient></defs>'
                '<rect x="40" y="40" width="176" height="176" fill="url(#g)" stroke="#0a0"/><circle cx="128" cy="128" r="30"/></svg>')
    out = symbol_variants(gradient, ["#0F7C80", "not-a-colour"])
    assert set(out) == {"black", "white", "mono-0f7c80"}
    for key, color in (("black", "#000000"), ("white", "#ffffff"), ("mono-0f7c80", "#0f7c80")):
        svg = out[key]
        for other in ("#f00", "#00f", "#0a0"):
            assert other not in svg
        assert f'<svg xmlns="http://www.w3.org/2000/svg" fill="{color}"' in svg or f'fill="{color}"' in svg
        # The unpainted circle follows the root fill.
        assert png(render_png(svg, 64)).getpixel((32, 32))[:3] == tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


# --- web icons ----------------------------------------------------------------


def test_web_icon_set_sizes_and_manifest():
    out = web_icon_set(SYMBOL, name="Joe's Cafe", background="#0f7c80", foreground="#ffffff")
    assert set(out) == {"favicon.ico", "apple-touch-icon.png", "icon-192.png", "icon-512.png",
                        "maskable-512.png", "site.webmanifest", "head-snippet.html"}
    ico = png(out["favicon.ico"])
    assert ico.format == "ICO" and set(ico.info["sizes"]) == {(16, 16), (32, 32), (48, 48)}
    for name, size in (("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512),
                       ("maskable-512.png", 512)):
        img = png(out[name])
        assert img.size == (size, size), name
        assert img.getpixel((0, 0)) == (15, 124, 128, 255), name  # solid tile, no alpha
    manifest = json.loads(out["site.webmanifest"])
    assert manifest["name"] == "Joe's Cafe" and manifest["theme_color"] == "#0f7c80"
    assert {i["src"] for i in manifest["icons"]} == {"/icon-192.png", "/icon-512.png", "/maskable-512.png"}
    snippet = out["head-snippet.html"].decode()
    assert 'href="/site.webmanifest"' in snippet and 'content="#0f7c80"' in snippet


def test_maskable_mark_stays_inside_the_safe_zone():
    out = web_icon_set(f'<svg {NS} viewBox="0 0 256 256"><rect x="0" y="0" width="256" height="256" fill="#000"/></svg>',
                       name="Box", background="#ffffff")
    img = png(out["maskable-512.png"]).convert("RGB")
    bbox = Image.eval(img, lambda v: 255 - v).getbbox()  # the black square
    half_diag = ((bbox[2] - bbox[0]) ** 2 + (bbox[3] - bbox[1]) ** 2) ** 0.5 / 2
    assert half_diag <= 512 * 0.4 + 1  # inside the 80% safe circle


def test_favicon_is_transparent_around_the_mark():
    ico = png(web_icon_set(SYMBOL, name="x")["favicon.ico"])
    assert ico.convert("RGBA").getpixel((0, 0))[3] == 0
