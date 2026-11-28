"""Phase 2 T4.9: the new-site generator's brand image slots -- a text
wordmark when there's no logo file, a palette-gradient hero when there's no
hero file, styled section slots, and the data-rdw anchors a later swap
(T3.9) relies on. The redesign prompts are pinned in test_redesign_pins.py;
these tests check that none of this reaches them. No AI call is made:
_run_agent_loop is replaced by a fake that captures and stops."""

import json
from io import BytesIO
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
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
from app.ai.site_consistency import sync_site_chrome
from app.services import brand_assets_service

WORDMARK = "Render a text wordmark"
LOGO_SYMBOL = "symbol only"
GRADIENT = "there is no hero image"
HERO_FILE = "use the uploaded hero image"


def _image(fmt: str) -> bytes:
    out = BytesIO()
    Image.new("RGB", (64, 32), (200, 30, 30)).save(out, fmt)
    return out.getvalue()


def _save_brand(root: Path, role: str) -> None:
    data = _image("PNG" if role == "logo" else "JPEG")
    image = brand_assets_service.process_image_bytes(data, role, max_bytes=5 * 1024 * 1024, max_side=1024)
    brand_assets_service.save(root, image)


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


def _make_project(tmp_path: Path, kind: str | None, logo: bool, hero: bool, pages: int = 1) -> Path:
    root = tmp_path / "project"
    (root / "blueprint").mkdir(parents=True)
    slugs = ["", "about", "contact"][:pages]
    blueprint = BlueprintDocument(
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
    (root / "blueprint" / "blueprint.json").write_text(json.dumps(blueprint.model_dump(mode="json")), encoding="utf-8")
    (root / "blueprint" / "design.md").write_text(render_design_md_compat(blueprint), encoding="utf-8")
    metadata = {"source_url": None, "pages": [], "assets": []}
    if kind is not None:
        metadata["kind"] = kind
    (root / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    if logo:
        _save_brand(root, "logo")
    if hero:
        _save_brand(root, "hero")
    if pages > 1:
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


# --- the anchor contract --------------------------------------------------------


def test_anchor_values():
    assert site_generator.RDW_ATTR == "data-rdw"
    assert site_generator.RDW_LOGO == "logo"
    assert site_generator.RDW_HERO == "hero"
    assert site_generator.NEW_SITE_SECTION_SLOTS == 3
    assert [site_generator.rdw_section_anchor(n) for n in (1, 2, 3)] == ["section-1", "section-2", "section-3"]


def test_preview_block_names_every_anchor(tmp_path):
    for logo in (False, True):
        for hero in (False, True):
            root = tmp_path / f"{logo}-{hero}"
            root.mkdir()
            if logo:
                _save_brand(root, "logo")
            if hero:
                _save_brand(root, "hero")
            block = site_generator._new_site_slots_block(root)
            assert block.startswith(site_generator._SLOTS_INTRO)
            for value in ("logo", "hero", "section-1", "section-2", "section-3"):
                assert f'data-rdw="{value}"' in block
            assert "section-4" not in block
            assert "aspect-ratio" in block and "no placeholder image services" in block


def test_wordmark_wording_only_when_logo_file_missing(tmp_path):
    without = site_generator._new_site_slots_block(tmp_path)
    assert WORDMARK in without and "heading font" in without
    assert LOGO_SYMBOL not in without
    assert "The <a> or <span> that holds the wordmark text carries" in without

    _save_brand(tmp_path, "logo")
    with_logo = site_generator._new_site_slots_block(tmp_path)
    assert WORDMARK not in with_logo
    assert LOGO_SYMBOL in with_logo and "business name as HTML text" in with_logo
    assert 'Put data-rdw="logo" on every logo <img>' in with_logo


def test_gradient_wording_only_when_hero_file_missing(tmp_path):
    without = site_generator._new_site_slots_block(tmp_path)
    assert GRADIENT in without and "gradient or colour-block background" in without
    assert "primary, secondary and accent" in without
    assert HERO_FILE not in without

    _save_brand(tmp_path, "hero")
    with_hero = site_generator._new_site_slots_block(tmp_path)
    assert GRADIENT not in with_hero
    assert HERO_FILE in with_hero
    assert 'put data-rdw="hero" on that <img>' in with_hero
    assert 'put data-rdw="hero" on the hero <section> that carries the background' in with_hero


def test_full_site_block_keeps_logo_anchor_and_adds_no_hero_or_sections(tmp_path):
    block = site_generator._new_site_slots_block(tmp_path, full_site=True)
    assert WORDMARK in block
    assert 'data-rdw="logo"' in block
    assert site_generator._FULL_SITE_NO_NEW_SLOTS_LINE in block
    assert GRADIENT not in block and HERO_FILE not in block
    assert site_generator._SECTION_SLOTS_LINE not in block

    _save_brand(tmp_path, "logo")
    _save_brand(tmp_path, "hero")
    block = site_generator._new_site_slots_block(tmp_path, full_site=True)
    assert LOGO_SYMBOL in block and WORDMARK not in block
    assert HERO_FILE not in block


def test_redesign_constants_never_mention_anchors():
    for text in (site_generator.TECH_CONSTRAINTS, site_generator.FULL_SITE_TECH_CONSTRAINTS):
        assert "data-rdw" not in text
        assert WORDMARK not in text and GRADIENT not in text


# --- generate_site / generate_full_site --------------------------------------------


@pytest.mark.parametrize(("logo", "hero"), [(False, False), (True, True), (True, False), (False, True)])
def test_generate_site_new_site_system_prompt_picks_wording_by_files(tmp_path, monkeypatch, logo, hero):
    root = _make_project(tmp_path, "new", logo=logo, hero=hero)
    captured = _capture(monkeypatch)
    template = _template()
    with pytest.raises(_Stop):
        site_generator.generate_site(root, "pro", template_override=template.name, generation_model="test/model")
    system = captured[0]["system"]
    assert system == (
        template.read_text(encoding="utf-8")
        + site_generator.TECH_CONSTRAINTS_NEW_SITE
        + site_generator._new_site_slots_block(root)
    )
    assert (WORDMARK in system) is (not logo)
    assert (LOGO_SYMBOL in system) is logo
    assert (GRADIENT in system) is (not hero)
    assert (HERO_FILE in system) is hero
    assert 'data-rdw="section-1"' in system


@pytest.mark.parametrize("kind", [None, "redesign"])
@pytest.mark.parametrize("with_files", [False, True])
def test_generate_site_redesign_has_no_anchor_wording(tmp_path, monkeypatch, kind, with_files):
    root = _make_project(tmp_path, kind, logo=with_files, hero=with_files)
    captured = _capture(monkeypatch)
    template = _template()
    with pytest.raises(_Stop):
        site_generator.generate_site(root, "pro", template_override=template.name, generation_model="test/model")
    assert captured[0]["system"] == template.read_text(encoding="utf-8") + site_generator.TECH_CONSTRAINTS
    assert "data-rdw" not in captured[0]["system"] and "data-rdw" not in captured[0]["user"]


@pytest.mark.parametrize("kind", ["new", None])
def test_generate_full_site_anchor_wording_only_for_new_sites(tmp_path, monkeypatch, kind):
    root = _make_project(tmp_path, kind, logo=False, hero=False, pages=3)
    captured = _capture(monkeypatch)
    template = _template()
    with pytest.raises(_Stop):
        site_generator.generate_full_site(root, "pro", template_override=template.name, generation_model="test/model")
    system = captured[0]["system"]
    if kind == "new":
        assert system.endswith(site_generator._new_site_slots_block(root, full_site=True))
        assert WORDMARK in system and site_generator._FULL_SITE_NO_NEW_SLOTS_LINE in system
    else:
        assert system == template.read_text(encoding="utf-8") + site_generator.FULL_SITE_TECH_CONSTRAINTS
        assert "data-rdw" not in system


# --- the full-site chrome sync keeps the anchors ------------------------------------


def test_sync_site_chrome_keeps_data_rdw_logo(tmp_path):
    (tmp_path / "index.html").write_text(
        "<!DOCTYPE html><html><head></head><body>"
        '<header><a href="index.html" class="brand" data-rdw="logo">Acme Bakery</a></header>'
        '<main><section data-rdw="hero"></section></main>'
        '<footer><img src="images/brand-logo.png" alt="Acme" data-rdw="logo"></footer>'
        "</body></html>",
        encoding="utf-8",
    )
    (tmp_path / "about.html").write_text(
        "<!DOCTYPE html><html><head></head><body><header><a href=\"index.html\">Acme</a></header>"
        "<main><h1>About</h1></main><footer><p>old</p></footer></body></html>",
        encoding="utf-8",
    )
    assert sync_site_chrome(tmp_path)
    soup = BeautifulSoup((tmp_path / "about.html").read_text(encoding="utf-8"), "lxml")
    logos = soup.find_all(attrs={"data-rdw": "logo"})
    assert [tag.name for tag in logos] == ["a", "img"]
    assert soup.find(attrs={"data-rdw": "hero"}) is None
