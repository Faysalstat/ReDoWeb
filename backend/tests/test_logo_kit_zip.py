"""Phase 2 T10.7b: the ZIP's brand/ folder follows the applied logo's kit.
New sites get the SVG kit (+ web icons) for an SVG-engine logo and the
PNG kit (+ Pillow lockups) for an image-engine logo; a redesign gets a
brand/ folder only when an AI logo is applied, and is byte-identical
otherwise. Real files on a tmp storage root, no AI or HTTP calls."""

import io
import json
import zipfile

import pytest
from PIL import Image

from app.ai.logo_svg.lockup import build_lockup, symbol_variants
from app.ai.logo_svg.render import render_png
from app.services import download_service, new_site_zip
from tests.test_new_site_zip import PAGE_HTML, _blueprint, _logo_png

SYMBOL = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><title>Mark</title>'
          '<circle cx="128" cy="128" r="100" fill="#2563EB"/></svg>')
CID = "r1-logo-0a-0123456789ab"
REL = "brand_candidates/pro/1"


@pytest.fixture
def storage(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def _project(storage, kind="new"):
    root = storage / "projects" / "p1"
    out = root / "generated" / "pro"
    (out / "images").mkdir(parents=True)
    (out / "index.html").write_text(PAGE_HTML, encoding="utf-8")
    (out / "style.css").write_text("body{}")
    (out / "images" / "x.png").write_bytes(b"png")
    metadata = {"project_id": "p1", "pages": []}
    if kind:
        metadata["kind"] = kind
    (root / "metadata.json").write_text(json.dumps(metadata))
    (root / "blueprint").mkdir()
    (root / "blueprint" / "blueprint.json").write_text(_blueprint().model_dump_json(), encoding="utf-8")
    return root, out


def _svg_candidate(root) -> tuple:
    """An SVG-engine candidate's files, as logo_svg/agent.py writes them."""
    d = root / REL
    d.mkdir(parents=True, exist_ok=True)
    files = {f"{CID}.png": render_png(SYMBOL, 128), f"{CID}.svg": SYMBOL}
    variants = {"symbol_png": f"{CID}.png", "symbol_svg": f"{CID}.svg"}
    for theme in ("light", "dark"):
        svg, png = build_lockup(SYMBOL, "New Bakery", None, theme=theme)
        files[f"{CID}-lockup-{theme}.svg"], files[f"{CID}-lockup-{theme}.png"] = svg, png
        variants[f"lockup_{theme}_svg"], variants[f"lockup_{theme}_png"] = (
            f"{CID}-lockup-{theme}.svg", f"{CID}-lockup-{theme}.png")
    for name, svg in symbol_variants(SYMBOL).items():
        files[f"{CID}-{name}.svg"] = svg
        variants[f"{name}_svg"] = f"{CID}-{name}.svg"
    for name, data in files.items():
        (d / name).write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return d / f"{CID}.png", {k: (d / v).resolve() for k, v in variants.items()}


def _png_candidate(root, lockups=True) -> tuple:
    d = root / REL
    d.mkdir(parents=True, exist_ok=True)
    (d / "logo-a.png").write_bytes(_logo_png(color=(220, 20, 60, 255)))
    variants = {"symbol_png": (d / "logo-a.png").resolve()}
    if lockups:
        for theme in ("light", "dark"):
            (d / f"logo-a-lockup-{theme}.png").write_bytes(_logo_png())
            variants[f"lockup_{theme}_png"] = (d / f"logo-a-lockup-{theme}.png").resolve()
    return d / "logo-a.png", variants


def _zip(**kw) -> zipfile.ZipFile:
    return zipfile.ZipFile(download_service.build_download_zip("p1", "pro", "generated/pro", **kw))


def _plain(out, tmp_path) -> zipfile.ZipFile:
    plain = tmp_path / "plain.zip"
    download_service.write_site_zip(out, plain, excluded_dirs=download_service.NESTED_OUTPUT_DIRS)
    return zipfile.ZipFile(plain)


def _same(archive: zipfile.ZipFile, expected: zipfile.ZipFile) -> None:
    assert archive.namelist() == expected.namelist()
    for info in expected.infolist():
        assert archive.read(info.filename) == expected.read(info.filename)
        assert archive.getinfo(info.filename).compress_type == info.compress_type


# --- pin: a redesign without an applied AI logo is unchanged -------------------------


def test_pin_redesign_zip_without_an_applied_ai_logo_is_byte_identical(storage, tmp_path):
    """Written before T10.7b's ZIP changes and passing on the old code: a
    redesign with candidates on disk but none applied (the route passes no
    logo) zips exactly like the plain archive."""
    root, out = _project(storage, kind=None)
    _svg_candidate(root)
    (root / "brand_assets").mkdir()
    (root / "brand_assets" / "brand-logo.png").write_bytes(_logo_png())
    _same(_zip(), _plain(out, tmp_path))


def test_redesign_zip_without_a_logo_path_ignores_stray_variants(storage, tmp_path):
    """Variants alone (no applied logo file) never add a brand/ folder."""
    root, out = _project(storage, kind=None)
    _, variants = _svg_candidate(root)
    _same(_zip(brand_logo_variants=variants), _plain(out, tmp_path))


# --- new site -----------------------------------------------------------------------

SVG_KIT = {
    "brand/logo.svg", "brand/logo.png",
    "brand/logo-lockup-light.svg", "brand/logo-lockup-light.png",
    "brand/logo-lockup-dark.svg", "brand/logo-lockup-dark.png",
    "brand/logo-black.svg", "brand/logo-white.svg", "brand/head-snippet.html",
}
WEB_ICONS = {"favicon.ico", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "maskable-512.png",
             "site.webmanifest"}
PNG_KIT = {"brand/logo.png", "brand/logo-light.png", "brand/logo-dark.png", "brand/logo-full.png",
           "favicon.png", "favicon-32.png", "favicon-48.png", "apple-touch-icon.png"}


def _brand_names(archive) -> set[str]:
    site = {"index.html", "style.css", "images/x.png", new_site_zip.CHECKLIST_NAME}
    return set(archive.namelist()) - site


def test_new_site_svg_engine_logo_gets_the_svg_kit_and_web_icons(storage):
    root, out = _project(storage)
    path, variants = _svg_candidate(root)
    archive = _zip(brand_logo_path=path, brand_logo_variants=variants)

    assert _brand_names(archive) == SVG_KIT | WEB_ICONS
    for name in (n for n in SVG_KIT if n.endswith(".svg")):
        text = archive.read(name).decode("utf-8")
        assert text.startswith("<svg") and "<script" not in text and "<text" not in text
    manifest = json.loads(archive.read("site.webmanifest"))
    assert manifest["name"] == "New Bakery"
    assert Image.open(io.BytesIO(archive.read("icon-512.png"))).size == (512, 512)
    assert archive.read("brand/logo.png") == path.read_bytes()
    html = archive.read("index.html").decode("utf-8")
    assert new_site_zip.SVG_KIT_ICON_LINKS in html and 'href="favicon.png"' not in html
    assert (out / "index.html").read_text(encoding="utf-8") == PAGE_HTML  # never on disk
    assert not list(out.rglob("*.svg"))


def test_new_site_image_engine_logo_keeps_the_png_kit_plus_its_lockups(storage):
    root, _ = _project(storage)
    path, variants = _png_candidate(root)
    archive = _zip(brand_logo_path=path, brand_logo_variants=variants)

    assert _brand_names(archive) == PNG_KIT | {"brand/logo-lockup-light.png", "brand/logo-lockup-dark.png"}
    assert archive.read("brand/logo-lockup-dark.png") == variants["lockup_dark_png"].read_bytes()
    assert 'href="favicon.png"' in archive.read("index.html").decode("utf-8")


def test_new_site_image_engine_logo_without_lockups_is_todays_png_kit(storage):
    root, _ = _project(storage)
    path, variants = _png_candidate(root, lockups=False)
    assert _brand_names(_zip(brand_logo_path=path, brand_logo_variants=variants)) == PNG_KIT


def test_unreadable_symbol_svg_falls_back_to_the_png_kit(storage):
    root, _ = _project(storage)
    path, variants = _svg_candidate(root)
    variants["symbol_svg"].write_text("<svg><script>alert(1)</script></svg>", encoding="utf-8")
    names = _brand_names(_zip(brand_logo_path=path, brand_logo_variants=variants))
    assert PNG_KIT <= names and not any(n.endswith(".svg") for n in names)


def test_variant_paths_outside_the_candidates_folder_are_ignored(storage):
    root, _ = _project(storage)
    path, variants = _svg_candidate(root)
    outside = root / "generated" / "evil.svg"
    outside.write_text(SYMBOL, encoding="utf-8")
    other_tier = root / "brand_candidates" / "premium" / "x.png"
    other_tier.parent.mkdir(parents=True)
    other_tier.write_bytes(b"not mine")
    variants.update(black_svg=outside, lockup_dark_png=other_tier)
    names = _brand_names(_zip(brand_logo_path=path, brand_logo_variants=variants))
    assert "brand/logo-black.svg" not in names and "brand/logo-lockup-dark.png" not in names
    assert "brand/logo.svg" in names and "favicon.ico" in names


# --- redesign with an applied AI logo -----------------------------------------------


def test_redesign_with_an_applied_svg_logo_gets_brand_folder_only(storage, tmp_path):
    root, out = _project(storage, kind=None)
    path, variants = _svg_candidate(root)
    archive = _zip(brand_logo_path=path, brand_logo_variants=variants)
    plain = _plain(out, tmp_path)

    extra = set(archive.namelist()) - set(plain.namelist())
    assert extra == SVG_KIT | {f"brand/{n}" for n in WEB_ICONS}
    for name in plain.namelist():  # the site's own files are untouched
        assert archive.read(name) == plain.read(name)
    assert new_site_zip.CHECKLIST_NAME not in archive.namelist()


def test_redesign_with_an_applied_image_engine_logo_gets_the_png_kit_in_brand(storage, tmp_path):
    root, out = _project(storage, kind=None)
    path, variants = _png_candidate(root)
    archive = _zip(brand_logo_path=path, brand_logo_variants=variants)
    extra = set(archive.namelist()) - set(_plain(out, tmp_path).namelist())
    assert extra == {n if n.startswith("brand/") else f"brand/{n}" for n in PNG_KIT} | {
        "brand/logo-lockup-light.png", "brand/logo-lockup-dark.png"}


def test_redesign_logo_path_outside_the_candidates_folder_is_ignored(storage, tmp_path):
    root, out = _project(storage, kind=None)
    _, variants = _svg_candidate(root)
    stray = root / "brand_candidates" / "premium" / "logo.png"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(_logo_png())
    _same(_zip(brand_logo_path=stray, brand_logo_variants=variants), _plain(out, tmp_path))
