"""workers/tasks_brief.build_brief_blueprint_task (Phase 2 T4.6): the new-site
first stage. No DB (a recording fake session, like the T4.0
extract_blueprint_task pins) and no AI (review_blueprint is faked)."""

import io
import json
import logging
import re
import types
import uuid
from pathlib import Path

import pytest
from PIL import Image

from app.ai import brief_blueprint, postprocess
from app.ai.blueprint_schema import BlueprintDocument
from app.config import get_settings
from app.schemas.draft import NewSiteAnswers
from app.services import storage_cleanup_service, tier_actions_service
from app.workers import tasks_blueprint, tasks_brief

PROJECT_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
USER_ID = uuid.UUID("12345678-1234-4234-8234-123456789abc")
DRAFT_ID = uuid.UUID("87654321-4321-4321-8321-cba987654321")

ANSWERS = {
    "business_name": "Bloom Bakery",
    "industry": "restaurant_cafe",
    "description": "Fresh sourdough and pastries baked every morning.",
    "audience": "Families in Riverside",
    "goal": "visit",
    "services": [{"title": "Sourdough", "description": "Slow-fermented loaves."}, {"title": "Pastries"}],
    "pages": ["about", "contact"],
    "style_card": "elegant",
    "contact": {"phone": "+44 20 7946 0000"},
    "domain": "bloom.test",
}


class _FakeQuery:
    def __init__(self, session, model_name):
        self.session = session
        self.model_name = model_name

    def filter(self, *args):
        return self

    def first(self):
        self.session.events.append(("first", self.model_name))
        return self.session.draft_by_submission

    def update(self, values):
        self.session.events.append(("blueprint_update", values))
        return 0

    def count(self):
        self.session.events.append(("blueprint_count",))
        return 1


class _FakeSession:
    def __init__(self, project, draft):
        self.project = project
        self.draft = draft
        self.draft_by_submission = None
        self.events: list = []
        self.added: list = []

    def get(self, model, key):
        self.events.append(("get", model.__name__, key))
        if model.__name__ == "Project":
            return self.project
        return self.draft if self.draft is not None and key == self.draft.id else None

    def query(self, model):
        return _FakeQuery(self, model.__name__)

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.events.append(("commit", self.project.status))

    def close(self):
        self.events.append(("close",))


def _png(rgb=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 40), rgb).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    project = types.SimpleNamespace(
        id=uuid.UUID(PROJECT_ID),
        user_id=USER_ID,
        kind="new",
        brand_draft_id=DRAFT_ID,
        status="pending",
        rejection_reason=None,
        estimated_generation_cost_usd=None,
        pending_tier_keys=None,
    )
    draft = types.SimpleNamespace(
        id=DRAFT_ID, user_id=USER_ID, kind="new", answers=dict(ANSWERS), selected_logo=None, selected_hero=None
    )
    session = _FakeSession(project, draft)
    state = types.SimpleNamespace(
        threshold=1.0, estimate=0.25, review_error=None, reviews=[], estimates=[], meta_override={}
    )
    monkeypatch.setattr(tasks_brief, "SessionLocal", lambda: session)
    monkeypatch.setattr(tasks_brief.model_config_service, "get_vision_model", lambda db: "vision/model-x")
    monkeypatch.setattr(
        tasks_brief.prompt_template_service, "get_active_template_categories", lambda db: ["business"]
    )

    def fake_review(project_root, scraped, **kwargs):
        state.reviews.append({"root": project_root, "scraped": scraped, **kwargs})
        if state.review_error is not None:
            raise state.review_error
        blueprint = scraped.model_copy(deep=True)
        blueprint.pages = [blueprint.pages[i] for i in kwargs["page_indices"]]
        for field, value in state.meta_override.items():
            setattr(blueprint.meta, field, value)
        return blueprint, {"prompt_tokens": 50, "completion_tokens": 10}

    monkeypatch.setattr(tasks_brief, "review_blueprint", fake_review)
    monkeypatch.setattr(
        tasks_brief.token_usage_service, "record_usage", lambda db, **kw: session.events.append(("usage", kw))
    )

    def fake_estimate(db, tier_keys, design_md, **kwargs):
        state.estimates.append({"tier_keys": list(tier_keys), "design_md": design_md, **kwargs})
        return types.SimpleNamespace(total_estimated_cost_usd=state.estimate)

    monkeypatch.setattr(tasks_brief.cost_estimation_service, "estimate_generation_cost", fake_estimate)
    monkeypatch.setattr(
        tasks_brief.cost_settings_service, "get_generation_cost_alert_usd", lambda db: state.threshold
    )
    monkeypatch.setattr(
        tasks_brief, "enqueue", lambda db, name, payload: session.events.append(("enqueue", name, payload))
    )
    yield types.SimpleNamespace(
        session=session,
        project=project,
        draft=draft,
        state=state,
        root=tmp_path / "projects" / PROJECT_ID,
        storage=tmp_path,
    )
    get_settings.cache_clear()


