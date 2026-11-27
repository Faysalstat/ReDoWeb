"""T5.4: new-site placeholders never count as facts in the SEO pass --
blueprint_facts skips them, finalize_seo strips them from JSON-LD and
unlinks tel:/mailto: links to them, leaked design.md markers are reported,
and the agent's first message gets a note only when placeholders exist."""

import json
from pathlib import Path

from bs4 import BeautifulSoup

from app.ai import seo_agent
from app.ai.blueprint_legacy_compat import EMPTY_BOX_MARKER, PLACEHOLDER_CONTACT_MARKER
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
from app.ai.brief_blueprint import PLACEHOLDER_CONTACT
from app.ai.seo_postprocess import (
    blueprint_facts,
    blueprint_has_placeholders,
    finalize_seo,
    placeholder_contact_values,
)

ORIGIN = "https://newsite.example"
FAKE_PHONE = PLACEHOLDER_CONTACT["phone"]
FAKE_EMAIL = PLACEHOLDER_CONTACT["email"]
FAKE_ADDRESS = PLACEHOLDER_CONTACT["address"]
REAL_PHONE = "(512) 555-0199"


def _meta() -> MetaBlock:
    return MetaBlock(
        site_name="New Bakery",
        colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
        fonts=Fonts(heading="Inter", body="Inter"),
    )


def _new_site_blueprint(real_phone: bool = False, boxes: bool = False) -> BlueprintDocument:
    fields = ["email", "address", "hours"] if real_phone else ["phone", "email", "address", "hours"]
    contact = ContactSection(
        phone=REAL_PHONE if real_phone else FAKE_PHONE,
        email=FAKE_EMAIL,
        address=FAKE_ADDRESS,
        hours=PLACEHOLDER_CONTACT["hours"],
        placeholder_fields=fields,
    )
    pages = [PageBlueprint(page_url=f"{ORIGIN}/", sections=PageSections(hero=HeroSection(headline="Bread"), contact=contact))]
    if boxes:
        pages.append(
            PageBlueprint(
                page_url=f"{ORIGIN}/reviews",
                sections=PageSections(
                    testimonials=[TestimonialItem(quote="", placeholder=True, label="Add a review")],
                    pricing=[PricingPlan(plan="", placeholder=True, label="Add a plan")],
                    team=[TeamMember(name="", placeholder=True, label="Add a person")],
                ),
            )
        )
    return BlueprintDocument(meta=_meta(), pages=pages)


def _redesign_blueprint() -> BlueprintDocument:
    contact = ContactSection(phone=REAL_PHONE, email="hi@acme.example")
    return BlueprintDocument(meta=_meta(), pages=[PageBlueprint(page_url=f"{ORIGIN}/", sections=PageSections(contact=contact))])


def _write_page(out: Path, jsonld: dict | None = None, body: str = "<h1>Bread</h1>") -> Path:
    out.mkdir(exist_ok=True)
    script = f'<script type="application/ld+json">{json.dumps(jsonld)}</script>' if jsonld else ""
    (out / "index.html").write_text(
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>New Bakery</title>{script}</head>'
        f"<body>{body}</body></html>",
        encoding="utf-8",
    )
    return out


def _soup(out: Path) -> BeautifulSoup:
    return BeautifulSoup((out / "index.html").read_text(encoding="utf-8"), "html.parser")


def _jsonld(out: Path) -> dict:
    (script,) = _soup(out).find_all("script", attrs={"type": "application/ld+json"})
    return json.loads(script.string)


# --- blueprint_facts ---------------------------------------------------------


def test_blueprint_facts_excludes_placeholder_contact_values():
    facts = blueprint_facts(_new_site_blueprint())
    assert facts["phones"] == set()
    assert facts["emails"] == set()
    assert facts["address_text"] == ""


def test_blueprint_facts_keeps_real_phone_next_to_placeholder_email():
    facts = blueprint_facts(_new_site_blueprint(real_phone=True))
    assert facts["phones"] == {"5125550199"}
    assert facts["emails"] == set()


