"""brief_blueprint.py: the deterministic wizard brief -> BlueprintDocument
mapping (PRD-phase2 FR-P2-11/12/14) and the new-site metadata.json stub.
Pure functions only -- no DB, no network, no AI."""

import json

import pytest
from PIL import Image

from app.ai import brief_blueprint, font_library, site_generator
from app.ai.blueprint_schema import BlueprintDocument
from app.ai.brief_blueprint import (
    PLACEHOLDER_CONTACT,
    PLACEHOLDER_DOMAIN,
    PLACEHOLDER_LABELS,
    STYLE_CARDS,
    build_metadata_stub,
    build_scraped_document,
)
from app.schemas.draft import NewSiteAnswers

LOGO = "brand_assets/brand-logo.png"
HERO = "brand_assets/brand-hero.jpg"


def _answers(**overrides) -> NewSiteAnswers:
    data = {
        "business_name": "Bloom Bakery",
        "industry": "restaurant_cafe",
        "description": "Fresh sourdough and pastries baked every morning.",
        "audience": "Families in Riverside",
        "goal": "visit",
        "cta_text": "Find us",
        "services": [
            {"title": "Sourdough", "description": "Slow-fermented loaves."},
            {"title": "Pastries"},
        ],
        "pages": ["home", "contact", "about", "services", "faq"],
        "custom_page": "Our Story",
        "style_card": "elegant",
        "contact": {
            "phone": "+44 20 7946 0000",
            "email": "hi@bloom.test",
            "social_links": ["https://www.instagram.com/bloom", "https://bloom.blog/"],
        },
    }
    data.update(overrides)
    return NewSiteAnswers(**data)


def _build(answers=None, **kwargs) -> BlueprintDocument:
    params = {"logo_path": LOGO, "hero_path": HERO, "section_images": [], "domain": "bloom.test"}
    params.update(kwargs)
    return build_scraped_document(answers or _answers(), **params)


# --- pages, URLs, navigation ------------------------------------------------


def test_pages_home_first_in_fixed_order_with_custom_before_contact():
    doc = _build()
    assert [p.page_url for p in doc.pages] == [
        "https://bloom.test/",
        "https://bloom.test/about",
        "https://bloom.test/services",
        "https://bloom.test/faq",
        "https://bloom.test/our-story",
        "https://bloom.test/contact",
    ]
    assert [(n.label, n.href) for n in doc.navigation] == [
        ("Home", "/"),
        ("About", "/about"),
        ("Services", "/services"),
        ("FAQ", "/faq"),
        ("Our Story", "/our-story"),
        ("Contact", "/contact"),
    ]


def test_no_domain_uses_example_invalid():
    doc = _build(domain=None)
    assert doc.pages[0].page_url == f"https://{PLACEHOLDER_DOMAIN}/"
    assert all(p.page_url.startswith(f"https://{PLACEHOLDER_DOMAIN}/") for p in doc.pages)


def test_home_only_when_nothing_ticked():
    doc = _build(_answers(pages=None, custom_page=None))
    assert [p.page_url for p in doc.pages] == ["https://bloom.test/"]
    assert [n.href for n in doc.navigation] == ["/"]


def test_every_ticked_page_is_present():
    every = ["about", "services", "contact", "faq", "gallery", "pricing", "team", "testimonials"]
    doc = _build(_answers(pages=every, custom_page=None))
    assert len(doc.pages) == 1 + len(every)


def test_full_site_filenames_slug_cleanly():
    doc = _build()
    names = site_generator._page_output_filenames([p.page_url for p in doc.pages])
    assert names == ["index.html", "about.html", "services.html", "faq.html", "our-story.html", "contact.html"]


@pytest.mark.parametrize(
    "custom, slug",
    [("About", "about-2"), ("Index", "index-2"), ("!!!", "page"), ("Café & Bar", "caf-bar")],
)
def test_custom_page_slug_never_collides_or_hits_reserved(custom, slug):
    doc = _build(_answers(pages=["about"], custom_page=custom))
    custom_page = doc.pages[-1]
    assert custom_page.page_url == f"https://bloom.test/{slug}"
    assert custom_page.sections.additional_sections[0].key == slug
    assert custom_page.sections.additional_sections[0].title == custom.strip()
    names = site_generator._page_output_filenames([p.page_url for p in doc.pages])
    assert len(set(names)) == len(names)
    assert names[-1] == f"{slug}.html"


# --- sections ---------------------------------------------------------------


