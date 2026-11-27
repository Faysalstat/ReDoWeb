"""Phase 2 FR-P2-31: brand_assets_service.process_generated_image, the safety
re-encode for images returned by the image model. No AI calls: inputs are
in-memory Pillow fixtures."""

from io import BytesIO

import pytest
from PIL import Image, PngImagePlugin

from app.services import brand_assets_service
from app.services.brand_assets_service import (
    GENERATED_ROLES,
    ROLES,
    BrandAssetError,
    process_generated_image,
)

MB = 1024 * 1024


def _image_bytes(fmt: str, size=(64, 32), mode="RGB", color=(200, 30, 30), **save_kwargs) -> bytes:
    out = BytesIO()
    Image.new(mode, size, color).save(out, fmt, **save_kwargs)
    return out.getvalue()


def _process(data: bytes, role="logo", max_bytes=5 * MB, max_side=1024):
    return process_generated_image(data, role, max_bytes=max_bytes, max_side=max_side)


def _open(result) -> Image.Image:
    img = Image.open(BytesIO(result.data))
    img.load()
    return img


def test_upload_roles_are_unchanged():
    assert ROLES == ("logo", "hero")
    assert GENERATED_ROLES == ("logo", "hero", "section")


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_logo_is_always_png_rgba(fmt):
    result = _process(_image_bytes(fmt), role="logo")
    img = _open(result)
    assert result.ext == "png"
    assert result.role == "logo"
    assert img.format == "PNG"
    assert img.mode == "RGBA"


@pytest.mark.parametrize("role", ["hero", "section"])
@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_hero_and_section_are_always_webp_rgb(role, fmt):
    result = _process(_image_bytes(fmt), role=role)
    img = _open(result)
    assert result.ext == "webp"
    assert result.role == role
    assert img.format == "WEBP"
    assert img.mode == "RGB"


def test_logo_keeps_alpha():
    src = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    src.paste((10, 20, 30, 255), (10, 10, 30, 30))
    out = BytesIO()
    src.save(out, "PNG")
    img = _open(_process(out.getvalue(), role="logo"))
    assert img.getpixel((0, 0))[3] == 0
    assert img.getpixel((20, 20)) == (10, 20, 30, 255)


def test_hero_transparency_is_flattened_onto_white():
    data = _image_bytes("PNG", size=(40, 40), mode="RGBA", color=(0, 0, 0, 0))
    img = _open(_process(data, role="hero"))
    r, g, b = img.getpixel((20, 20))
    assert min(r, g, b) > 245


def test_metadata_is_stripped():
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"  # Make
    exif[0x8825] = {1: "N"}  # GPS IFD
    jpeg = _image_bytes("JPEG", exif=exif.tobytes(), icc_profile=b"fakeprofile")
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "secret")
    png = _image_bytes("PNG", pnginfo=info)
    for data, role in ((jpeg, "hero"), (jpeg, "logo"), (png, "logo"), (png, "section")):
        img = _open(_process(data, role=role))
        assert not img.getexif()
        assert "icc_profile" not in img.info
        assert "Comment" not in img.info
        assert "exif" not in img.info


def test_exif_orientation_is_applied():
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW on display
    data = _image_bytes("JPEG", size=(60, 20), exif=exif.tobytes())
    img = _open(_process(data, role="hero"))
    assert img.size == (20, 60)


@pytest.mark.parametrize("role", GENERATED_ROLES)
def test_downscaled_to_max_side_keeping_ratio(role):
    data = _image_bytes("PNG", size=(800, 400))
    img = _open(_process(data, role=role, max_side=200))
    assert img.size == (200, 100)


def test_small_image_is_not_upscaled():
    img = _open(_process(_image_bytes("PNG", size=(50, 30)), role="section", max_side=1024))
    assert img.size == (50, 30)


def test_rejects_oversize_bytes():
    with pytest.raises(BrandAssetError, match="larger than 1 MB"):
        _process(b"\x89PNG" + b"0" * MB, max_bytes=MB)


def test_rejects_empty():
    with pytest.raises(BrandAssetError, match="empty"):
        _process(b"", role="section")


def test_rejects_pixel_bomb_before_decoding(monkeypatch):
    monkeypatch.setattr(brand_assets_service, "MAX_PIXELS", 100)

    def _no_decode(*args, **kwargs):
        raise AssertionError("pixels must not be decoded")

    from app.ai import image_postprocess

    monkeypatch.setattr(image_postprocess, "load_image", _no_decode)
    with pytest.raises(BrandAssetError, match="dimensions are too large"):
        _process(_image_bytes("PNG", size=(20, 20)), role="hero")


def test_rejects_real_pixel_bomb_header():
    # A tiny PNG whose header claims 100000 x 100000 pixels.
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 100_000, 100_000, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b"")
    with pytest.raises(BrandAssetError, match="dimensions are too large"):
        _process(png, role="logo")


@pytest.mark.parametrize(
    "data",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b"not an image at all",
        _image_bytes("GIF"),
        _image_bytes("BMP"),
    ],
    ids=["svg", "garbage", "gif", "bmp"],
)
@pytest.mark.parametrize("role", GENERATED_ROLES)
def test_rejects_non_png_jpeg_webp(data, role):
    with pytest.raises(BrandAssetError, match="PNG, JPG or WEBP"):
        _process(data, role=role)


def test_rejects_truncated_image():
    noisy = Image.effect_noise((200, 200), 64).convert("RGB")
    out = BytesIO()
    noisy.save(out, "PNG")
    truncated = out.getvalue()[: len(out.getvalue()) // 2]
    with pytest.raises(BrandAssetError, match="PNG, JPG or WEBP"):
        _process(truncated, role="hero")


def test_unknown_role_is_a_programming_error():
    with pytest.raises(ValueError, match="Unknown generated image role"):
        _process(_image_bytes("PNG"), role="favicon")


@pytest.mark.parametrize("mode", ["P", "L", "LA", "CMYK", "I;16"])
def test_odd_input_modes_are_normalised(mode):
    out = BytesIO()
    fmt = "JPEG" if mode == "CMYK" else "PNG"
    Image.new(mode, (16, 16)).save(out, fmt)
    assert _open(_process(out.getvalue(), role="logo")).mode == "RGBA"
    assert _open(_process(out.getvalue(), role="section")).mode == "RGB"
