"""Phase 2 T4.2: Call B "from brief" variant (source_kind="new") and the
FAQ guard. The redesign side is pinned separately in test_redesign_pins.py.
No AI calls: vision_json_chat is replaced by fakes everywhere."""

import threading

import pytest

from app.ai import blueprint_review
from app.ai.blueprint_review import CONTENT_SYSTEM_PROMPT_FROM_BRIEF, enforce_faq_from_brief
from app.ai.blueprint_schema import (
    AboutSection,
    AdditionalSection,
    BlueprintDocument,
    ColorPalette,
    FaqItem,
    Fonts,
    HeroSection,
    MetaBlock,
    PageBlueprint,
    PageSections,
    ServiceItem,
)
from app.ai.errors import OpenRouterError

BRIEF = (
    "Business name: Bright Paws Grooming\n"
    "What we do: dog grooming and nail trims. We offer a free consultation for nervous dogs.\n"
    "Audience: dog owners in town\n"
    "Services: Full groom, Nail trim, Puppy bath\n"
    "Phone: 555-0100"
)


def _scraped() -> BlueprintDocument:
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Bright Paws Grooming",
            logo="brand_assets/brand-logo.png",
            colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
            fonts=Fonts(heading="Inter", body="Inter"),
        ),
        pages=[
            PageBlueprint(
                page_url="https://new-site.example.invalid/",
                sections=PageSections(
                    hero=HeroSection(
                        headline="Bright Paws Grooming",
                        subheadline="Dog grooming and nail trims",
                        background_image="brand_assets/brand-hero.jpg",
                    ),
                    about=AboutSection(body="Dog grooming and nail trims.", image="snapshot/image/about.jpg"),
                    services_features=[ServiceItem(title="Full groom", icon_image="snapshot/image/icon.png")],
                    additional_sections=[
                        AdditionalSection(key="our-promise", title="Our promise", body="Gentle care.", images=["snapshot/image/p.jpg"])
                    ],
                ),
            ),
            PageBlueprint(
                page_url="https://new-site.example.invalid/contact",
                sections=PageSections(hero=HeroSection(headline="Contact")),
            ),
        ],
    )


def _recording_fake(response: dict | None = None, error: Exception | None = None):
    calls = []
    lock = threading.Lock()

    def fake(system_prompt, user_text, image_paths, model=None):
        with lock:
            calls.append({"system": system_prompt, "user": user_text, "images": list(image_paths), "model": model})
        if error is not None and system_prompt == CONTENT_SYSTEM_PROMPT_FROM_BRIEF:
            raise error
        if system_prompt == CONTENT_SYSTEM_PROMPT_FROM_BRIEF and response is not None:
            return response, {"prompt_tokens": 10, "completion_tokens": 5}
        return {}, {}

    return fake, calls


# --- prompt selection ---------------------------------------------------------


def test_new_kind_sends_from_brief_prompt_on_content_call(tmp_path, monkeypatch):
    fake, calls = _recording_fake()
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)

    blueprint_review.review_blueprint(
        tmp_path, _scraped(), model="test/model", page_indices=[0], source_kind="new", brief_text=BRIEF
    )

    systems = [call["system"] for call in calls]
    # Call A (meta) unchanged; Call C sends nothing (no crawled HTML on disk).
    assert len(calls) == 2
    assert blueprint_review.META_REVIEW_SYSTEM_PROMPT in systems
    assert CONTENT_SYSTEM_PROMPT_FROM_BRIEF in systems
    assert blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT not in systems
    assert blueprint_review.GAP_CHECK_SYSTEM_PROMPT not in systems
    content = next(call for call in calls if call["system"] == CONTENT_SYSTEM_PROMPT_FROM_BRIEF)
    assert BRIEF.strip() in content["user"]
    assert content["images"] == []
    assert content["model"] == "test/model"


def test_from_brief_prompt_is_a_new_constant():
    assert CONTENT_SYSTEM_PROMPT_FROM_BRIEF != blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT
    # Same response shape as the redesign call, so the merge works unchanged.
    for key in ('"hero"', '"about"', '"services_features"', '"faq"', '"cta_section"', '"additional_sections"'):
        assert key in CONTENT_SYSTEM_PROMPT_FROM_BRIEF
    assert '"faq": []' in CONTENT_SYSTEM_PROMPT_FROM_BRIEF


def test_redesign_default_still_sends_redesign_prompt(tmp_path, monkeypatch):
    fake, calls = _recording_fake()
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)
    blueprint_review.review_blueprint(tmp_path, _scraped(), page_indices=[0], include_meta=False)
    assert [call["system"] for call in calls] == [blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT]


