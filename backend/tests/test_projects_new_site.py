"""POST /api/v1/projects/new-site (Phase 2 T4.7, PRD-phase2 FR-P2-20/21/37)
and how a null-URL ("new") project renders in the owner list, owner status
and admin detail routes (T1.3 review follow-up).

Project uses Postgres-only types, so -- like the redesign pins in
test_redesign_pins.py -- the routes run against a recording fake session.
The draft is a plain ProjectDraft object served by the fake `db.get`, so the
real draft_service ownership/expiry checks run. No AI or HTTP calls.
"""

import types
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.auth.dependencies import get_current_user
from app.db.session import get_db
from app.main import app
from app.models import Blueprint, GenerationJob, Project, ProjectDraft, SubmissionLog
from app.rate_limit import limiter
from app.routers import projects as projects_router
from app.routers.admin import projects as admin_projects_router
from app.services import admin_analytics_service, wallet_service

PROJECT_ID = uuid.UUID("aaaaaaaa-1111-4222-8333-444444444444")
USER_ID = uuid.UUID("bbbbbbbb-1111-4222-8333-444444444444")
OTHER_USER_ID = uuid.UUID("cccccccc-1111-4222-8333-444444444444")
DRAFT_ID = uuid.UUID("dddddddd-1111-4222-8333-444444444444")

ANSWERS = {
    "business_name": "Bloom Bakery",
    "industry": "restaurant_cafe",
    "description": "Fresh sourdough and pastries baked every morning.",
    "services": [{"title": "Sourdough"}],
    "pages": ["about", "contact"],
    "style_card": "elegant",
    "domain": "bloom.test",
}


def _png() -> bytes:
    out = BytesIO()
    Image.new("RGB", (64, 32), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def _draft(**overrides) -> ProjectDraft:
    fields = dict(
        id=DRAFT_ID,
        user_id=USER_ID,
        kind="new",
        answers=dict(ANSWERS),
        expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        submitted_project_id=None,
        selected_logo=None,
        selected_hero=None,
    )
    fields.update(overrides)
    return ProjectDraft(**fields)


class FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def all(self):
        return list(self._rows)

    def one_or_none(self):
        return self._rows[0] if self._rows else None


class FakeSession:
    """Records add/flush/commit/refresh/rollback; `get` and `query` serve
    preset objects by model."""

    def __init__(self, events, objects=None, rows=None, execute_rows=None):
        self.events = events
        self.added: list = []
        self.objects = objects or {}
        self.rows = rows or {}
        self.execute_rows = execute_rows or []

    def get(self, model, key):
        return self.objects.get((model, key))

    def query(self, model):
        return FakeQuery(self.rows.get(model, []))

    def execute(self, statement):
        return FakeQuery(self.execute_rows)

    def refresh(self, obj, with_for_update=None):
        self.events.append(("refresh", type(obj).__name__, bool(with_for_update)))

    def add(self, obj):
        self.added.append(obj)
        self.events.append(("add", type(obj).__name__))

    def flush(self):
        for obj in self.added:
            if isinstance(obj, Project) and obj.id is None:
                obj.id = PROJECT_ID
        self.events.append(("flush",))

    def commit(self):
        self.events.append(("commit",))

    def rollback(self):
        self.events.append(("rollback",))


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    projects_router.get_settings.cache_clear()
    monkeypatch.setattr(projects_router.storage_capacity_service, "check_free_disk_space", lambda: None)
    state = types.SimpleNamespace(balance=1, credits_needed=1, events=[], root=tmp_path, user_id=USER_ID)
    monkeypatch.setattr(
        projects_router.wallet_service,
        "get_or_create_wallet",
        lambda db, uid: types.SimpleNamespace(balance=state.balance),
    )
    monkeypatch.setattr(
        projects_router.cost_settings_service, "get_new_site_generation_credits", lambda db=None: state.credits_needed
    )
    monkeypatch.setattr(
        projects_router.tier_service,
        "get_enabled_tiers",
        lambda db=None: [types.SimpleNamespace(key="premium"), types.SimpleNamespace(key="pro")],
    )
    monkeypatch.setattr(
        projects_router, "enqueue", lambda db, task_name, payload: state.events.append(("enqueue", task_name, payload))
    )
    state.draft = _draft()
    state.session = FakeSession(state.events, objects={(ProjectDraft, DRAFT_ID): state.draft})

    def _get_db():
        yield state.session

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(
        id=state.user_id, is_admin=False, is_active=True
    )
    state.http = TestClient(app)
    try:
        yield state
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        projects_router.get_settings.cache_clear()


def _submit(env, **body):
    payload = {"draft_id": str(DRAFT_ID), "tos_accepted": True}
    payload.update(body)
    return env.http.post("/api/v1/projects/new-site", json=payload, headers={"user-agent": "new-site-test/1.0"})


def _write_draft_upload(env, role: str) -> str:
    folder = env.root / "drafts" / str(DRAFT_ID) / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"brand-{role}.png").write_bytes(_png())
    return f"uploads/brand-{role}.png"


