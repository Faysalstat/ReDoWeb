import json

import pytest
from pydantic import ValidationError

from app.ai.blueprint_schema import (
    BlueprintDocument,
    ColorPalette,
    ContactSection,
    Fonts,
    MetaBlock,
    PageBlueprint,
    PageSections,
    PricingPlan,
    TeamMember,
    TestimonialItem as Testimonial,
)

ALL_SECTION_KEYS = {
    "hero", "about", "services_features", "faq", "cta_section", "footer",
    "testimonials", "gallery_portfolio", "team", "pricing",
    "stats_social_proof", "credentials_awards", "contact", "blog_news",
    "additional_sections",
}


def test_fresh_page_sections_serializes_all_known_keys():
    dumped = PageSections().model_dump()
    assert set(dumped.keys()) == ALL_SECTION_KEYS


def _make_document() -> BlueprintDocument:
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Test Co",
            colors=ColorPalette(primary="#111111", secondary="#eeeeee", accent="#ff0000"),
            fonts=Fonts(heading="Inter", body="Inter"),
        ),
        pages=[PageBlueprint(page_url="https://example.com/")],
    )


def test_blueprint_document_round_trips_through_json():
    original = _make_document()
    dumped = original.model_dump(mode="json")
    restored = BlueprintDocument.model_validate(dumped)
    assert restored == original


def test_round_trip_preserves_all_section_keys_per_page():
    original = _make_document()
    dumped = original.model_dump(mode="json")
    page_sections_keys = set(dumped["pages"][0]["sections"].keys())
    assert page_sections_keys == ALL_SECTION_KEYS


# --- T5.1: optional placeholder fields ------------------------------------

# A pre-Phase-2 blueprint.json, written by hand in the exact shape the old
# schema dumped (every Optional section populated so the item models that
# gained fields are all exercised). No placeholder keys anywhere.
OLD_BLUEPRINT_JSON = {
    "meta": {
        "site_name": "Old Co",
        "tagline": "Since 1999",
        "logo": "assets/logo.png",
        "colors": {"primary": "#111111", "secondary": "#eeeeee", "accent": "#ff0000"},
        "fonts": {"heading": "Inter", "body": "Lora"},
        "tone": "friendly",
        "favicon": None,
        "site_category": "service",
    },
    "navigation": [{"label": "Home", "href": "/"}],
    "pages": [
        {
            "page_url": "https://old.example.com/",
            "sections": {
                "hero": {"headline": "Hi", "subheadline": "", "cta_text": "", "cta_href": "", "background_image": None},
                "about": {"heading": "", "body": "", "image": None},
                "services_features": [{"title": "Repairs", "description": "", "icon_image": None}],
                "faq": [{"question": "Q?", "answer": "A."}],
                "cta_section": {"heading": "", "body": "", "cta_text": "", "cta_href": ""},
                "footer": {"links": [], "social_links": [], "copyright_text": ""},
                "testimonials": [{"quote": "Great work", "author": "Ann", "role": "Owner"}],
                "gallery_portfolio": [{"image": "assets/g1.jpg", "caption": ""}],
                "team": [{"name": "Bob", "role": "Founder", "bio": "", "photo": None}],
                "pricing": [{"plan": "Basic", "price": "$10", "features": ["One"]}],
                "stats_social_proof": [{"number": "10", "label": "years"}],
                "credentials_awards": [{"name": "Award", "badge_image": None}],
                "contact": {"address": "1 Real St", "email": "a@old.example.com", "phone": "555-1234", "hours": "", "map": None},
                "blog_news": [{"title": "Post", "excerpt": "", "date": ""}],
                "additional_sections": [{"key": "extra", "title": "Extra", "body": "", "items": [], "images": []}],
            },
            "all_images": [{"path": "assets/logo.png", "alt": ""}],
        }
    ],
}


def test_old_blueprint_json_loads_and_dumps_unchanged():
    doc = BlueprintDocument.model_validate(OLD_BLUEPRINT_JSON)
    sections = doc.pages[0].sections
    assert sections.testimonials[0].placeholder is False
    assert sections.team[0].placeholder is False
    assert sections.pricing[0].placeholder is False
    assert sections.contact.placeholder_fields == []
    # No new keys leak into the dump of an old (placeholder-free) document,
    # so scraped.json / blueprint.json written by the pipeline stay
    # byte-identical to before the fields existed.
    assert doc.model_dump(mode="json") == OLD_BLUEPRINT_JSON
    assert json.dumps(doc.model_dump(mode="json"), indent=2) == json.dumps(OLD_BLUEPRINT_JSON, indent=2)
    assert doc.model_dump() == OLD_BLUEPRINT_JSON


def test_contact_placeholder_fields_validated_and_deduped():
    contact = ContactSection(phone="+1 (555) 000-0000", placeholder_fields=["phone", "email", "phone"])
    assert contact.placeholder_fields == ["phone", "email"]
    assert contact.model_dump()["placeholder_fields"] == ["phone", "email"]
    with pytest.raises(ValidationError):
        ContactSection(placeholder_fields=["fax"])


def test_placeholder_fields_round_trip_when_set():
    doc = BlueprintDocument.model_validate(OLD_BLUEPRINT_JSON)
    sections = doc.pages[0].sections
    sections.contact = ContactSection(email="hello@yourbusiness.com", placeholder_fields=["email"])
    sections.testimonials = [Testimonial(quote="", placeholder=True, label="Add your first testimonial here")]
    dumped = doc.model_dump(mode="json")
    dumped_sections = dumped["pages"][0]["sections"]
    assert dumped_sections["contact"]["placeholder_fields"] == ["email"]
    assert dumped_sections["testimonials"] == [
        {"quote": "", "author": "", "role": "", "placeholder": True, "label": "Add your first testimonial here"}
    ]
    assert BlueprintDocument.model_validate(dumped) == doc


@pytest.mark.parametrize(
    ("model", "empty_kwargs", "content_kwargs"),
    [
        (Testimonial, {"quote": ""}, {"quote": "Invented praise"}),
        (TeamMember, {"name": ""}, {"name": "Jane Doe"}),
        (PricingPlan, {"plan": ""}, {"plan": "", "price": "$99"}),
        (PricingPlan, {"plan": ""}, {"plan": "", "features": ["Invented"]}),
    ],
)
def test_placeholder_items_must_be_empty(model, empty_kwargs, content_kwargs):
    box = model(**empty_kwargs, placeholder=True, label="Add your own here")
    assert box.placeholder is True and box.label == "Add your own here"
    with pytest.raises(ValidationError):
        model(**content_kwargs, placeholder=True)
    # Non-placeholder items keep their old validation: content is fine,
    # and empty strings are still accepted as before.
    assert model(**content_kwargs).placeholder is False
    assert model(**empty_kwargs).placeholder is False


def test_placeholder_item_still_requires_its_old_required_key():
    with pytest.raises(ValidationError):
        Testimonial(placeholder=True)
