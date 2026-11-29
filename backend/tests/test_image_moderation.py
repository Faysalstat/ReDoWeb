"""Tests for app/ai/image_moderation.py (Phase 2, T3.2).

Every LLM call is a fake injected through `chat=`; nothing here reaches
OpenRouter.
"""

import logging

import pytest

from app.ai import image_moderation as mod
from app.ai.errors import OpenRouterError
from app.ai.site_generator import PROMPTS_DIR


class FakeChat:
    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.calls = []

    def __call__(self, system_prompt, user_text, image_paths, model=None):
        self.calls.append(
            {"system": system_prompt, "user": user_text, "images": image_paths, "model": model}
        )
        if self.exc is not None:
            raise self.exc
        return self.response, {"prompt_tokens": 10, "completion_tokens": 3}


# --- blocklist file -------------------------------------------------------


def test_blocklist_file_parses_with_all_sections():
    bl = mod.load_blocklist()
    assert "nike" in bl.brand_distinctive
    assert "apple" in bl.brand_ambiguous
    assert bl.offensive


def test_blocklist_is_not_a_design_template():
    # Template pickers glob only top-level prompts/*.txt.
    assert mod.BLOCKLIST_PATH.parent.parent == PROMPTS_DIR
    assert mod.BLOCKLIST_PATH not in set(PROMPTS_DIR.glob("*.txt"))


def test_parse_blocklist_rejects_unknown_section_and_orphan_terms():
    with pytest.raises(ValueError):
        mod.parse_blocklist("[nope]\nfoo\n")
    with pytest.raises(ValueError):
        mod.parse_blocklist("foo\n")


def test_parse_blocklist_ignores_comments_and_blanks():
    bl = mod.parse_blocklist("# c\n\n[offensive]\nbadword  # trailing\n")
    assert bl.offensive == ("badword",)


# --- blocklist_hit ----------------------------------------------------------


@pytest.mark.parametrize(
    "text, term",
    [
        ("A swoosh like Nike", "nike"),
        ("NIKE", "nike"),
        ("in the style of Starbucks", "starbucks"),
        ("Starbucks Coffee Corner", "starbucks"),
        ("Louis-Vuitton Bags", "louis vuitton"),
        ("Coca Cola red", "coca-cola"),
        ("cocacola", "coca-cola"),
    ],
)
def test_distinctive_brand_blocks_anywhere(text, term):
    assert mod.blocklist_hit(text) == term


@pytest.mark.parametrize(
    "text",
    [
        "Apple Pie Bakery",
        "Shell Beach Cafe",
        "We sell fresh apple juice and amazon rainforest coffee",
        "Target practice archery range",
        "A green apple logo for our orchard",
        "We like apple pie",
    ],
)
def test_ambiguous_brand_alone_is_allowed(text):
    assert mod.blocklist_hit(text) is None


@pytest.mark.parametrize(
    "text, term",
    [
        ("logo like Apple", "apple"),
        ("Amazon-style", "amazon"),
        ("make it similar to Shell", "shell"),
        ("use the Target logo", "target"),
        ("Apple's logo but blue", "apple"),
        ("an apple-inspired icon", "apple"),
    ],
)
def test_ambiguous_brand_blocks_in_lookalike_phrasing(text, term):
    assert mod.blocklist_hit(text) == term


def test_offensive_term_blocks():
    assert mod.blocklist_hit("hentai mascot") == "hentai"
    assert mod.blocklist_hit("a nazi symbol") == "nazi"


@pytest.mark.parametrize(
    "text",
    [
        "N​i​k​e",  # zero-width spaces
        "N­ike",  # soft hyphen
        "Νіке",  # Greek Nu + Cyrillic i, k, e
        "ＮＩＫＥ",  # fullwidth NIKE (NFKC)
        "N1KE",  # digit look-alike
        "Nikè",  # accent
    ],
)
def test_evasion_of_distinctive_brand_still_blocks(text):
    assert mod.blocklist_hit(text) == "nike"