def test_redesign_ignores_brief_text(tmp_path, monkeypatch):
    fake, calls = _recording_fake()
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)
    blueprint_review.review_blueprint(
        tmp_path, _scraped(), page_indices=[0], include_meta=False, source_kind="redesign", brief_text=BRIEF
    )
    assert [call["system"] for call in calls] == [blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT]
    assert "Bright Paws Grooming\nWhat we do" not in calls[0]["user"]


@pytest.mark.parametrize("brief", [None, "", "   "])
def test_new_kind_requires_brief_text(tmp_path, monkeypatch, brief):
    fake, calls = _recording_fake()
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)
    with pytest.raises(ValueError):
        blueprint_review.review_blueprint(tmp_path, _scraped(), source_kind="new", brief_text=brief)
    assert calls == []


def test_unknown_source_kind_raises(tmp_path, monkeypatch):
    fake, calls = _recording_fake()
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)
    with pytest.raises(ValueError):
        blueprint_review.review_blueprint(tmp_path, _scraped(), source_kind="crawl", brief_text=BRIEF)
    assert calls == []


# --- FAQ guard ----------------------------------------------------------------


def test_faq_guard_drops_fabricated_delivery_claim():
    faq = [FaqItem(question="Do you deliver?", answer="Free delivery within 2 hours.")]
    assert enforce_faq_from_brief(faq, "We sell handmade candles.") == []


def test_faq_guard_keeps_free_consultation_backed_by_brief():
    faq = [FaqItem(question="Can I talk to you first?", answer="Yes, we offer free consultations.")]
    assert enforce_faq_from_brief(faq, "We give every new client a free consultation.") == faq


def test_faq_guard_allows_numbers_in_the_brief():
    faq = [FaqItem(question="Where are you?", answer="Visit us at 12 Main Street, phone 555-0100.")]
    assert enforce_faq_from_brief(faq, "Address: 12 Main Street. Phone 555-0100.") == faq
    # A number the brief does not have is still dropped.
    assert enforce_faq_from_brief(faq, "Address: 14 Main Street. Phone 555-0100.") == []


def test_faq_guard_numbers_ignore_separators():
    faq = [FaqItem(question="How many?", answer="Over 1000 happy dogs.")]
    assert enforce_faq_from_brief(faq, "We have groomed over 1,000 happy dogs.") == faq


@pytest.mark.parametrize(
    "answer",
    [
        "Prices start at $40.",
        "We give 10% off for first visits.",
        "We offer same-day appointments.",
        "Every groom is guaranteed.",
        "We are fully licensed and insured.",
        "We have been grooming for ten years.",
        "We are the best groomers in town.",
        "Established 2005.",
        "Full refund if you are unhappy.",
    ],
)
def test_faq_guard_drops_unsupported_claims(answer):
    faq = [FaqItem(question="Tell me more", answer=answer)]
    assert enforce_faq_from_brief(faq, BRIEF) == []


def test_faq_guard_keeps_plain_restatement_and_keeps_order():
    faq = [
        FaqItem(question="What services do you offer?", answer="Full groom, nail trim and puppy bath."),
        FaqItem(question="Is it free?", answer="Free delivery."),  # "free" is in BRIEF -> lexical keep
        FaqItem(question="How long?", answer="About 2 hours."),
        FaqItem(question="Who do you serve?", answer="Dog owners in town."),
    ]
    kept = enforce_faq_from_brief(faq, BRIEF)
    assert [item.question for item in kept] == ["What services do you offer?", "Is it free?", "Who do you serve?"]


def test_faq_guard_checks_the_question_too():
    faq = [FaqItem(question="Why are we #1?", answer="Because we care.")]
    assert enforce_faq_from_brief(faq, BRIEF) == []


def test_faq_guard_empty_stays_empty():
    assert enforce_faq_from_brief([], BRIEF) == []


def test_faq_guard_accepts_dicts():
    faq = [{"question": "Price?", "answer": "$40"}, {"question": "Services?", "answer": "Nail trim."}]
    assert enforce_faq_from_brief(faq, BRIEF) == [faq[1]]


# --- end to end through review_blueprint (adversarial fake) -------------------


ADVERSARIAL_RESPONSE = {
    "hero": {"headline": "Pampered pups", "background_image": "snapshot/image/fabricated.jpg"},
    "about": {"heading": "About", "body": "Gentle grooming.", "image": "snapshot/image/fake-about.jpg"},
    "services_features": [{"title": "Full groom", "description": "Bath and cut", "icon_image": "fake.png"}],
    "faq": [
        {"question": "Do you deliver?", "answer": "Free pickup within 2 hours, guaranteed."},
        {"question": "Can I ask questions first?", "answer": "Yes, book a free consultation."},
        {"question": "How long in business?", "answer": "Over 15 years."},
    ],
    "cta_section": {"heading": "Book now"},
    "additional_sections": [
        {"key": "our-promise", "title": "Our promise", "body": "Calm, gentle care.", "images": ["fake.jpg"]},
        {"key": "invented-awards", "title": "Awards", "body": "Best groomer 2024."},
    ],
    "testimonials": [{"quote": "Fabricated", "author": "Nobody"}],
    "contact": {"email": "fake@example.com"},
}