def _only(env, model):
    found = [obj for obj in env.session.added if isinstance(obj, model)]
    assert len(found) == 1
    return found[0]


# --- happy path -------------------------------------------------------------


def test_new_site_submit_creates_project_and_enqueues_brief_stage(env):
    env.draft.selected_logo = _write_draft_upload(env, "logo")
    env.draft.selected_hero = _write_draft_upload(env, "hero")

    res = _submit(env)

    assert res.status_code == 202
    assert res.json() == {"project_id": str(PROJECT_ID), "status": "pending"}
    assert env.events == [
        ("refresh", "ProjectDraft", True),
        ("add", "Project"),
        ("flush",),
        ("add", "SubmissionLog"),
        ("commit",),
        ("enqueue", "build_brief_blueprint", {"project_id": str(PROJECT_ID), "tier_keys": ["premium", "pro"]}),
        ("commit",),
    ]
    project = _only(env, Project)
    assert project.kind == "new"
    assert project.source_url == "https://bloom.test/"
    assert project.user_id == USER_ID
    assert project.status == "pending"
    assert project.tos_accepted is True
    assert project.brand_draft_id == DRAFT_ID
    assert project.brand_logo_path == "brand_assets/brand-logo.png"
    assert project.brand_hero_path == "brand_assets/brand-hero.png"

    log = _only(env, SubmissionLog)
    assert log.url == f"new-site:{PROJECT_ID}"
    assert log.project_id == PROJECT_ID
    assert log.user_id == USER_ID
    assert log.user_agent == "new-site-test/1.0"
    assert log.tos_accepted is True

    assert env.draft.submitted_project_id == PROJECT_ID
    brand_dir = env.root / "projects" / str(PROJECT_ID) / "brand_assets"
    assert sorted(p.name for p in brand_dir.iterdir()) == ["brand-hero.png", "brand-logo.png"]
    # The draft's own files are left for the daily draft expiry.
    assert (env.root / "drafts" / str(DRAFT_ID) / "uploads" / "brand-logo.png").is_file()


def test_new_site_without_domain_or_images_has_null_url_and_no_brand_files(env):
    env.draft.answers = {key: value for key, value in ANSWERS.items() if key != "domain"}

    res = _submit(env)

    assert res.status_code == 202
    project = _only(env, Project)
    assert project.source_url is None
    assert project.brand_logo_path is None
    assert project.brand_hero_path is None
    assert _only(env, SubmissionLog).url == f"new-site:{PROJECT_ID}"
    assert not (env.root / "projects" / str(PROJECT_ID) / "brand_assets").exists()


def test_new_site_source_url_never_uses_placeholder_host(env):
    _submit(env)
    assert "example.invalid" not in (_only(env, Project).source_url or "")


def test_zero_credit_setting_allows_empty_wallet(env):
    env.balance = 0
    env.credits_needed = 0
    assert _submit(env).status_code == 202


# --- rejections: nothing written, nothing enqueued --------------------------


def _assert_nothing_written(env):
    assert not any(event[0] in ("add", "commit", "enqueue") for event in env.events)
    assert env.draft.submitted_project_id is None
    assert not (env.root / "projects").exists()


def test_missing_draft_is_404(env):
    res = env.http.post("/api/v1/projects/new-site", json={"draft_id": str(uuid.uuid4()), "tos_accepted": True})
    assert res.status_code == 404
    _assert_nothing_written(env)


def test_other_users_draft_is_404(env):
    env.user_id = OTHER_USER_ID
    assert _submit(env).status_code == 404
    _assert_nothing_written(env)


