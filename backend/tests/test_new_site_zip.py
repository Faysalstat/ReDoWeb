"""T5.5: new-site ZIP extras (REPLACE-BEFORE-LAUNCH.md, brand/ logo files,
favicons, placeholder tel:/mailto: unlinking). A redesign ZIP is unchanged."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from app.ai import image_postprocess
from app.ai.blueprint_schema import (
    BlueprintDocument,
    ColorPalette,
    ContactSection,
    Fonts,
    HeroSection,
    MetaBlock,
    PageBlueprint,
    PageSections,
    PricingPlan,
    TeamMember,
    TestimonialItem,
)
from app.ai.brief_blueprint import PLACEHOLDER_CONTACT, PLACEHOLDER_LABELS
from app.services import download_service, new_site_zip

ORIGIN = "https://newsite.example"
FAKE_PHONE = PLACEHOLDER_CONTACT["phone"]
FAKE_EMAIL = PLACEHOLDER_CONTACT["email"]
REAL_EMAIL = "owner@bakery.example"

PAGE_HTML = (
    "<!DOCTYPE html><html><head><title>Bread</title></head><body>"
    '<a href="tel:+15550000000">+1 (555) 000-0000</a>'
    f'<a href="mailto:{FAKE_EMAIL}">{FAKE_EMAIL}</a>'
    f'<a href="mailto:{REAL_EMAIL}">{REAL_EMAIL}</a>'
    '<a href="about.html">About</a>'
    "</body></html>"
)


@pytest.fixture
def storage(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def _blueprint() -> BlueprintDocument:
    contact = ContactSection(
        phone=FAKE_PHONE,
        email=REAL_EMAIL,
        address=PLACEHOLDER_CONTACT["address"],
        hours=PLACEHOLDER_CONTACT["hours"],
        placeholder_fields=["phone", "address", "hours"],
    )
    contact_page = ContactSection(phone=FAKE_PHONE, email=FAKE_EMAIL, placeholder_fields=["phone", "email"])
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="New Bakery",
            colors=ColorPalette(primary="#2563EB", secondary="#0F172A", accent="#38BDF8"),
            fonts=Fonts(heading="Inter", body="Inter"),
        ),
        pages=[
            PageBlueprint(page_url=f"{ORIGIN}/", sections=PageSections(hero=HeroSection(headline="Bread"), contact=contact)),
            PageBlueprint(
                page_url=f"{ORIGIN}/testimonials",
                sections=PageSections(
                    testimonials=[TestimonialItem(quote="", placeholder=True, label=PLACEHOLDER_LABELS["testimonials"])]
                ),
            ),
            PageBlueprint(
                page_url=f"{ORIGIN}/pricing",
                sections=PageSections(pricing=[PricingPlan(plan="", placeholder=True, label=PLACEHOLDER_LABELS["pricing"])]),
            ),
            PageBlueprint(
                page_url=f"{ORIGIN}/team",
                sections=PageSections(team=[TeamMember(name="", placeholder=True, label=PLACEHOLDER_LABELS["team"])]),
            ),
            PageBlueprint(page_url=f"{ORIGIN}/contact", sections=PageSections(contact=contact_page)),
        ],
    )


def _logo_png(color=(37, 99, 235, 255)) -> bytes:
    img = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    img.paste(Image.new("RGBA", (120, 120), color), (40, 40))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _project(storage, kind="new", logo=True, html=PAGE_HTML):
    root = storage / "projects" / "p1"
    out = root / "generated" / "pro"
    (out / "images").mkdir(parents=True)
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / "style.css").write_text("body{}")
    (out / "images" / "x.png").write_bytes(b"png")
    metadata = {"project_id": "p1", "pages": []}
    if kind:
        metadata["kind"] = kind
    (root / "metadata.json").write_text(json.dumps(metadata))
    (root / "blueprint").mkdir()
    (root / "blueprint" / "blueprint.json").write_text(_blueprint().model_dump_json(), encoding="utf-8")
    if logo:
        (root / "brand_assets").mkdir()
        (root / "brand_assets" / "brand-logo.png").write_bytes(_logo_png())
    return root, out


def _zip(storage, output="generated/pro") -> zipfile.ZipFile:
    return zipfile.ZipFile(download_service.build_download_zip("p1", "pro", output))


def _png(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


def test_redesign_zip_is_unchanged_even_with_a_brand_logo(storage, tmp_path):
    root, out = _project(storage, kind=None)
    archive = _zip(storage)
    plain = tmp_path / "plain.zip"
    download_service.write_site_zip(out, plain, excluded_dirs=download_service.NESTED_OUTPUT_DIRS)
    expected = zipfile.ZipFile(plain)

    assert set(archive.namelist()) == {"index.html", "style.css", "images/x.png"}
    assert archive.namelist() == expected.namelist()
    for name in expected.namelist():
        assert archive.read(name) == expected.read(name)


def test_redesign_without_metadata_is_unchanged(storage):
    root, out = _project(storage, kind=None)
    (root / "metadata.json").unlink()
    assert new_site_zip.prepare_new_site_zip(root, out) is None
    assert set(_zip(storage).namelist()) == {"index.html", "style.css", "images/x.png"}


def test_checklist_lists_every_placeholder_and_empty_box(storage):
    _project(storage)
    text = _zip(storage).read("REPLACE-BEFORE-LAUNCH.md").decode("utf-8")

    assert "## index.html" in text and "## contact.html" in text
    assert text.count(FAKE_PHONE) == 2
    assert FAKE_EMAIL in text
    assert PLACEHOLDER_CONTACT["address"] in text and PLACEHOLDER_CONTACT["hours"] in text
    assert REAL_EMAIL not in text  # a real value is never listed
    for key in ("testimonials", "pricing", "team"):
        assert PLACEHOLDER_LABELS[key] in text
    assert "## testimonials.html" in text and "## pricing.html" in text and "## team.html" in text


def test_checklist_without_placeholders_says_nothing_to_replace():
    bp = BlueprintDocument(
        meta=_blueprint().meta,
        pages=[PageBlueprint(page_url=f"{ORIGIN}/", sections=PageSections(contact=ContactSection(phone="512 555 0199")))],
    )
    assert "Nothing to replace" in new_site_zip.render_checklist(bp)


def test_checklist_without_a_blueprint_says_it_could_not_be_generated():
    text = new_site_zip.render_checklist(None)
    assert "could not be generated" in text
    assert "Nothing to replace" not in text


def test_brand_files_are_decodable_pngs_with_expected_modes_and_sizes(storage):
    _project(storage)
    archive = _zip(storage)
    names = set(archive.namelist())
    assert {
        "brand/logo.png",
        "brand/logo-light.png",
        "brand/logo-dark.png",
        "brand/logo-full.png",
        "favicon.png",
        "favicon-32.png",
        "favicon-48.png",
        "apple-touch-icon.png",
    } <= names

    for name in ("brand/logo.png", "brand/logo-light.png", "brand/logo-dark.png", "brand/logo-full.png"):
        assert _png(archive.read(name)).mode == "RGBA"
    full = _png(archive.read("brand/logo-full.png"))
    assert full.height == 256 and full.width > 256  # mark + site name
    dark = _png(archive.read("brand/logo-dark.png"))
    assert dark.getpixel((100, 100))[:3] == (255, 255, 255)
    assert _png(archive.read("favicon-32.png")).size == (32, 32)
    assert _png(archive.read("favicon-48.png")).size == (48, 48)
    assert _png(archive.read("favicon.png")).size == (48, 48)
    touch = _png(archive.read("apple-touch-icon.png"))
    assert touch.size == (180, 180) and touch.mode == "RGB"


def test_generated_dark_logo_is_used_when_present(storage):
    root, _ = _project(storage)
    (root / "brand_assets" / "brand-logo-dark.png").write_bytes(_logo_png(color=(10, 200, 10, 255)))
    dark = _png(_zip(storage).read("brand/logo-dark.png"))
    assert dark.getpixel((100, 100))[:3] == (10, 200, 10)


@pytest.mark.parametrize("uploaded", [True, False])
def test_brand_folder_follows_the_applied_logo_candidate(storage, uploaded):
    """T3.11 / FR-P2-49: the ZIP's brand/ follows the applied AI logo, not
    the upload (and not the upload's dark file); also with no upload."""
    root, _ = _project(storage, logo=uploaded)
    if uploaded:
        (root / "brand_assets" / "brand-logo-dark.png").write_bytes(_logo_png(color=(10, 200, 10, 255)))
    candidate = root / "brand_candidates" / "pro" / "1" / "logo-a.png"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(_logo_png(color=(220, 20, 60, 255)))

    archive = zipfile.ZipFile(
        download_service.build_download_zip("p1", "pro", "generated/pro", brand_logo_path=candidate)
    )
    assert _png(archive.read("brand/logo.png")).getpixel((100, 100))[:3] == (220, 20, 60)
    assert _png(archive.read("brand/logo-dark.png")).getpixel((100, 100))[:3] == (255, 255, 255)
    assert "favicon.png" in archive.namelist()


def test_redesign_zip_ignores_a_brand_logo_path(storage):
    root, out = _project(storage, kind=None)
    candidate = root / "logo-a.png"
    candidate.write_bytes(_logo_png())
    archive = zipfile.ZipFile(
        download_service.build_download_zip("p1", "pro", "generated/pro", brand_logo_path=candidate)
    )
    assert not any(n.startswith("brand/") for n in archive.namelist())


def test_placeholder_links_unlinked_in_zip_but_not_on_disk(storage):
    _, out = _project(storage)
    html = _zip(storage).read("index.html").decode("utf-8")

    assert "tel:" not in html
    assert f"mailto:{FAKE_EMAIL}" not in html
    assert FAKE_EMAIL in html and "+1 (555) 000-0000" in html  # visible text stays
    assert f'href="mailto:{REAL_EMAIL}"' in html  # a real email keeps its link
    assert (out / "index.html").read_text(encoding="utf-8") == PAGE_HTML


def test_favicon_links_added_only_when_page_has_none(storage):
    _project(storage)
    html = _zip(storage).read("index.html").decode("utf-8")
    assert html.count('rel="icon"') == 1 and 'rel="apple-touch-icon"' in html


def test_existing_icon_link_is_not_duplicated(storage):
    page = '<html><head><link rel="icon" href="images/x.png"></head><body></body></html>'
    _project(storage, html=page)
    assert _zip(storage).read("index.html").decode("utf-8") == page


def test_no_brand_logo_means_no_brand_files_and_no_icon_links(storage):
    _project(storage, logo=False)
    archive = _zip(storage)
    names = set(archive.namelist())
    assert not any(n.startswith("brand/") or n.startswith("favicon") for n in names)
    assert "apple-touch-icon.png" not in names and "REPLACE-BEFORE-LAUNCH.md" in names
    assert 'rel="icon"' not in archive.read("index.html").decode("utf-8")


def test_image_failure_still_builds_zip_without_brand(storage, monkeypatch):
    _project(storage)

    def boom(*args, **kwargs):
        raise image_postprocess.ImagePostprocessError("broken")

    monkeypatch.setattr(image_postprocess, "render_logo_full", boom)
    archive = _zip(storage)
    names = set(archive.namelist())
    assert not any(n.startswith("brand/") or n.startswith("favicon") for n in names)
    assert {"index.html", "REPLACE-BEFORE-LAUNCH.md"} <= names
    assert "tel:" not in archive.read("index.html").decode("utf-8")


def test_logo_full_uses_local_heading_font_when_present(storage, monkeypatch):
    _project(storage)
    seen = {}
    font = Path("/fonts/Inter-Bold.ttf")
    real_render = image_postprocess.render_logo_full

    def resolve(family, fonts_dir=None):
        seen["family"] = family
        return font

    def render(mark, site_name, font_path=None, **kwargs):
        seen["font_path"] = font_path
        return real_render(mark, site_name, None, **kwargs)

    monkeypatch.setattr(image_postprocess, "resolve_font_file", resolve)
    monkeypatch.setattr(image_postprocess, "render_logo_full", render)
    assert "brand/logo-full.png" in _zip(storage).namelist()
    assert seen == {"family": "Inter", "font_path": font}


def test_corrupt_logo_still_builds_zip(storage):
    root, _ = _project(storage)
    (root / "brand_assets" / "brand-logo.png").write_bytes(b"not an image")
    names = set(_zip(storage).namelist())
    assert "index.html" in names and "brand/logo.png" not in names


def test_seo_next_steps_points_to_the_checklist(storage):
    root, out = _project(storage)
    seo = out / "seo"
    seo.mkdir()
    (seo / "index.html").write_text(PAGE_HTML, encoding="utf-8")
    (seo / "SEO-NEXT-STEPS.md").write_bytes(b"# SEO\n")
    archive = _zip(storage, output="generated/pro/seo")
    assert "REPLACE-BEFORE-LAUNCH.md" in archive.read("SEO-NEXT-STEPS.md").decode("utf-8")
    assert (seo / "SEO-NEXT-STEPS.md").read_bytes() == b"# SEO\n"


def test_redesign_seo_next_steps_unchanged(storage):
    _, out = _project(storage, kind=None)
    seo = out / "seo"
    seo.mkdir()
    (seo / "SEO-NEXT-STEPS.md").write_bytes(b"# SEO\n")
    assert _zip(storage, output="generated/pro/seo").read("SEO-NEXT-STEPS.md") == b"# SEO\n"


def test_real_file_wins_over_extra_file_of_same_name(storage):
    _, out = _project(storage)
    (out / "favicon.png").write_bytes(b"site's own")
    archive = _zip(storage)
    assert archive.read("favicon.png") == b"site's own"
    # Icon links aren't added when the site ships its own favicon.png.
    assert 'rel="icon"' not in archive.read("index.html").decode("utf-8")