@pytest.mark.parametrize(
    "text",
    ["", "Green Leaf Landscaping", "Family-run plumbing in Leeds, warm and friendly", "Sussex"],
)
def test_clean_text_passes(text):
    assert mod.blocklist_hit(text) is None


def test_whole_word_only():
    # "nike" inside another word is not a hit.
    assert mod.blocklist_hit("Nikeisha's Salon") is None


# --- llm_precheck -----------------------------------------------------------


def test_precheck_allowed():
    chat = FakeChat({"allowed": True, "reason": None})
    res = mod.llm_precheck("Green Leaf", "landscaping", "", model="m/x", chat=chat)
    assert res.allowed and res.checked and res.reason is None
    assert res.usage == {"prompt_tokens": 10, "completion_tokens": 3}
    call = chat.calls[0]
    assert call["images"] == [] and call["model"] == "m/x"
    assert "Green Leaf" in call["user"]


def test_precheck_refused():
    chat = FakeChat({"allowed": False, "reason": "copies a brand"})
    res = mod.llm_precheck("X", "logo like a famous brand", "", model="m", chat=chat)
    assert res.allowed is False and res.checked is True
    assert res.reason == "copies a brand"


def test_precheck_fails_open_on_openrouter_error(caplog):
    chat = FakeChat(exc=OpenRouterError("boom"))
    with caplog.at_level(logging.WARNING, logger="app.ai.image_moderation"):
        res = mod.llm_precheck("X", "y", "z", model="m", chat=chat)
    assert res.allowed is True and res.checked is False
    assert any(getattr(r, "event", None) == "image_gen.precheck_failed" for r in caplog.records)


@pytest.mark.parametrize(
    "response",
    [{"reason": "no allowed key"}, {"allowed": "false"}, ["not", "a", "dict"], None],
)
def test_precheck_fails_open_on_malformed_json(response, caplog):
    chat = FakeChat(response)
    with caplog.at_level(logging.WARNING, logger="app.ai.image_moderation"):
        res = mod.llm_precheck("X", "y", "z", model="m", chat=chat)
    assert res.allowed is True and res.checked is False
    assert any(getattr(r, "event", None) == "image_gen.precheck_failed" for r in caplog.records)


class _StatusError(OpenRouterError):
    status_code = 429


@pytest.mark.parametrize(
    "chat, expected",
    [
        (FakeChat(exc=OpenRouterError("HTTP 500: echo MARKER-PII Bob's Bakery 555-0100")), "call failed (OpenRouterError)"),
        (FakeChat(exc=_StatusError("rate limited MARKER-PII")), "call failed (_StatusError), status 429"),
        (FakeChat(exc=ValueError("MARKER-PII")), "call failed (ValueError)"),
        (FakeChat({"allowed": "maybe", "reason": "MARKER-PII at 12 Elm St"}),
         "malformed response (keys=[allowed, reason], other_keys=0, allowed=str)"),
        (FakeChat({"MARKER-PII": 1}), "malformed response (keys=[], other_keys=1, allowed=missing)"),
        (FakeChat(["MARKER-PII"]), "malformed response (type=list)"),
        (FakeChat("MARKER-PII"), "malformed response (type=str)"),
    ],
)
def test_precheck_failed_logs_only_the_failure_kind(chat, expected, caplog):
    with caplog.at_level(logging.DEBUG):
        res = mod.llm_precheck("MARKER-PII name", "MARKER-PII desc", "MARKER-PII notes", model="m", chat=chat)
    assert res.allowed is True and res.checked is False
    (record,) = [r for r in caplog.records if getattr(r, "event", None) == "image_gen.precheck_failed"]
    assert record.error == expected and expected in record.getMessage()
    for r in caplog.records:
        assert "MARKER-PII" not in r.getMessage() + str(r.__dict__)


# --- moderate ---------------------------------------------------------------