def test_already_submitted_draft_is_409(env):
    env.draft.submitted_project_id = uuid.uuid4()
    assert _submit(env).status_code == 409
    assert not any(event[0] in ("add", "commit", "enqueue") for event in env.events)


def test_expired_draft_is_410(env):
    env.draft.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    assert _submit(env).status_code == 410
    _assert_nothing_written(env)


def test_redesign_assets_draft_is_422(env):
    env.draft.kind = "redesign_assets"
    env.draft.answers = {}
    assert _submit(env).status_code == 422
    _assert_nothing_written(env)


@pytest.mark.parametrize("drop", ["business_name", "industry", "description", "services", "style_card"])
def test_incomplete_draft_is_422(env, drop):
    env.draft.answers = {key: value for key, value in ANSWERS.items() if key != drop}
    res = _submit(env)
    assert res.status_code == 422
    assert drop in res.json()["detail"]
    _assert_nothing_written(env)


def test_tos_not_accepted_is_422(env):
    assert _submit(env, tos_accepted=False).status_code == 422
    _assert_nothing_written(env)


def test_balance_below_new_site_credits_is_402(env):
    env.balance = 1
    env.credits_needed = 2
    res = _submit(env)
    assert res.status_code == 402
    assert res.json()["detail"] == "Insufficient credits to start a generation"
    _assert_nothing_written(env)


def test_low_disk_is_503(env, monkeypatch):
    def _full():
        raise projects_router.InsufficientDiskSpaceError("Not enough free disk space")

    monkeypatch.setattr(projects_router.storage_capacity_service, "check_free_disk_space", _full)
    assert _submit(env).status_code == 503
    _assert_nothing_written(env)


def test_bad_draft_id_is_422(env):
    res = env.http.post("/api/v1/projects/new-site", json={"draft_id": "../etc", "tos_accepted": True})
    assert res.status_code == 422
    _assert_nothing_written(env)


# --- credits_for_initial_generation -------------------------------------------


def test_initial_generation_credits_redesign_is_the_constant(monkeypatch):
    def _boom(db=None):
        raise AssertionError("a redesign must not read the new-site setting")

    monkeypatch.setattr(wallet_service.cost_settings_service, "get_new_site_generation_credits", _boom)
    project = types.SimpleNamespace(kind="redesign")
    assert wallet_service.credits_for_initial_generation(project, None) == wallet_service.GENERATION_SPEND_CREDITS


def test_initial_generation_credits_new_site_reads_setting(monkeypatch):
    seen = []

    def _setting(db=None):
        seen.append(db)
        return 4

    monkeypatch.setattr(wallet_service.cost_settings_service, "get_new_site_generation_credits", _setting)
    db = object()
    assert wallet_service.credits_for_initial_generation(types.SimpleNamespace(kind="new"), db) == 4
    assert seen == [db]


# --- null-URL project in the owner list, owner status and admin detail ------


def _new_project(**overrides) -> Project:
    fields = dict(
        id=PROJECT_ID,
        user_id=USER_ID,
        kind="new",
        source_url=None,
        status="ready",
        tos_accepted=True,
        created_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
        brand_assets_later=False,
    )
    fields.update(overrides)
    return Project(**fields)


def _blueprint() -> Blueprint:
    return Blueprint(project_id=PROJECT_ID, site_name="Bloom Bakery", colors={}, fonts={}, tone="warm", version=1)


@pytest.fixture
def read_env(monkeypatch):
    monkeypatch.setattr(
        projects_router.tier_service, "get_enabled_tiers", lambda db=None: [types.SimpleNamespace(key="pro")]
    )
    monkeypatch.setattr(projects_router.wallet_service, "purchased_download_tiers", lambda db, uid, ids: {})
    monkeypatch.setattr(projects_router.generation_status_service, "get_preview_tier_outcomes", lambda db, pid: {})
    monkeypatch.setattr(projects_router.tier_actions_service, "latest_page_count", lambda db, pid, kind=None: 3)
    monkeypatch.setattr(projects_router.tier_actions_service, "tier_actions", lambda db, project, tiers: {})
    user = types.SimpleNamespace(id=USER_ID, is_admin=False, is_active=True)
    state = types.SimpleNamespace(session=None, user=user)

    def _get_db():
        yield state.session

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: state.user
    state.http = TestClient(app)
    try:
        yield state
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.parametrize(
    "site_rows, expected", [([(PROJECT_ID, "Bloom Bakery")], "Bloom Bakery (new site)"), ([], "New site")]
)
def test_null_url_project_in_owner_list(read_env, site_rows, expected):
    read_env.session = FakeSession(
        [], rows={Project: [_new_project()], GenerationJob: []}, execute_rows=site_rows
    )
    res = read_env.http.get("/api/v1/projects")
    assert res.status_code == 200
    [item] = res.json()
    assert item["source_url"] == expected
    assert item["kind"] == "new"


