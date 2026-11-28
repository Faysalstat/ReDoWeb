import json
import logging
import threading
import types
import uuid

import pytest

from app.ai import blueprint_review
from app.ai.blueprint_schema import (
    BlueprintDocument,
    ColorPalette,
    FaqItem,
    Fonts,
    HeroSection,
    MetaBlock,
    PageBlueprint,
    PageSections,
)
from app.ai.brief_blueprint import build_brief_text
from app.schemas.draft import NewSiteAnswers
from app.workers import tasks_full_site
from app.workers.tasks_full_site import MISSING_BRIEF_TEXT, _merge_full_blueprint


def _doc(site_name: str, page_urls: list[str]) -> BlueprintDocument:
    meta = MetaBlock(
        site_name=site_name,
        colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
        fonts=Fonts(heading="Inter", body="Inter"),
    )
    pages = [PageBlueprint(page_url=url, sections=PageSections()) for url in page_urls]
    return BlueprintDocument(meta=meta, navigation=[], pages=pages)


def test_merge_full_blueprint_appends_remaining_pages_after_home_page():
    home = _doc("Acme", ["https://example.com/"])
    remaining = _doc("ignored", ["https://example.com/about", "https://example.com/contact"])

    merged = _merge_full_blueprint(home, remaining)

    assert [p.page_url for p in merged.pages] == [
        "https://example.com/",
        "https://example.com/about",
        "https://example.com/contact",
    ]


def test_merge_full_blueprint_keeps_home_blueprints_meta_not_remainings():
    home = _doc("Acme (already reviewed)", ["https://example.com/"])
    remaining = _doc("untouched copy, should be ignored", ["https://example.com/about"])

    merged = _merge_full_blueprint(home, remaining)

    assert merged.meta.site_name == "Acme (already reviewed)"


def test_merge_full_blueprint_does_not_mutate_its_inputs():
    home = _doc("Acme", ["https://example.com/"])
    remaining = _doc("ignored", ["https://example.com/about"])

    _merge_full_blueprint(home, remaining)

    assert len(home.pages) == 1
    assert len(remaining.pages) == 1


# --- T4.10: new-site inner pages are reviewed from the brief ------------------
# The redesign call is pinned in test_redesign_pins.py (section 10).

PROJECT_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
USER_ID = uuid.UUID("12345678-1234-4234-8234-123456789abc")
DRAFT_ID = uuid.UUID("87654321-4321-4321-8321-cba987654321")
ANSWERS = {
    "business_name": "Bloom Bakery",
    "industry": "restaurant_cafe",
    "description": "Fresh sourdough and pastries baked every morning.",
    "services": [{"title": "Sourdough"}],
    "pages": ["about", "contact"],
    "contact": {"phone": "+44 20 7946 0000"},
}


class _Query:
    def __init__(self, session, target):
        self.session = session
        self.target = getattr(target, "__name__", None) or str(target)

    def filter(self, *args):
        return self

    def order_by(self, *args):
        return self

    def one_or_none(self):
        return self.session.blueprint_row

    def first(self):
        return {
            "GenerationJob": self.session.preview_job,
            "TokenUsageLog.model_name": ("gen/model-y",),
            "ProjectDraft": self.session.draft_by_submission,
        }.get(self.target)

    def update(self, values):
        return 0

    def count(self):
        return 1


class _Session:
    def __init__(self, project, job, draft):
        self.project, self.job, self.draft = project, job, draft
        self.draft_by_submission = None
        self.preview_job = types.SimpleNamespace(id=uuid.uuid4(), output=types.SimpleNamespace(template_used="t.txt"))
        self.blueprint_row = types.SimpleNamespace(
            scraped_json_storage_path="blueprint/scraped.json",
            blueprint_json_storage_path="blueprint/blueprint.json",
            design_md_storage_path="blueprint/design.md",
        )

    def get(self, model, key):
        if model.__name__ == "ProjectDraft":
            return self.draft if self.draft is not None and key == self.draft.id else None
        return {"Project": self.project, "GenerationJob": self.job}.get(model.__name__)

    def query(self, target):
        return _Query(self, target)

    def add(self, obj):
        pass

    def flush(self):
        pass

    def commit(self):
        pass

    def close(self):
        pass