def test_new_kind_merge_still_refuses_invented_keys_and_image_edits(tmp_path, monkeypatch):
    fake, _calls = _recording_fake(response=ADVERSARIAL_RESPONSE)
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)
    scraped = _scraped()

    blueprint, usage = blueprint_review.review_blueprint(
        tmp_path, scraped, page_indices=[0], include_meta=False, source_kind="new", brief_text=BRIEF
    )

    sections = blueprint.pages[0].sections
    assert sections.hero.headline == "Pampered pups"
    assert sections.hero.background_image == "brand_assets/brand-hero.jpg"
    assert sections.about.image == "snapshot/image/about.jpg"
    assert sections.services_features[0].icon_image == "snapshot/image/icon.png"
    assert [s.key for s in sections.additional_sections] == ["our-promise"]
    assert sections.additional_sections[0].images == ["snapshot/image/p.jpg"]
    assert sections.testimonials == []
    assert sections.contact.email == ""
    # FAQ guard: only the item backed by the brief survives.
    assert [item.question for item in sections.faq] == ["Can I ask questions first?"]
    assert usage == {"prompt_tokens": 10, "completion_tokens": 5}


def test_new_kind_failed_call_keeps_draft_and_still_guards_faq(tmp_path, monkeypatch):
    fake, _calls = _recording_fake(error=OpenRouterError("boom"))
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)
    scraped = _scraped()
    scraped.pages[0].sections.faq = [
        FaqItem(question="Services?", answer="Nail trim."),
        FaqItem(question="Cost?", answer="$30."),
    ]

    blueprint, _usage = blueprint_review.review_blueprint(
        tmp_path, scraped, page_indices=[0], include_meta=False, source_kind="new", brief_text=BRIEF
    )

    sections = blueprint.pages[0].sections
    assert sections.hero == scraped.pages[0].sections.hero
    assert [item.question for item in sections.faq] == ["Services?"]
    assert scraped.pages[0].sections.faq[1].question == "Cost?"  # input not mutated


# --- T4.2 follow-up: word-bounded stems and the fallback log ------------------

PLAIN_BRIEF = "We groom dogs. Services: full groom and nail trim."


@pytest.mark.parametrize(
    "answer",
    [
        "Your dog will feel calm and relaxed.",
        "We love hearing your feedback.",
        "Your dog gets the freedom to explore the salon.",
        "Yes, we can groom dogs for a costume party.",
        "Our groomers are friendly and open-minded.",
        "We aim for a great customer experience.",
        "Our nail trim is a solid foundation for paw care.",
    ],
)
def test_faq_guard_keeps_honest_words_that_only_look_like_claims(answer):
    faq = [FaqItem(question="Tell me more", answer=answer)]
    assert enforce_faq_from_brief(faq, PLAIN_BRIEF) == faq


@pytest.mark.parametrize(
    "answer",
    [
        "There are no hidden fees.",
        "The first groom is free.",
        "Costs depend on the size of the dog.",
        "We are the best in town.",
        "Check our opening hours before you visit.",
        "We are open 24/7.",
        "We have been grooming since 2010.",
        "We were founded by dog lovers.",
        "We offer a money-back promise.",
        "Over ten years of experience.",
    ],
)
def test_faq_guard_still_drops_unsupported_claims_after_tightening(answer):
    faq = [FaqItem(question="Tell me more", answer=answer)]
    assert enforce_faq_from_brief(faq, PLAIN_BRIEF) == []


def test_faq_guard_bounded_words_supported_by_brief():
    faq = [FaqItem(question="Fees?", answer="No fees, and we are open Saturdays since we started.")]
    brief = PLAIN_BRIEF + " No booking fees. We are open on Saturdays, since we started the shop."
    assert enforce_faq_from_brief(faq, brief) == faq


def test_new_kind_failed_call_logs_brief_call_failed(tmp_path, monkeypatch, caplog):
    fake, _calls = _recording_fake(error=OpenRouterError("upstream 503 " + "x" * 400))
    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake)

    with caplog.at_level("WARNING", logger="app.ai.blueprint_review"):
        blueprint_review.review_blueprint(
            tmp_path, _scraped(), page_indices=[0], include_meta=False, source_kind="new", brief_text=BRIEF
        )

    (record,) = [r for r in caplog.records if getattr(r, "event", None) == "blueprint_review.brief_call_failed"]
    assert record.levelname == "WARNING"
    assert record.page_index == 0
    assert record.error.startswith("upstream 503")
    assert len(record.error) == 300