def test_blueprint_facts_placeholder_boxes_are_not_content():
    facts = blueprint_facts(_new_site_blueprint(boxes=True))
    assert facts["testimonials"] is False
    assert facts["pricing"] is False


def test_placeholder_helpers():
    assert placeholder_contact_values(_new_site_blueprint()) == {"phones": {"15550000000"}, "emails": {FAKE_EMAIL}}
    assert placeholder_contact_values(_new_site_blueprint(real_phone=True))["phones"] == set()
    assert blueprint_has_placeholders(_new_site_blueprint())
    assert not blueprint_has_placeholders(_redesign_blueprint())
    boxes_only = _new_site_blueprint(boxes=True)
    boxes_only.pages[0].sections.contact = ContactSection()
    assert blueprint_has_placeholders(boxes_only)


# --- finalize_seo: JSON-LD ------------------------------------------------------


def test_finalize_seo_strips_placeholder_contact_from_jsonld(tmp_path):
    jsonld = {
        "@context": "https://schema.org",
        "@type": "Bakery",
        "name": "New Bakery",
        "telephone": FAKE_PHONE,
        "email": FAKE_EMAIL,
        "address": FAKE_ADDRESS,
    }
    out = _write_page(tmp_path / "seo", jsonld)
    report = finalize_seo(out, _new_site_blueprint(), ORIGIN)
    assert _jsonld(out) == {"@context": "https://schema.org", "@type": "Bakery", "name": "New Bakery"}
    assert report["jsonld_fields_removed"] == [
        "index.html: $.telephone (not in the source site's contact details)",
        "index.html: $.email (not in the source site's contact details)",
        "index.html: $.address (not in the source site's contact details)",
    ]


def test_finalize_seo_keeps_real_phone_strips_placeholder_email(tmp_path):
    jsonld = {"@type": "Bakery", "telephone": "+1 512-555-0199", "email": FAKE_EMAIL}
    out = _write_page(tmp_path / "seo", jsonld)
    report = finalize_seo(out, _new_site_blueprint(real_phone=True), ORIGIN)
    assert _jsonld(out) == {"@type": "Bakery", "telephone": "+1 512-555-0199"}
    assert report["jsonld_fields_removed"] == ["index.html: $.email (not in the source site's contact details)"]


def test_finalize_seo_placeholder_boxes_do_not_allow_ratings_or_offers(tmp_path):
    jsonld = {
        "@type": "Bakery",
        "aggregateRating": {"@type": "AggregateRating", "ratingValue": "5"},
        "review": [{"@type": "Review", "reviewBody": "Great"}],
        "offers": {"@type": "Offer", "price": "10"},
        "priceRange": "$$",
    }
    out = _write_page(tmp_path / "seo", jsonld)
    report = finalize_seo(out, _new_site_blueprint(boxes=True), ORIGIN)
    assert _jsonld(out) == {"@type": "Bakery"}
    assert len(report["jsonld_fields_removed"]) == 4


# --- finalize_seo: tel:/mailto: links ------------------------------------------------


def test_finalize_seo_unlinks_placeholder_contact_links(tmp_path):
    body = (
        f'<p><a href="tel:+15550000000">{FAKE_PHONE}</a></p>'
        f'<p><a href="mailto:{FAKE_EMAIL.upper()}?subject=Hi"><span>{FAKE_EMAIL}</span></a></p>'
        '<p><a href="about.html">About</a></p>'
    )
    out = _write_page(tmp_path / "seo", body=body)
    report = finalize_seo(out, _new_site_blueprint(), ORIGIN)
    soup = _soup(out)
    assert soup.find("a", href=lambda h: h and h.startswith(("tel:", "mailto:"))) is None
    text = soup.get_text()
    assert FAKE_PHONE in text and FAKE_EMAIL in text  # visible sample text kept
    assert soup.find("span", string=FAKE_EMAIL) is not None
    assert soup.find("a", href="about.html") is not None
    assert report["placeholder_links_removed"] == [
        "index.html: tel:+15550000000",
        f"index.html: mailto:{FAKE_EMAIL.upper()}?subject=Hi",
    ]


