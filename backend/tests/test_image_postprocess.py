"""image_postprocess: deterministic Pillow post-processing, on in-memory
fixture images (no files, no network, no AI)."""

from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from app.ai import image_postprocess as ip

MARK_RGB = (200, 30, 60)


def _logo_on_white(size=400, box=(120, 120, 280, 280), shape="circle", color=MARK_RGB):
    img = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    if shape == "circle":
        draw.ellipse(box, fill=color)
    else:
        draw.rectangle(box, fill=color)
    return img


def _gradient(width=600, height=400):
    img = Image.new("RGB", (width, height))
    img.putdata([(x * 255 // width, y * 255 // height, 120) for y in range(height) for x in range(width)])
    return img


# --- background removal -----------------------------------------------------


def test_remove_flat_background_makes_white_transparent_and_keeps_mark():
    out = ip.remove_flat_background(_logo_on_white())
    assert out.mode == "RGBA"
    # circle area ~ pi*80^2 / 400^2 = 12.6%, so the rest (~87%) is transparent
    assert ip.transparency_coverage(out) > 0.85
    assert out.getpixel((200, 200)) == (*MARK_RGB, 255)
    assert out.getpixel((5, 5))[3] == 0


def test_remove_flat_background_feathers_edge_inward_only():
    out = ip.remove_flat_background(_logo_on_white(shape="square"), feather_px=1)
    # Edge pixel of the square is softened, the white pixel just outside stays clear.
    assert 0 < out.getpixel((120, 200))[3] < 255
    assert out.getpixel((119, 200))[3] == 0
    assert out.getpixel((200, 200))[3] == 255


def test_remove_flat_background_leaves_non_white_photo_opaque():
    out = ip.remove_flat_background(_gradient())
    assert ip.transparency_coverage(out) < 0.01


def test_remove_flat_background_accepts_palette_and_cmyk_inputs():
    for mode in ("P", "CMYK", "LA", "L"):
        out = ip.remove_flat_background(_logo_on_white().convert(mode))
        assert out.mode == "RGBA"
        assert ip.transparency_coverage(out) > 0.8


def test_oversized_image_is_rejected(monkeypatch):
    monkeypatch.setattr(ip, "MAX_PIXELS", 100)
    with pytest.raises(ip.ImagePostprocessError):
        ip.remove_flat_background(Image.new("RGB", (20, 20)))


def test_load_image_rejects_garbage_and_huge(monkeypatch):
    with pytest.raises(ip.ImagePostprocessError):
        ip.load_image(b"not an image")
    data = ip.to_png_bytes(Image.new("RGB", (20, 20)))
    assert ip.load_image(data).mode == "RGBA"
    monkeypatch.setattr(ip, "MAX_PIXELS", 100)
    with pytest.raises(ip.ImagePostprocessError):
        ip.load_image(data)


# --- trim / square / checks -------------------------------------------------


def test_trim_and_square_centres_off_centre_mark():
    src = ip.remove_flat_background(_logo_on_white(box=(10, 10, 110, 60), shape="square"))
    assert not ip.mark_bbox_ok(src)
    out = ip.trim_and_square(src, size=512, margin_ratio=0.1)
    assert out.size == (512, 512)
    left, top, right, bottom = out.getchannel("A").getbbox()
    # longer side fills the inner area, and the mark is centred both ways
    assert right - left == pytest.approx(512 * 0.8, abs=2)
    assert abs((left + right) / 2 - 256) <= 1
    assert abs((top + bottom) / 2 - 256) <= 1
    assert ip.mark_bbox_ok(out)


def test_trim_and_square_of_empty_image_is_empty():
    out = ip.trim_and_square(Image.new("RGBA", (50, 50), (0, 0, 0, 0)), size=64)
    assert out.size == (64, 64)
    assert ip.transparency_coverage(out) == 1.0


def test_mark_bbox_ok_cases():
    centred = ip.remove_flat_background(_logo_on_white())
    tiny = ip.remove_flat_background(_logo_on_white(box=(195, 195, 205, 205)))
    off_centre = ip.remove_flat_background(_logo_on_white(box=(250, 250, 390, 390)))
    blank = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    assert ip.mark_bbox_ok(centred)
    assert not ip.mark_bbox_ok(tiny)
    assert not ip.mark_bbox_ok(off_centre)
    assert not ip.mark_bbox_ok(blank)


def test_logo_variants_dark_is_white_where_opaque():
    mark = ip.remove_flat_background(_logo_on_white())
    light, dark = ip.logo_variants(mark, ["#c81e3c"])
    assert light.getpixel((200, 200)) == (*MARK_RGB, 255)
    assert dark.getpixel((200, 200)) == (255, 255, 255, 255)
    assert dark.getchannel("A").tobytes() == mark.getchannel("A").tobytes()
    assert dark.getpixel((5, 5))[3] == 0


def test_logo_variants_recolours_too_light_mark_for_light_headers():
    pale = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    ImageDraw.Draw(pale).rectangle((30, 30, 70, 70), fill=(235, 235, 235, 255))
    light, _ = ip.logo_variants(pale, ["#ffffff", "#123456", "not-a-colour"])
    assert light.getpixel((50, 50)) == (0x12, 0x34, 0x56, 255)
    light_default, _ = ip.logo_variants(pale, None)
    assert light_default.getpixel((50, 50)) == (17, 17, 17, 255)


# --- crop / fit ---------------------------------------------------------------


@pytest.mark.parametrize(
    "size,ratio,expected",
    [
        ((1920, 1200), "16:9", (1920, 1080)),
        ((1600, 1600), "16:9", (1600, 900)),
        ((1600, 900), "4:3", (1200, 900)),
        ((800, 1200), "4:3", (800, 600)),
        ((1000, 600), "1:1", (600, 600)),
    ],
)
def test_crop_to_ratio_is_exact(size, ratio, expected):
    assert ip.crop_to_ratio(_gradient(*size), ratio).size == expected


@pytest.mark.parametrize("bad", ["", "16x9", "0:9", "a:b", "16:9:1"])
def test_crop_to_ratio_rejects_bad_ratio(bad):
    with pytest.raises(ip.ImagePostprocessError):
        ip.crop_to_ratio(_gradient(100, 100), bad)


def test_fit_size_downscales_and_upscales_once():
    assert ip.fit_size(_gradient(2400, 1500), (1920, 1080), 600).size == (1920, 1080)
    # 1200 -> 1920 is a 1.6x upscale: allowed
    assert ip.fit_size(_gradient(1200, 800), (1920, 1080), 600).size == (1920, 1080)


def test_fit_size_rejects_too_small():
    with pytest.raises(ip.ImageTooSmallError):
        ip.fit_size(_gradient(500, 400), (1920, 1080), 600)  # below min_side
    with pytest.raises(ip.ImageTooSmallError):
        ip.fit_size(_gradient(900, 700), (1920, 1080), 600)  # would need > 2x


# --- full logo / favicons / encoding -----------------------------------------


def test_render_logo_full_without_font_file_uses_bundled_font(tmp_path):
    mark = ip.remove_flat_background(_logo_on_white())
    for font_path in (None, tmp_path / "missing.ttf"):
        out = ip.render_logo_full(mark, "Acme Bakery", font_path)
        assert out.mode == "RGBA"
        assert out.height == 256
        assert out.width > out.height
        # mark and text are both drawn; corners stay transparent
        assert out.getchannel("A").getbbox() is not None
        text_area = out.crop((300, 0, out.width, out.height))
        assert text_area.getchannel("A").getbbox() is not None
        assert out.getpixel((0, 0))[3] == 0


def test_render_logo_full_with_empty_name_is_mark_only():
    mark = ip.remove_flat_background(_logo_on_white())
    out = ip.render_logo_full(mark, "   ", None, height=128)
    assert out.size == (128, 128)


def test_make_favicons_sizes_and_decodable():
    mark = ip.remove_flat_background(_logo_on_white())
    icons = ip.make_favicons(mark)
    assert set(icons) == {"favicon-32.png", "favicon-48.png", "apple-touch-icon.png"}
    expected = {"favicon-32.png": 32, "favicon-48.png": 48, "apple-touch-icon.png": 180}
    for name, px in expected.items():
        with Image.open(BytesIO(icons[name])) as img:
            assert img.format == "PNG"
            assert img.size == (px, px)
    with Image.open(BytesIO(icons["apple-touch-icon.png"])) as touch:
        assert touch.mode == "RGB"
        assert touch.getpixel((0, 0)) == (255, 255, 255)
    with Image.open(BytesIO(icons["favicon-32.png"])) as small:
        assert small.mode == "RGBA"
        assert small.getpixel((0, 0))[3] == 0


def test_encoders_strip_metadata_and_decode():
    img = _gradient(64, 48)
    img.info["comment"] = "secret"
    png = ip.to_png_bytes(img)
    webp = ip.to_webp_bytes(img)
    with Image.open(BytesIO(png)) as p:
        assert p.size == (64, 48) and "comment" not in p.info
    with Image.open(BytesIO(webp)) as w:
        assert w.format == "WEBP" and w.size == (64, 48)
