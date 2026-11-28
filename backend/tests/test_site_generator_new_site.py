"""Phase 2 T4.3: the new-site generator variant (kind == "new") and the
dark-logo branch. The redesign path is pinned in test_redesign_pins.py; these
tests cover only the new behaviour and that it is selected by kind. No AI
call is made: _run_agent_loop is replaced by a fake that captures and stops."""

import json
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.ai import site_generator
from app.ai.blueprint_legacy_compat import render_design_md_compat
from app.ai.blueprint_schema import (
    BlueprintDocument,
    ColorPalette,
    Fonts,
    HeroSection,
    MetaBlock,
    PageBlueprint,
    PageSections,
)
from app.services import brand_assets_service

REDESIGN_SENTENCE = "downloaded from the original site"


def _png(color=(200, 30, 30)) -> bytes:
    out = BytesIO()
    Image.new("RGB", (64, 32), color).save(out, "PNG")
    return out.getvalue()


def _save_brand(root: Path, role: str, data: bytes) -> None:
    image = brand_assets_service.process_image_bytes(data, role, max_bytes=5 * 1024 * 1024, max_side=1024)
    brand_assets_service.save(root, image)


def _save_dark_logo(root: Path) -> None:
    """What the image stage will write later (T4.6/T2.4): a server-named
    brand_assets/brand-logo-dark.png."""
    target = root / brand_assets_service.BRAND_ASSETS_DIR
    target.mkdir(parents=True, exist_ok=True)
    (target / "brand-logo-dark.png").write_bytes(_png((240, 240, 240)))


class _Stop(Exception):
    pass


def _capture(monkeypatch) -> list[dict]:
    captured: list[dict] = []

    def fake_loop(settings, model, system_prompt, user_message, dispatch, **kwargs):
        captured.append({"system": system_prompt, "user": user_message})
        raise _Stop

    monkeypatch.setattr(site_generator.tier_service, "is_tier_enabled", lambda key: True)
    monkeypatch.setattr(site_generator, "_run_agent_loop", fake_loop)
    return captured


def _template() -> Path:
    return sorted(site_generator.PROMPTS_DIR.glob("*.txt"))[0]


def _blueprint(pages: int) -> BlueprintDocument:
    slugs = ["", "about", "contact"][:pages]
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Acme Bakery",
            colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
            fonts=Fonts(heading="Inter", body="Inter"),
        ),
        pages=[
            PageBlueprint(
                page_url=f"https://example.invalid/{slug}",
                sections=PageSections(hero=HeroSection(headline=f"Page {slug or 'home'}")),
            )
            for slug in slugs
        ],
    )