def test_moderate_blocklist_hit_skips_llm():
    chat = FakeChat({"allowed": True})
    res = mod.moderate("Shoe Shop", "a logo like Nike", "", model="m", chat=chat)
    assert res.allowed is False and res.source == "blocklist"
    assert res.reason == mod.REFUSAL_MESSAGE
    assert "nike" not in res.reason.lower()
    assert chat.calls == []


def test_moderate_llm_refusal():
    chat = FakeChat({"allowed": False, "reason": "trademark"})
    res = mod.moderate("Green Leaf", "landscaping", "", model="m", chat=chat)
    assert res.allowed is False and res.source == "llm"
    assert res.reason == mod.REFUSAL_MESSAGE and res.detail == "trademark"
    assert len(chat.calls) == 1


def test_moderate_clean_passes():
    chat = FakeChat({"allowed": True})
    res = mod.moderate("Apple Pie Bakery", "Fresh pies daily", None, model="m", chat=chat)
    assert res.allowed is True and res.source is None and res.reason is None
    assert res.llm_checked is True


def test_moderate_fail_open_still_applies_blocklist():
    failing = FakeChat(exc=OpenRouterError("down"))
    ok = mod.moderate("Green Leaf", "landscaping", "", model="m", chat=failing)
    assert ok.allowed is True and ok.llm_checked is False
    blocked = mod.moderate("Starbucks Green", "coffee", "", model="m", chat=failing)
    assert blocked.allowed is False and blocked.source == "blocklist"
    assert len(failing.calls) == 1


# --- review round 1: false positives on real small businesses ---------------


@pytest.mark.parametrize(
    "name, description",
    [
        ("BMW specialist garage", "BMW specialist garage"),
        ("Fix-It Repairs", "Honda repair and servicing"),
        ("Card Corner", "Pokemon card shop"),
        ("Bright Agency", "We manage your Google Ads"),
        ("Bright Agency", "We manage your Instagram and Google Ads"),
        ("Kike's Taqueria", "Tacos al pastor"),
        ("Chanel Nails", "Manicures and pedicures"),
        ("McDonald's Plumbing", "Family plumbers since 1980"),
        ("Apple Type Foundry", "Independent typefaces"),
        ("Dove Type", "Lettering studio"),
        ("Mini Style Boutique", "Clothes for kids"),
        ("Sole Trade", "Nike shoes reseller"),
    ],
)
def test_real_small_businesses_pass(name, description):
    chat = FakeChat({"allowed": True})
    res = mod.moderate(name, description, "", model="m", chat=chat)
    assert res.allowed is True, res.detail
    assert len(chat.calls) == 1


@pytest.mark.parametrize(
    "name, description, notes",
    [
        ("Fast Cars", "", "logo like BMW"),
        ("Nike", "", ""),
        ("Sole Trade", "a Nike-style logo", ""),
        ("Fresh Bakes", "Apple-style logo", ""),
        ("Shop", "", "Amazon-inspired"),
    ],
)
def test_lookalike_requests_still_block(name, description, notes):
    chat = FakeChat({"allowed": True})
    res = mod.moderate(name, description, notes, model="m", chat=chat)
    assert res.allowed is False and res.source == "blocklist"
    assert chat.calls == []


def test_distinctive_brand_in_description_needs_lookalike_phrasing():
    assert mod.blocklist_hit("Nike shoes reseller", is_name=False) is None
    assert mod.blocklist_hit("Nike shoes reseller", is_name=True) == "nike"
    assert mod.blocklist_hit("Nike-style logo", is_name=False) == "nike"


def test_offensive_blocks_in_description_too():
    assert mod.blocklist_hit("a nazi symbol", is_name=False) == "nazi"


def test_removed_terms_are_gone():
    bl = mod.load_blocklist()
    every = bl.brand_distinctive + bl.brand_ambiguous + bl.offensive
    assert "kike" not in every and "mini" not in every
    for term in ("chanel", "mcdonald's", "bmw", "google", "pokemon"):
        assert term in bl.brand_ambiguous