def _enqueued(env) -> list:
    return [event[1:] for event in env.session.events if event[0] == "enqueue"]


# --- fan-out + files ---------------------------------------------------------


@pytest.mark.parametrize("tier_keys", [["pro"], ["premium", "pro"], ["basic", "premium", "pro"], []])
def test_fan_out_count_equals_enabled_tiers(env, tier_keys):
    assert tasks_brief.build_brief_blueprint_task(PROJECT_ID, tier_keys) == PROJECT_ID
    assert _enqueued(env) == [("generate_tier", {"project_id": PROJECT_ID, "tier": tier}) for tier in tier_keys]
    assert env.project.status == "blueprint_ready"
    # Status sequence: extracting_blueprint, then one final commit after the fan-out.
    commits = [event[1] for event in env.session.events if event[0] == "commit"]
    assert commits == ["extracting_blueprint", "blueprint_ready"]
    assert env.session.events[-1] == ("close",)


def test_writes_metadata_scraped_blueprint_and_design_md(env):
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["premium", "pro"])

    metadata = json.loads((env.root / "metadata.json").read_text(encoding="utf-8"))
    assert metadata == {
        "project_id": PROJECT_ID,
        "kind": "new",
        "source_url": "https://bloom.test/",
        "page_count": 3,
        "pages": [],
        "assets": [],
    }
    scraped = BlueprintDocument.model_validate_json((env.root / "blueprint" / "scraped.json").read_text("utf-8"))
    assert [page.page_url for page in scraped.pages] == [
        "https://bloom.test/",
        "https://bloom.test/about",
        "https://bloom.test/contact",
    ]
    blueprint = BlueprintDocument.model_validate_json(
        (env.root / "blueprint" / "blueprint.json").read_text("utf-8")
    )
    assert len(blueprint.pages) == 1  # preview reviews page 0 only
    assert (env.root / "blueprint" / "design.md").read_text("utf-8").strip()

    # The page count the tier actions / cleanup read comes from this file.
    assert tier_actions_service.new_site_page_count(uuid.UUID(PROJECT_ID)) == 3


def test_review_called_for_page_zero_with_the_brief(env):
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    (call,) = env.state.reviews
    assert call["root"] == env.root
    assert call["model"] == "vision/model-x"
    assert call["page_indices"] == [0]
    assert call["include_meta"] is True
    assert call["available_categories"] == ["business"]
    assert call["source_kind"] == "new"
    assert call["brief_text"] == brief_blueprint.build_brief_text(NewSiteAnswers(**ANSWERS))
    assert "Bloom Bakery" in call["brief_text"]
    assert len(call["scraped"].pages) == 3  # every ticked page goes in scraped


def test_blueprint_row_usage_and_cost_gate_inputs(env):
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["premium", "pro"])
    (row,) = env.session.added
    assert row.project_id == uuid.UUID(PROJECT_ID)
    assert row.version == 2
    assert row.is_current is True
    assert row.site_name == "Bloom Bakery"
    assert row.design_md_storage_path == "blueprint/design.md"
    assert row.scraped_json_storage_path == "blueprint/scraped.json"
    assert row.blueprint_json_storage_path == "blueprint/blueprint.json"

    (usage,) = [event[1] for event in env.session.events if event[0] == "usage"]
    assert usage["purpose"] == "blueprint_extraction"
    assert usage["model_name"] == "vision/model-x"
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (50, 10)

    (estimate,) = env.state.estimates
    assert estimate["tier_keys"] == ["premium", "pro"]
    assert estimate["extra_fixed_usd"] == 0  # R2: no section images in this stage
    assert estimate["design_md"] == (env.root / "blueprint" / "design.md").read_text("utf-8")


def test_call_a_cannot_rename_the_business(env):
    # Call A (meta) guesses a different name; the user's name wins
    # everywhere, while Call A's tagline is kept.
    env.state.meta_override = {"site_name": "Bloom Bakery & Café", "tagline": "Baked with love"}
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])

    blueprint = BlueprintDocument.model_validate_json(
        (env.root / "blueprint" / "blueprint.json").read_text("utf-8")
    )
    assert blueprint.meta.site_name == "Bloom Bakery"
    assert blueprint.meta.tagline == "Baked with love"
    (row,) = env.session.added
    assert row.site_name == "Bloom Bakery"
    design_md = (env.root / "blueprint" / "design.md").read_text("utf-8")
    assert "Bloom Bakery" in design_md
    assert "Bloom Bakery & Café" not in design_md