def _new_site_scraped() -> BlueprintDocument:
    doc = _doc("Bloom Bakery", ["https://bloom.test/", "https://bloom.test/about", "https://bloom.test/contact"])
    doc.pages[1].sections = PageSections(
        hero=HeroSection(headline="About Bloom"),
        faq=[FaqItem(question="Do you bake daily?", answer="Yes, every morning.")],
    )
    return doc


@pytest.fixture
def new_site_env(monkeypatch, tmp_path):
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    tasks_full_site.get_settings.cache_clear()
    root = tmp_path / "projects" / PROJECT_ID
    (root / "blueprint").mkdir(parents=True)
    scraped = _new_site_scraped()
    home_only = scraped.model_copy(deep=True)
    home_only.pages = home_only.pages[:1]
    (root / "blueprint" / "scraped.json").write_text(json.dumps(scraped.model_dump(mode="json")), encoding="utf-8")
    (root / "blueprint" / "blueprint.json").write_text(json.dumps(home_only.model_dump(mode="json")), encoding="utf-8")
    (root / "metadata.json").write_text(json.dumps({"kind": "new", "pages": [], "assets": []}), encoding="utf-8")

    project = types.SimpleNamespace(id=uuid.UUID(PROJECT_ID), user_id=USER_ID, kind="new", brand_draft_id=DRAFT_ID)
    job = types.SimpleNamespace(id=uuid.uuid4(), overall_status="running", failure_reason=None, finished_at=None)
    draft = types.SimpleNamespace(id=DRAFT_ID, user_id=USER_ID, kind="new", answers=dict(ANSWERS))
    session = _Session(project, job, draft)
    monkeypatch.setattr(tasks_full_site, "SessionLocal", lambda: session)
    monkeypatch.setattr(tasks_full_site.model_config_service, "get_vision_model", lambda db: "vision/model-x")
    monkeypatch.setattr(tasks_full_site.token_usage_service, "record_usage", lambda db, **kw: None)
    state = types.SimpleNamespace(reviews=[], builds=[])

    def fake_review(project_root, scraped_doc, **kwargs):
        state.reviews.append(kwargs)
        reviewed = scraped_doc.model_copy(deep=True)
        reviewed.pages = [reviewed.pages[i] for i in kwargs["page_indices"]]
        return reviewed, {"prompt_tokens": 7, "completion_tokens": 3}

    def fake_build(project_root, tier, **kwargs):
        metadata = json.loads((project_root / "metadata.json").read_text(encoding="utf-8"))
        state.builds.append({"root": project_root, "tier": tier, "metadata": metadata, **kwargs})
        return {
            "postprocess": {
                "contrast_warnings": [],
                "alt_text_added": 0,
                "og_tags_added": 0,
                "reveal_visibility_fixes": 0,
                "sitemap_written": True,
            },
            "template_used": "t.txt",
            "output_dir": "generated/pro/full",
            "summary": "ok",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            "iterations": 1,
            "model": "gen/model-y",
        }

    monkeypatch.setattr(tasks_full_site, "review_blueprint", fake_review)
    monkeypatch.setattr(tasks_full_site, "generate_full_site", fake_build)
    yield types.SimpleNamespace(session=session, project=project, job=job, draft=draft, state=state, root=root)
    tasks_full_site.get_settings.cache_clear()


def _run(env):
    tasks_full_site.generate_full_site_task(PROJECT_ID, "pro", str(env.job.id))


def test_new_site_inner_pages_use_the_from_brief_review(new_site_env):
    env = new_site_env
    _run(env)
    assert env.state.reviews == [
        {
            "model": "vision/model-x",
            "page_indices": [1, 2],
            "include_meta": False,
            "source_kind": blueprint_review.SOURCE_KIND_NEW,
            "brief_text": build_brief_text(NewSiteAnswers.model_validate(ANSWERS)),
        }
    ]
    assert "Bloom Bakery" in env.state.reviews[0]["brief_text"]
    assert env.job.overall_status == "succeeded"