class _CountingSession(FakeSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.execute_count = 0

    def execute(self, statement):
        self.execute_count += 1
        return super().execute(statement)


def test_owner_list_site_name_for_new_sites_one_query(read_env):
    other_id = uuid.UUID("44444444-4444-4444-4444-444444444444")
    redesign_id = uuid.UUID("55555555-5555-5555-5555-555555555555")
    projects = [
        _new_project(),
        _new_project(id=other_id, source_url="https://bloom.test/"),
        _new_project(id=redesign_id, kind="redesign", source_url="https://old.example/"),
    ]
    read_env.session = _CountingSession(
        [],
        rows={Project: projects, GenerationJob: []},
        execute_rows=[(PROJECT_ID, "Bloom Bakery"), (other_id, "Bloom Two"), (redesign_id, "Never used")],
    )
    res = read_env.http.get("/api/v1/projects")
    assert res.status_code == 200
    by_id = {item["project_id"]: item for item in res.json()}
    assert by_id[str(PROJECT_ID)]["site_name"] == "Bloom Bakery"
    assert by_id[str(PROJECT_ID)]["source_url"] == "Bloom Bakery (new site)"
    # A new site with a domain keeps its URL and still gets its name.
    assert by_id[str(other_id)]["site_name"] == "Bloom Two"
    assert by_id[str(other_id)]["source_url"] == "https://bloom.test/"
    # A redesign gets null and its URL unchanged.
    assert by_id[str(redesign_id)]["site_name"] is None
    assert by_id[str(redesign_id)]["source_url"] == "https://old.example/"
    assert read_env.session.execute_count == 1


def test_owner_list_of_redesigns_runs_no_site_name_query(read_env):
    project = _new_project(kind="redesign", source_url="https://old.example/")
    read_env.session = _CountingSession([], rows={Project: [project], GenerationJob: []})
    res = read_env.http.get("/api/v1/projects")
    assert res.status_code == 200
    [item] = res.json()
    assert item["site_name"] is None
    assert item["source_url"] == "https://old.example/"
    assert read_env.session.execute_count == 0


def test_null_url_project_status(read_env):
    project = _new_project()
    read_env.session = FakeSession(
        [], objects={(Project, PROJECT_ID): project}, rows={Blueprint: [_blueprint()], GenerationJob: []}
    )
    res = read_env.http.get(f"/api/v1/projects/{PROJECT_ID}")
    assert res.status_code == 200
    body = res.json()
    assert body["source_url"] == "Bloom Bakery (new site)"
    assert body["kind"] == "new"
    assert body["page_count"] == 3


def test_null_url_project_status_without_blueprint(read_env):
    read_env.session = FakeSession([], objects={(Project, PROJECT_ID): _new_project(status="pending")})
    res = read_env.http.get(f"/api/v1/projects/{PROJECT_ID}")
    assert res.status_code == 200
    assert res.json()["source_url"] == "New site"


def test_null_url_project_admin_detail(read_env, monkeypatch):
    owner = types.SimpleNamespace(id=USER_ID, email="owner@example.test")
    monkeypatch.setattr(
        admin_analytics_service,
        "get_project_detail",
        lambda db, pid: (_new_project(brand_draft_id=DRAFT_ID), owner, _blueprint(), [], {}),
    )
    monkeypatch.setattr(admin_projects_router.wallet_service, "download_charges_for_project", lambda db, pid: [])
    read_env.user = types.SimpleNamespace(id=USER_ID, is_admin=True, is_active=True)
    read_env.session = FakeSession([])
    res = read_env.http.get(f"/api/v1/admin/projects/{PROJECT_ID}")
    assert res.status_code == 200
    body = res.json()
    assert body["source_url"] == "Bloom Bakery (new site)"
    assert body["kind"] == "new"