def test_reuses_the_redesign_cost_gate():
    assert tasks_brief._apply_cost_gate is tasks_blueprint._apply_cost_gate


def test_cost_gate_pauses_without_fan_out(env):
    env.state.estimate = 5.0
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["premium", "pro"])
    assert _enqueued(env) == []
    assert env.project.status == "awaiting_cost_approval"
    assert env.project.estimated_generation_cost_usd == 5.0
    assert env.project.pending_tier_keys == ["premium", "pro"]


# --- failures ------------------------------------------------------------------


def test_review_failure_marks_failed_and_reraises(env):
    env.state.review_error = RuntimeError("raw upstream text")
    with pytest.raises(RuntimeError):
        tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert env.project.status == "failed"
    assert env.project.rejection_reason == tasks_brief.FAILURE_MESSAGE
    assert env.session.events[-2:] == [("commit", "failed"), ("close",)]
    assert _enqueued(env) == []
    assert env.session.added == []


def test_missing_draft_marks_failed(env):
    env.project.brand_draft_id = None
    with pytest.raises(LookupError):
        tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert env.project.status == "failed"
    assert _enqueued(env) == []


def test_draft_found_by_submitted_project_id(env):
    env.project.brand_draft_id = None
    env.session.draft_by_submission = env.draft
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert env.project.status == "blueprint_ready"


@pytest.mark.parametrize("field,value", [("user_id", uuid.uuid4()), ("kind", "redesign_assets")])
def test_someone_elses_or_wrong_kind_draft_is_refused(env, field, value):
    setattr(env.draft, field, value)
    with pytest.raises(LookupError):
        tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert env.project.status == "failed"
    assert not (env.root / "metadata.json").exists()


def test_redesign_project_is_refused_without_writing_files(env):
    env.project.kind = "redesign"
    with pytest.raises(ValueError):
        tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert env.project.status == "failed"
    assert env.state.reviews == []
    assert not env.root.exists()


# --- brand assets (R2: upload, or "after I buy" = no file) ---------------------


def _write_draft_file(env, relative: str, data: bytes) -> None:
    path = env.storage / "drafts" / str(DRAFT_ID) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_uploaded_logo_is_copied_and_missing_hero_stays_empty(env):
    _write_draft_file(env, "uploads/brand-logo.png", _png())
    env.draft.selected_logo = "uploads/brand-logo.png"
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])

    assert (env.root / "brand_assets" / "brand-logo.png").is_file()
    assert not list((env.root / "brand_assets").glob("brand-hero.*"))
    scraped = env.state.reviews[0]["scraped"]
    assert scraped.meta.logo == "brand_assets/brand-logo.png"
    assert scraped.pages[0].sections.hero.background_image is None


def test_selected_ai_candidate_hero_is_copied(env):
    _write_draft_file(env, "candidates/hero-b1-2.png", _png((10, 120, 200)))
    env.draft.selected_hero = "candidates/hero-b1-2.png"
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert (env.root / "brand_assets" / "brand-hero.png").is_file()
    assert env.state.reviews[0]["scraped"].pages[0].sections.hero.background_image == "brand_assets/brand-hero.png"


def test_no_selection_means_no_brand_files(env):
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert not (env.root / "brand_assets").exists()
    scraped = env.state.reviews[0]["scraped"]
    assert scraped.meta.logo is None
    assert scraped.pages[0].sections.hero.background_image is None
    assert env.project.status == "blueprint_ready"


@pytest.mark.parametrize("selected", ["../../escape.png", "uploads/brand-logo.png", "uploads/../../x.png"])
def test_unusable_selection_is_skipped_with_a_warning(env, caplog, selected):
    # Not on disk, or a path that escapes the draft folder: never fails the stage.
    (env.storage / "escape.png").write_bytes(_png())
    env.draft.selected_logo = selected
    with caplog.at_level(logging.WARNING):
        tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert env.project.status == "blueprint_ready"
    assert not (env.root / "brand_assets").exists()
    events = [getattr(r, "event", None) for r in caplog.records]
    assert "brief.brand_asset_missing" in events


def test_brand_asset_already_copied_by_the_route_is_kept(env):
    (env.root / "brand_assets").mkdir(parents=True)
    (env.root / "brand_assets" / "brand-logo.png").write_bytes(_png())
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    assert env.state.reviews[0]["scraped"].meta.logo == "brand_assets/brand-logo.png"


# --- domain --------------------------------------------------------------------