def test_home_sections_seeded_from_brief():
    doc = _build()
    home = doc.pages[0].sections
    assert home.hero.headline == "Bloom Bakery"
    assert home.hero.subheadline == "Fresh sourdough and pastries baked every morning."
    assert home.hero.cta_text == "Find us"
    assert home.hero.cta_href == "/contact"
    assert home.hero.background_image == HERO
    assert [(s.title, s.description) for s in home.services_features] == [
        ("Sourdough", "Slow-fermented loaves."),
        ("Pastries", ""),
    ]
    assert "Fresh sourdough" in home.about.body and "Families in Riverside" in home.about.body
    assert home.cta_section.cta_text == "Find us"
    assert home.cta_section.heading
    assert home.contact.phone == "+44 20 7946 0000"
    assert [(s.platform, s.url) for s in home.footer.social_links] == [
        ("instagram", "https://www.instagram.com/bloom"),
        ("bloom", "https://bloom.blog/"),
    ]


def test_cta_text_defaults_from_goal_and_call_goal_uses_phone():
    doc = _build(_answers(goal="call", cta_text=None, pages=None))
    hero = doc.pages[0].sections.hero
    assert hero.cta_text == brief_blueprint.GOAL_CTA_TEXT["call"]
    assert hero.cta_href == "tel:+442079460000"


def test_other_pages_get_their_own_sections_and_no_invented_content():
    doc = _build(_answers(pages=["about", "services", "contact", "faq", "pricing", "team", "testimonials"]))
    by_url = {p.page_url.rsplit("/", 1)[1]: p.sections for p in doc.pages}
    assert by_url["about"].about.body.startswith("Fresh sourdough")
    assert [s.title for s in by_url["services"].services_features] == ["Sourdough", "Pastries"]
    assert by_url["contact"].contact.email == "hi@bloom.test"
    # Blank address -> the obvious fake, flagged (T5.2), never a real-looking one.
    assert by_url["contact"].contact.address == PLACEHOLDER_CONTACT["address"]
    assert "address" in by_url["contact"].contact.placeholder_fields
    assert by_url["faq"].faq == []
    for sections in by_url.values():
        assert sections.stats_social_proof == [] and sections.credentials_awards == []
        assert sections.blog_news == []


# --- placeholders (T5.2, FR-P2-15/16/17) ------------------------------------


def test_placeholder_values_are_exactly_the_prd_strings():
    assert PLACEHOLDER_CONTACT == {
        "address": "123 Your Street, Your City",
        "email": "hello@yourbusiness.com",
        "phone": "+1 (555) 000-0000",
        "hours": "Mon–Fri 9:00–17:00",
    }
    assert PLACEHOLDER_LABELS == {
        "testimonials": "Add your first testimonial here",
        "pricing": "Add your plans and prices here",
        "team": "Add a team member here",
    }
    # Never a realistic-looking number: the 555 fiction prefix and all zeros.
    assert "555" in PLACEHOLDER_CONTACT["phone"] and "000-0000" in PLACEHOLDER_CONTACT["phone"]


@pytest.mark.parametrize("contact", [None, {"social_links": ["https://www.instagram.com/bloom"]}])
def test_contact_later_fakes_all_four_fields_and_lists_them(contact):
    doc = _build(_answers(contact=contact, contact_later=True, pages=["contact"], custom_page=None))
    assert len(doc.pages) == 2  # home + contact: the two pages with a contact block
    for page in doc.pages:
        block = page.sections.contact
        assert block.model_dump() == {
            **PLACEHOLDER_CONTACT,
            "map": None,
            "placeholder_fields": ["address", "email", "phone", "hours"],
        }


def test_blank_contact_without_later_is_also_faked():
    doc = _build(_answers(contact=None, contact_later=None))
    assert doc.pages[0].sections.contact.placeholder_fields == ["address", "email", "phone", "hours"]


def test_partial_contact_fakes_only_the_blanks_and_keeps_user_values():
    doc = _build(_answers(pages=["contact"], custom_page=None, contact_later=True))
    for page in doc.pages:  # home + contact
        block = page.sections.contact
        assert block.phone == "+44 20 7946 0000"
        assert block.email == "hi@bloom.test"
        assert block.address == PLACEHOLDER_CONTACT["address"]
        assert block.hours == PLACEHOLDER_CONTACT["hours"]
        assert block.placeholder_fields == ["address", "hours"]
        assert block.map is None


def test_fully_given_contact_has_no_placeholders():
    contact = {"phone": "020 1234", "email": "a@b.test", "address": "1 Mill Lane", "hours": "Daily 8-4"}
    block = _build(_answers(contact=contact)).pages[0].sections.contact
    assert block.placeholder_fields == []
    assert "placeholder_fields" not in block.model_dump()  # omitted when default (T5.1)
    assert (block.phone, block.email, block.address, block.hours) == ("020 1234", "a@b.test", "1 Mill Lane", "Daily 8-4")


def test_social_links_are_never_invented():
    doc = _build(_answers(contact=None, contact_later=True))
    assert doc.pages[0].sections.footer.social_links == []