def test_finalize_seo_keeps_real_tel_link(tmp_path):
    body = f'<a href="tel:5125550199">{REAL_PHONE}</a><a href="mailto:{FAKE_EMAIL}">{FAKE_EMAIL}</a>'
    out = _write_page(tmp_path / "seo", body=body)
    report = finalize_seo(out, _new_site_blueprint(real_phone=True), ORIGIN)
    soup = _soup(out)
    assert soup.find("a", href="tel:5125550199") is not None
    assert soup.find("a", href=f"mailto:{FAKE_EMAIL}") is None
    assert report["placeholder_links_removed"] == [f"index.html: mailto:{FAKE_EMAIL}"]


def test_finalize_seo_placeholder_pass_is_idempotent(tmp_path):
    out = _write_page(tmp_path / "seo", body=f'<a href="mailto:{FAKE_EMAIL}">{FAKE_EMAIL}</a>')
    finalize_seo(out, _new_site_blueprint(), ORIGIN)
    first = (out / "index.html").read_text(encoding="utf-8")
    report = finalize_seo(out, _new_site_blueprint(), ORIGIN)
    assert report["placeholder_links_removed"] == []
    assert (out / "index.html").read_text(encoding="utf-8") == first


# --- finalize_seo: marker lint ----------------------------------------------------------


def test_finalize_seo_warns_on_leaked_design_md_markers(tmp_path):
    body = f"<p>Email ({PLACEHOLDER_CONTACT_MARKER}): {FAKE_EMAIL}</p><h3>Reviews ({EMPTY_BOX_MARKER} -- render one box)</h3>"
    out = _write_page(tmp_path / "seo", body=body)
    report = finalize_seo(out, _new_site_blueprint(), ORIGIN)
    assert report["placeholder_marker_warnings"] == [
        'index.html: design.md marker "PLACEHOLDER --" left in the page',
        'index.html: design.md marker "EMPTY BOX --" left in the page',
    ]
    assert PLACEHOLDER_CONTACT_MARKER in (out / "index.html").read_text(encoding="utf-8")  # text not rewritten


def test_finalize_seo_clean_new_site_page_has_no_marker_warnings(tmp_path):
    out = _write_page(tmp_path / "seo", body=f"<p>{FAKE_EMAIL}</p>")
    report = finalize_seo(out, _new_site_blueprint(), ORIGIN)
    assert report["placeholder_marker_warnings"] == []
    assert report["placeholder_links_removed"] == []


def test_finalize_seo_redesign_report_has_no_placeholder_keys(tmp_path):
    body = '<a href="tel:5125550199">call</a><p>PLACEHOLDER -- x</p>'
    out = _write_page(tmp_path / "seo", body=body)
    report = finalize_seo(out, _redesign_blueprint(), ORIGIN)
    assert "placeholder_links_removed" not in report
    assert "placeholder_marker_warnings" not in report
    assert _soup(out).find("a", href="tel:5125550199") is not None


# --- SEO agent first message --------------------------------------------------------------


def _audit() -> dict:
    page = {"heading_retag_safe": True}
    return {"pages": {"index.html": page}, "issues": {"index.html": []}, "duplicate_titles": [], "duplicate_descriptions": []}


def test_agent_first_message_note_only_with_placeholders():
    redesign = seo_agent._build_user_message(_redesign_blueprint(), ORIGIN, _audit())
    new_site = seo_agent._build_user_message(_new_site_blueprint(), ORIGIN, _audit())
    assert seo_agent.PLACEHOLDER_NOTE not in redesign
    assert redesign.endswith("\n\nFix every page now.")
    assert new_site.endswith("\n\n" + seo_agent.PLACEHOLDER_NOTE + "\n\nFix every page now.")