def test_no_domain_gives_null_source_url_and_no_origin(env):
    env.draft.answers = {key: value for key, value in ANSWERS.items() if key != "domain"}
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    stub = json.loads((env.root / "metadata.json").read_text(encoding="utf-8"))
    assert stub["source_url"] is None
    assert postprocess.site_origin_from_url(stub["source_url"]) is None


def test_domain_comes_from_answers(env):
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["pro"])
    stub = json.loads((env.root / "metadata.json").read_text(encoding="utf-8"))
    assert postprocess.site_origin_from_url(stub["source_url"]) == "https://bloom.test"


# --- brief text -----------------------------------------------------------------


def test_brief_text_lists_user_facts_and_never_placeholders():
    text = brief_blueprint.build_brief_text(NewSiteAnswers(**ANSWERS))
    assert text.splitlines()[0] == "Business name: Bloom Bakery"
    assert "Phone: +44 20 7946 0000" in text
    assert "- Sourdough: Slow-fermented loaves." in text
    assert "- Pastries" in text
    for fake in brief_blueprint.PLACEHOLDER_CONTACT.values():
        assert fake not in text


def test_brief_text_is_capped():
    long = dict(ANSWERS)
    long["services"] = [{"title": f"Service {i}", "description": "x" * 300} for i in range(8)]
    long["contact"] = {"address": "a" * 300, "hours": "h" * 200, "phone": "1" * 40, "email": "e" * 60 + "@b.test"}
    long["description"] = "d" * 500
    long["audience"] = "u" * 300
    text = brief_blueprint.build_brief_text(NewSiteAnswers(**long))
    assert len(text) <= brief_blueprint.MAX_BRIEF_TEXT_CHARS
    assert text.startswith("Business name: Bloom Bakery")


# --- registration --------------------------------------------------------------


def test_registered_in_queue_worker():
    from app.workers import queue_worker

    assert queue_worker.TASK_HANDLERS["build_brief_blueprint"] is tasks_brief.build_brief_blueprint_task
    assert tasks_brief.TASK_NAME == "build_brief_blueprint"
    # The redesign stages are still registered as before.
    assert queue_worker.TASK_HANDLERS["extract_blueprint"] is tasks_blueprint.extract_blueprint_task


# --- guards from the T4.5 review ------------------------------------------------


def _call_texts(source: str, name: str) -> list[str]:
    """The argument text of every `name(...)` call (not the def)."""
    calls = []
    for match in re.finditer(re.escape(name) + r"\(", source):
        line_start = source.rfind("\n", 0, match.start()) + 1
        if source[line_start : match.start()].lstrip().startswith("def "):
            continue
        depth, i = 1, match.end()
        while depth and i < len(source):
            depth += {"(": 1, ")": -1}.get(source[i], 0)
            i += 1
        calls.append(source[match.end() : i - 1])
    return calls


def test_every_latest_page_count_call_passes_kind():
    app_dir = Path(__file__).resolve().parents[1] / "app"
    found = []
    for path in app_dir.rglob("*.py"):
        for args in _call_texts(path.read_text(encoding="utf-8"), "latest_page_count"):
            found.append((path.name, args))
    assert found, "expected at least one latest_page_count call in backend/app"
    missing = [(name, args) for name, args in found if "kind=" not in args]
    assert missing == []


def test_paid_multi_page_new_site_keeps_snapshot_and_brand_assets_until_full_site(env):
    _write_draft_file(env, "uploads/brand-logo.png", _png())
    env.draft.selected_logo = "uploads/brand-logo.png"
    tasks_brief.build_brief_blueprint_task(PROJECT_ID, ["premium", "pro"])
    page_count = tier_actions_service.new_site_page_count(uuid.UUID(PROJECT_ID))
    assert page_count == 3
    (env.root / "snapshot" / "image").mkdir(parents=True)
    (env.root / "snapshot" / "image" / "x.webp").write_bytes(b"x")

    plan = storage_cleanup_service.plan_project_cleanup(
        tier_dirs_on_disk={"premium", "pro"},
        purchased_tiers={"pro"},
        page_count=page_count,
        full_site_succeeded_tiers=set(),
    )
    assert plan.delete_snapshot is False
    storage_cleanup_service.apply_cleanup_plan(env.root, plan)
    assert (env.root / "snapshot").is_dir()
    assert (env.root / "brand_assets" / "brand-logo.png").is_file()

    done = storage_cleanup_service.plan_project_cleanup(
        tier_dirs_on_disk={"premium", "pro"},
        purchased_tiers={"pro"},
        page_count=page_count,
        full_site_succeeded_tiers={"pro"},
    )
    assert done.delete_snapshot is True
    storage_cleanup_service.apply_cleanup_plan(env.root, done)
    assert not (env.root / "snapshot").exists()
    assert not (env.root / "brand_assets").exists()