def test_new_site_draft_found_by_submitted_project_id(new_site_env):
    env = new_site_env
    env.project.brand_draft_id = None
    env.session.draft_by_submission = env.draft
    _run(env)
    assert env.state.reviews[0]["brief_text"] == build_brief_text(NewSiteAnswers.model_validate(ANSWERS))


@pytest.mark.parametrize("case", ["no_draft", "other_user", "redesign_draft", "empty_answers", "invalid_answers"])
def test_missing_draft_falls_back_to_an_empty_brief(new_site_env, caplog, case):
    """No usable draft: still the from-brief review (never the redesign
    prompt), with a fact-free brief, a warning, and the job still succeeds."""
    env = new_site_env
    if case == "no_draft":
        env.session.draft = None
    elif case == "other_user":
        env.draft.user_id = uuid.uuid4()
    elif case == "redesign_draft":
        env.draft.kind = "redesign"
    elif case == "empty_answers":
        env.draft.answers = {}
    else:
        env.draft.answers = {"services": "not a list"}
    with caplog.at_level(logging.WARNING, logger=tasks_full_site.__name__):
        _run(env)
    (review,) = env.state.reviews
    assert review["source_kind"] == blueprint_review.SOURCE_KIND_NEW
    assert review["brief_text"] == MISSING_BRIEF_TEXT
    assert [r.event for r in caplog.records if hasattr(r, "event")] == ["full_site.brief_missing"]
    assert env.job.overall_status == "succeeded"


def test_missing_brief_text_supports_no_claims():
    """The fallback brief has no claim tokens, so the FAQ guard keeps only
    claim-free items -- the same as an empty brief."""
    assert blueprint_review._claim_tokens(blueprint_review._normalize_claim_text(MISSING_BRIEF_TEXT)) == set()
    faq = [
        FaqItem(question="How long have you been baking?", answer="Over 20 years."),
        FaqItem(question="Do you bake daily?", answer="Yes, every morning."),
    ]
    assert blueprint_review.enforce_faq_from_brief(faq, MISSING_BRIEF_TEXT) == [faq[1]]
    assert blueprint_review.enforce_faq_from_brief(faq, "") == [faq[1]]


def test_missing_draft_with_real_review_drops_fabricated_faq(new_site_env, monkeypatch):
    """The real review_blueprint (only vision_json_chat faked): with no
    draft the inner pages get the from-brief prompt and a model-invented
    FAQ claim never reaches blueprint.json."""
    env = new_site_env
    env.session.draft = None
    monkeypatch.setattr(tasks_full_site, "review_blueprint", blueprint_review.review_blueprint)
    systems = []
    lock = threading.Lock()

    def fake_chat(system_prompt, user_text, image_paths, model=None):
        with lock:
            systems.append(system_prompt)
        if system_prompt == blueprint_review.CONTENT_SYSTEM_PROMPT_FROM_BRIEF:
            return {"faq": [{"question": "Are you insured?", "answer": "Fully insured since 2001."}]}, {}
        return {}, {}

    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake_chat)
    _run(env)

    assert blueprint_review.CONTENT_SYSTEM_PROMPT_FROM_BRIEF in systems
    assert blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT not in systems
    written = BlueprintDocument.model_validate(
        json.loads((env.root / "blueprint" / "blueprint.json").read_text(encoding="utf-8"))
    )
    assert len(written.pages) == 3
    assert all(page.sections.faq == [] for page in written.pages[1:])


def test_new_site_full_build_sees_kind_new_metadata(new_site_env):
    """T4.3 / T4.9 pick the new-site prompt from metadata.json's kind; the
    full-site task leaves it as written by the brief stage."""
    env = new_site_env
    _run(env)
    (build,) = env.state.builds
    assert build["root"] == env.root
    assert build["metadata"]["kind"] == "new"
    assert build["template_override"] == "t.txt"