@pytest.mark.parametrize(
    "goal, pages, expected",
    [
        ("call", ["contact"], "/contact"),
        ("call", None, ""),
        ("contact", None, ""),
        ("book", ["contact"], "/contact"),
    ],
)
def test_cta_never_points_at_a_placeholder(goal, pages, expected):
    doc = _build(_answers(goal=goal, pages=pages, custom_page=None, contact=None, contact_later=True))
    home = doc.pages[0].sections
    for href in (home.hero.cta_href, home.cta_section.cta_href):
        assert href == expected
        assert "555" not in href and "yourbusiness" not in href


def test_call_goal_with_placeholder_phone_falls_back_to_user_email():
    doc = _build(_answers(goal="call", pages=None, custom_page=None, contact={"email": "hi@bloom.test"}))
    home = doc.pages[0].sections
    assert home.contact.phone == PLACEHOLDER_CONTACT["phone"]
    assert home.hero.cta_href == "mailto:hi@bloom.test"


def test_ticked_testimonials_pricing_team_get_one_empty_box_each():
    doc = _build(_answers(pages=["pricing", "team", "testimonials"], custom_page=None))
    by_url = {p.page_url.rsplit("/", 1)[1]: p.sections for p in doc.pages}
    (testimonial,) = by_url["testimonials"].testimonials
    assert testimonial.placeholder and testimonial.label == PLACEHOLDER_LABELS["testimonials"]
    assert (testimonial.quote, testimonial.author, testimonial.role) == ("", "", "")
    (plan,) = by_url["pricing"].pricing
    assert plan.placeholder and plan.label == PLACEHOLDER_LABELS["pricing"]
    assert (plan.plan, plan.price, plan.features) == ("", "", [])
    (member,) = by_url["team"].team
    assert member.placeholder and member.label == PLACEHOLDER_LABELS["team"]
    assert (member.name, member.role, member.bio, member.photo) == ("", "", "", None)
    # Each box only on its own page -- never on home or another page.
    for slug, sections in by_url.items():
        assert len(sections.testimonials) == (slug == "testimonials")
        assert len(sections.pricing) == (slug == "pricing")
        assert len(sections.team) == (slug == "team")


def test_unticked_pages_get_no_placeholder_items():
    doc = _build()  # default pages: no pricing/team/testimonials
    for page in doc.pages:
        assert page.sections.testimonials == [] and page.sections.pricing == [] and page.sections.team == []


def test_document_with_placeholders_round_trips_through_json():
    doc = _build(_answers(pages=["contact", "pricing", "team", "testimonials"], contact=None, contact_later=True))
    again = BlueprintDocument.model_validate_json(doc.model_dump_json())
    assert again == doc
    dumped = json.loads(doc.model_dump_json())
    pricing_page = next(p for p in dumped["pages"] if p["page_url"].endswith("/pricing"))
    assert pricing_page["sections"]["pricing"] == [
        {"plan": "", "price": "", "features": [], "placeholder": True, "label": PLACEHOLDER_LABELS["pricing"]}
    ]


def test_section_images_matched_to_services_then_about_then_gallery():
    images = [
        {"path": "snapshot/image/section-1.png", "alt": "Loaves on a rack", "subject": "Sourdough"},
        {"path": "snapshot/image/section-2.png", "alt": "Bakery counter", "subject": "Our bakery"},
    ]
    doc = _build(_answers(pages=["about", "gallery"]), section_images=images)
    home = doc.pages[0].sections
    assert home.services_features[0].icon_image == "snapshot/image/section-1.png"
    assert home.services_features[1].icon_image is None
    assert home.about.image == "snapshot/image/section-2.png"
    gallery = doc.pages[2].sections.gallery_portfolio
    assert [(g.image, g.caption) for g in gallery] == [
        ("snapshot/image/section-1.png", "Loaves on a rack"),
        ("snapshot/image/section-2.png", "Bakery counter"),
    ]
    assert {i.path for i in doc.pages[0].all_images} == {HERO, *(img["path"] for img in images)}


@pytest.mark.parametrize("bad", ["/etc/passwd", "../other/brand-logo.png", "https://evil.test/x.png", "C:/x.png"])
def test_image_paths_must_be_project_relative(bad):
    with pytest.raises(ValueError):
        _build(hero_path=bad)


# --- meta: colors, fonts, tone, category -------------------------------------


def test_user_colors_win_and_open_roles_keep_the_card_palette(tmp_path):
    _write_logo(tmp_path, (20, 160, 60))
    doc = _build(_answers(colors=["#aa0000", "#00BB00"]), project_root=tmp_path)
    palette = STYLE_CARDS["elegant"]["palette"]
    assert doc.meta.colors.model_dump() == {"primary": "#AA0000", "secondary": "#00BB00", "accent": palette["accent"]}