def _make_project(tmp_path: Path, kind: str | None, pages: int = 1, preview: bool = False) -> Path:
    root = tmp_path / "project"
    (root / "blueprint").mkdir(parents=True)
    blueprint = _blueprint(pages)
    (root / "blueprint" / "blueprint.json").write_text(json.dumps(blueprint.model_dump(mode="json")), encoding="utf-8")
    (root / "blueprint" / "design.md").write_text(render_design_md_compat(blueprint), encoding="utf-8")
    metadata = {"source_url": None, "pages": [], "assets": []}
    if kind is not None:
        metadata["kind"] = kind
    (root / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    _save_brand(root, "logo", _png())
    if preview:
        out = root / "generated" / "pro"
        out.mkdir(parents=True)
        (out / "index.html").write_text(
            "<!DOCTYPE html><html><head><link rel=\"stylesheet\" href=\"style.css\"></head>"
            "<body><header><nav><a href=\"index.html\">Home</a></nav></header><main></main>"
            "<footer></footer></body></html>",
            encoding="utf-8",
        )
        (out / "style.css").write_text(".hero { padding: 1rem; }\n", encoding="utf-8")
    return root


# --- constants ---------------------------------------------------------------


def test_new_site_constants_swap_the_redesign_images_sentence():
    for redesign, new_site in (
        (site_generator.TECH_CONSTRAINTS, site_generator.TECH_CONSTRAINTS_NEW_SITE),
        (site_generator.FULL_SITE_TECH_CONSTRAINTS, site_generator.FULL_SITE_TECH_CONSTRAINTS_NEW_SITE),
    ):
        assert REDESIGN_SENTENCE in redesign
        assert REDESIGN_SENTENCE not in new_site
        assert site_generator._NEW_SITE_IMAGES_SENTENCE in new_site
        # Everything else is the redesign text, plus the appended block.
        expected = redesign.replace(
            site_generator._REDESIGN_IMAGES_SENTENCE, site_generator._NEW_SITE_IMAGES_SENTENCE
        ) + site_generator.NEW_SITE_ADDENDUM
        assert new_site == expected
        assert new_site.endswith(site_generator.NEW_SITE_ADDENDUM)


def test_new_site_addendum_covers_anchors_dark_logo_and_placeholder_urls():
    addendum = site_generator.NEW_SITE_ADDENDUM
    # T4.9: the logo-symbol wording moved to the per-project slots block
    # (only when a logo file exists); the addendum points at the anchors.
    assert "data-rdw" in addendum and "Brand image slots" in addendum
    assert "images/brand-logo-dark." in addendum
    assert "example.invalid" in addendum
    assert "canonical" in addendum and "og:url" in addendum
    assert "relative links" in addendum
    assert "no stock photos" in addendum


def test_new_site_addendum_explains_placeholder_and_empty_box_markers():
    """T5.3: design.md marks fake contact values PLACEHOLDER and empty
    testimonial/pricing/team boxes EMPTY BOX; the new-site addendum (never the
    redesign constants) says how to render them."""
    addendum = site_generator.NEW_SITE_ADDENDUM
    assert "PLACEHOLDER" in addendum and "EMPTY BOX" in addendum
    assert "dashed outline" in addendum and '"Sample" badge' in addendum
    assert "never put it in a mailto:, tel:" in addendum
    assert "never invent quotes, names, prices" in addendum
    for redesign in (site_generator.TECH_CONSTRAINTS, site_generator.FULL_SITE_TECH_CONSTRAINTS):
        assert "PLACEHOLDER" not in redesign and "EMPTY BOX" not in redesign


def test_new_site_variant_refuses_text_without_the_sentence():
    with pytest.raises(RuntimeError):
        site_generator._new_site_variant("no images sentence here")


def test_is_new_site_selection():
    assert site_generator._is_new_site({"kind": "new"}) is True
    assert site_generator._is_new_site({"kind": "redesign"}) is False
    assert site_generator._is_new_site({}) is False


# --- generate_site / generate_full_site pick the variant by kind ----------------


@pytest.mark.parametrize(
    ("kind", "expected_attr"),
    [("new", "TECH_CONSTRAINTS_NEW_SITE"), (None, "TECH_CONSTRAINTS"), ("redesign", "TECH_CONSTRAINTS")],
)
def test_generate_site_selects_constraints_by_kind(tmp_path, monkeypatch, kind, expected_attr):
    root = _make_project(tmp_path, kind)
    captured = _capture(monkeypatch)
    template = _template()
    with pytest.raises(_Stop):
        site_generator.generate_site(root, "pro", template_override=template.name, generation_model="test/model")
    expected = template.read_text(encoding="utf-8") + getattr(site_generator, expected_attr)
    if kind == "new":
        expected += site_generator._new_site_slots_block(root)
    assert captured[0]["system"] == expected


@pytest.mark.parametrize(
    ("kind", "expected_attr"),
    [
        ("new", "FULL_SITE_TECH_CONSTRAINTS_NEW_SITE"),
        (None, "FULL_SITE_TECH_CONSTRAINTS"),
        ("redesign", "FULL_SITE_TECH_CONSTRAINTS"),
    ],
)
def test_generate_full_site_selects_constraints_by_kind(tmp_path, monkeypatch, kind, expected_attr):
    root = _make_project(tmp_path, kind, pages=3, preview=True)
    captured = _capture(monkeypatch)
    template = _template()
    with pytest.raises(_Stop):
        site_generator.generate_full_site(root, "pro", template_override=template.name, generation_model="test/model")
    expected = template.read_text(encoding="utf-8") + getattr(site_generator, expected_attr)
    if kind == "new":
        expected += site_generator._new_site_slots_block(root, full_site=True)
    assert captured[0]["system"] == expected


# --- dark-logo branch ---------------------------------------------------------


def test_dark_logo_copied_and_named_when_present(tmp_path, monkeypatch):
    root = _make_project(tmp_path, "new")
    _save_dark_logo(root)
    captured = _capture(monkeypatch)
    with pytest.raises(_Stop):
        site_generator.generate_site(root, "pro", template_override=_template().name, generation_model="test/model")

    images = root / "generated" / "pro" / "images"
    assert (images / "brand-logo-dark.png").read_bytes() == (root / "brand_assets" / "brand-logo-dark.png").read_bytes()
    assert (images / "brand-logo.png").is_file()
    user = captured[0]["user"]
    assert "- images/brand-logo-dark.png" in user  # in the image list
    assert "- Dark-background logo: images/brand-logo-dark.png" in user  # in the brand block


def test_brand_images_block_dark_logo_line(tmp_path):
    _save_brand(tmp_path, "logo", _png())
    without_dark = site_generator._brand_images_block(tmp_path)
    _save_dark_logo(tmp_path)
    with_dark = site_generator._brand_images_block(tmp_path)
    dark_line = (
        "- Dark-background logo: images/brand-logo-dark.png -- use this instead of the logo on dark "
        "headers, footers and sections, so the logo always contrasts with its background.\n"
    )
    assert dark_line not in without_dark
    assert with_dark == without_dark.replace(
        "in the header and footer.\n", "in the header and footer.\n" + dark_line, 1
    )
    # The full-site variant (no hero line) names it too.
    assert dark_line in site_generator._brand_images_block(tmp_path, include_hero=False)


def test_dark_logo_absent_leaves_images_and_block_unchanged(tmp_path):
    _save_brand(tmp_path, "logo", _png())
    out = tmp_path / "out"
    assert site_generator._copy_images(tmp_path, out, []) == ["brand-logo.png"]
    assert sorted(p.name for p in (out / "images").iterdir()) == ["brand-logo.png"]
    assert "Dark-background logo" not in site_generator._brand_images_block(tmp_path)


def test_saving_a_logo_upload_keeps_the_dark_variant(tmp_path):
    """brand_assets_service.save removes brand-logo.* only, never brand-logo-dark.*."""
    _save_dark_logo(tmp_path)
    _save_brand(tmp_path, "logo", _png())
    names = sorted(p.name for p in (tmp_path / "brand_assets").iterdir())
    assert names == ["brand-logo-dark.png", "brand-logo.png"]