def _write_logo(root, rgb):
    (root / "brand_assets").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 40), rgb).save(root / LOGO, "PNG")


def test_logo_colors_used_when_no_user_colors(tmp_path):
    _write_logo(tmp_path, (20, 160, 60))
    doc = _build(project_root=tmp_path)
    assert doc.meta.colors.primary.lower() == "#14a03c"


def test_style_palette_when_no_colors_and_no_usable_logo(tmp_path):
    expected = STYLE_CARDS["elegant"]["palette"]
    assert _build(project_root=None).meta.colors.model_dump() == expected
    assert _build(project_root=tmp_path).meta.colors.model_dump() == expected  # logo file missing
    _write_logo(tmp_path, (255, 255, 255))  # neutral only -> extraction gives nothing
    assert _build(project_root=tmp_path).meta.colors.model_dump() == expected


@pytest.mark.parametrize("card", sorted(STYLE_CARDS))
def test_style_cards_are_complete_and_fonts_are_valid(card):
    entry = STYLE_CARDS[card]
    assert set(entry["palette"]) == {"primary", "secondary", "accent"}
    for role in ("heading", "body"):
        name = entry["fonts"][role]
        assert font_library.normalize_font(name, fallback="__none__") == name
    assert entry["tone"] and entry["mood"] and entry["photo"]
    doc = _build(_answers(style_card=card))
    assert doc.meta.fonts.model_dump() == entry["fonts"]
    assert doc.meta.tone == entry["tone"]


def test_style_cards_cover_every_wizard_option():
    from typing import get_args

    from app.schemas.draft import StyleCard

    assert set(STYLE_CARDS) == set(get_args(StyleCard))


@pytest.mark.parametrize(
    "industry, category",
    [("restaurant_cafe", "business"), ("salon_beauty", "service"), ("photographer", "portfolio"), (None, "business")],
)
def test_site_category_from_industry(industry, category):
    assert _build(_answers(industry=industry)).meta.site_category == category


def test_meta_basics():
    meta = _build().meta
    assert meta.site_name == "Bloom Bakery"
    assert meta.tagline == "Fresh sourdough and pastries baked every morning."
    assert meta.logo == LOGO
    assert meta.favicon is None


def test_document_round_trips_through_json():
    doc = _build(section_images=[{"path": "snapshot/image/a.png", "alt": "A", "subject": "Sourdough"}])
    again = BlueprintDocument.model_validate_json(doc.model_dump_json())
    assert again == doc
    assert json.loads(again.model_dump_json()) == json.loads(doc.model_dump_json())


# --- metadata.json stub ------------------------------------------------------


def _stub(**kwargs):
    params = {
        "domain": "bloom.test",
        "page_count": 3,
        "section_assets": [{"storage_path": "snapshot/image/section-1.png"}],
    }
    params.update(kwargs)
    return build_metadata_stub("proj-1", _answers(), **params)


def test_metadata_stub_shape():
    stub = _stub()
    assert stub == {
        "project_id": "proj-1",
        "kind": "new",
        "source_url": "https://bloom.test/",
        "page_count": 3,
        "pages": [],
        "assets": [
            {
                "original_url": None,
                "asset_type": "image",
                "storage_path": "snapshot/image/section-1.png",
                "content_type": "image/png",
            }
        ],
    }
    assert _stub(domain=None)["source_url"] is None


def test_metadata_stub_has_every_key_the_readers_use():
    stub = _stub()
    # crawl_service's metadata keys (site_generator/blueprint_review/tasks_seo
    # read pages, assets, source_url) plus the new kind.
    assert {"project_id", "source_url", "page_count", "pages", "assets", "kind"} <= set(stub)
    for asset in stub["assets"]:
        # crawler/assets.py's asset keys (_copy_images reads asset_type +
        # storage_path; blueprint_extraction indexes original_url).
        assert set(asset) == {"original_url", "asset_type", "storage_path", "content_type"}
    assert site_generator.site_origin_from_url(stub["source_url"]) == "https://bloom.test"


def test_metadata_stub_assets_are_copied_by_the_generator(tmp_path):
    (tmp_path / "snapshot" / "image").mkdir(parents=True)
    Image.new("RGB", (8, 8), (10, 20, 200)).save(tmp_path / "snapshot/image/section-1.png", "PNG")
    out = tmp_path / "generated" / "pro"
    copied = site_generator._copy_images(tmp_path, out, _stub()["assets"])
    assert "section-1.png" in copied
    assert (out / "images" / "section-1.png").exists()


def test_metadata_stub_rejects_unsafe_asset_path():
    with pytest.raises(ValueError):
        _stub(section_assets=[{"storage_path": "../../etc/passwd"}])
