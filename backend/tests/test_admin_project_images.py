"""Phase 2 T8.4: GET /api/v1/admin/projects/{id}/brand-images and the admin
candidate image route (PRD-phase2 FR-P2-43, R2).

image_batches / brand_image_selections / project_drafts / token_usage_logs
are real SQLite tables (conftest's JSONB hook). Project is Postgres-only, so
the router's _load_project hook serves a stand-in object. No AI or HTTP calls.
"""

import types
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import BrandImageSelection, ImageBatch, ProjectDraft, TokenUsageLog, User
from app.routers.admin import project_images as router_mod
from app.schemas.admin.projects import AdminProjectDetailResponse

# Letters in the hex on purpose (SQLite NUMERIC affinity, see test_brand_swap_hook.py).
PID = uuid.UUID("abcdef12-3456-4789-8abc-def123456789")
DRAFT_ID = uuid.UUID("bcdefa12-3456-4789-8abc-def123456789")
BASE = f"/api/v1/admin/projects/{PID}/brand-images"
ANSWERS = {"business_name": "Acme Bakery", "industry": "bakery", "style_notes": "warm"}


def _png() -> bytes:
    out = BytesIO()
    Image.new("RGB", (40, 40), (10, 120, 10)).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            ProjectDraft.__table__,
            ImageBatch.__table__,
            BrandImageSelection.__table__,
            TokenUsageLog.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def _get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    with factory() as db:
        owner = User(email="owner@example.com", is_email_verified=True)
        db.add(owner)
        db.commit()
        owner_id = owner.id

    state = types.SimpleNamespace(
        factory=factory,
        owner=owner_id,
        project=types.SimpleNamespace(id=PID, user_id=owner_id, kind="redesign", brand_draft_id=None, deleted_at=None),
        root=tmp_path / "projects" / str(PID),
    )
    monkeypatch.setattr(router_mod, "_load_project", lambda db, pid: state.project if pid == PID else None)
    app.dependency_overrides[get_db] = _get_db
    _login(admin=True)
    yield state
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)
    get_settings.cache_clear()


def _login(admin: bool):
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(
        id=uuid.uuid4(), is_admin=admin, is_active=True
    )


@pytest.fixture
def client(env):
    return TestClient(app)


def _add_row(state, tier="pro", run_number=1, role="logo", status="succeeded", candidates=None, **fields):
    if candidates is None:
        folder = state.root / "brand_candidates" / tier / str(run_number)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{role}-a.png").write_bytes(_png())
        candidates = [
            {
                "id": f"r{run_number}-{role}-a",
                "path": f"brand_candidates/{tier}/{run_number}/{role}-a.png",
                "passed": True,
                "qc": {"checked": True, "score_1_5": 4, "has_text": False},
            }
        ]
    with state.factory() as db:
        row = ImageBatch(
            id=uuid.uuid4(), user_id=state.owner, project_id=PID, tier=tier, run_number=run_number, role=role,
            status=status, candidates=candidates, quoted_credits=fields.get("quoted_credits", 0),
            is_free=fields.get("is_free", False), charged_credits=fields.get("charged_credits", 0),
            error=fields.get("error"), created_at=fields.get("created_at", datetime.now(timezone.utc)),
            finished_at=fields.get("finished_at"),
        )
        db.add(row)
        db.commit()
        return row.id


def _usage(state, purpose, cost, project_id=PID):
    with state.factory() as db:
        db.add(TokenUsageLog(project_id=project_id, user_id=state.owner, job_id=None, model_name="m", purpose=purpose,
                             prompt_tokens=1, completion_tokens=1, cost_estimate_usd=cost))
        db.commit()


# --- permissions --------------------------------------------------------------


@pytest.mark.parametrize("path", [BASE, f"/api/v1/admin/projects/{PID}/tiers/pro/brand-images/r1-logo-a"])
def test_routes_are_admin_only(env, client, path):
    _add_row(env)
    _login(admin=False)
    assert client.get(path).status_code == 403
    _login(admin=True)
    assert client.get(path).status_code == 200


def test_unknown_or_invalid_project_is_404(env, client):
    assert client.get(f"/api/v1/admin/projects/{uuid.uuid4()}/brand-images").status_code == 404
    assert client.get("/api/v1/admin/projects/not-a-uuid/brand-images").status_code == 404


# --- GET --------------------------------------------------------------------------


def test_redesign_without_runs_has_empty_lists_and_zero_cost(env, client):
    _usage(env, "generation", 1.5)  # generation usage is not an image cost
    body = client.get(BASE).json()
    assert body["project_id"] == str(PID) and body["kind"] == "redesign"
    assert body["brief"] is None and body["tiers"] == []
    assert body["image_costs"] == [
        {"purpose": "image_generation", "cost_usd": 0.0, "call_count": 0},
        {"purpose": "image_qc", "cost_usd": 0.0, "call_count": 0},
        {"purpose": "image_moderation", "cost_usd": 0.0, "call_count": 0},
    ]
    assert body["image_cost_total_usd"] == 0.0


def test_new_site_with_brief_and_two_runs_one_included_one_paid(env, client):
    env.project.kind, env.project.brand_draft_id = "new", DRAFT_ID
    created = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    with env.factory() as db:
        db.add(ProjectDraft(id=DRAFT_ID, user_id=env.owner, kind="new", answers=ANSWERS, created_at=created,
                            expires_at=created + timedelta(days=7), submitted_project_id=PID))
        db.commit()
    done = datetime.now(timezone.utc)
    logo1 = _add_row(env, run_number=1, role="logo", is_free=True, finished_at=done)
    _add_row(env, run_number=1, role="hero", is_free=True, finished_at=done)
    _add_row(env, run_number=1, role="section", is_free=True, finished_at=done)
    _add_row(env, run_number=2, role="logo", quoted_credits=2, charged_credits=2, finished_at=done)
    _add_row(env, run_number=2, role="hero", status="failed", candidates=[], quoted_credits=2,
             error="no candidate passed QC", finished_at=done)
    with env.factory() as db:
        db.add(BrandImageSelection(project_id=PID, tier="pro", role="logo", batch_id=logo1, candidate_id="r1-logo-a",
                                   version=1, details={"dirs": {"preview": "applied", "full": "not_used"}}))
        db.commit()

    body = client.get(BASE).json()

    assert body["kind"] == "new"
    assert body["brief"]["draft_id"] == str(DRAFT_ID) and body["brief"]["answers"] == ANSWERS
    assert body["brief"]["created_at"].startswith("2026-11-20T09:00")
    [tier] = body["tiers"]
    assert tier["tier"] == "pro" and tier["status"] == "succeeded"
    run2, run1 = tier["runs"]
    assert (run1["run_number"], run1["included"], run1["charged_credits"]) == (1, True, 0)
    assert run1["roles"] == {"logo": "succeeded", "hero": "succeeded", "section": "succeeded"}
    assert run1["finished_at"] is not None
    assert (run2["run_number"], run2["included"], run2["charged_credits"], run2["quoted_credits"]) == (2, False, 2, 2)
    assert run2["roles"] == {"logo": "succeeded", "hero": "failed"}
    assert run2["errors"] == {"hero": "no candidate passed QC"}
    by_id = {c["candidate_id"]: c for c in run1["candidates"]}
    assert by_id["r1-logo-a"]["applied"] is True and by_id["r1-hero-a"]["applied"] is False
    assert by_id["r1-logo-a"]["qc"] == {"checked": True, "score_1_5": 4, "has_text": False}
    assert by_id["r1-logo-a"]["image_url"] == f"/api/v1/admin/projects/{PID}/tiers/pro/brand-images/r1-logo-a"
    assert by_id["r1-section-a"]["role"] == "section"
    assert [c["applied"] for c in run2["candidates"]] == [False]
    # T11.1: the hero rows above are legacy history (kept in the run list
    # without errors); the selections list is logo only.
    assert tier["selections"] == [
        {"role": "logo", "candidate_id": "r1-logo-a", "batch_id": str(logo1), "version": 1, "applied_at": None,
         "dirs": {"preview": "applied", "full": "not_used"}},
    ]


def test_new_site_without_a_draft_has_no_brief(env, client):
    env.project.kind = "new"
    assert client.get(BASE).json()["brief"] is None


def test_redesign_never_shows_a_draft_even_if_one_points_at_it(env, client):
    with env.factory() as db:
        db.add(ProjectDraft(id=DRAFT_ID, user_id=env.owner, kind="new", answers=ANSWERS,
                            expires_at=datetime.now(timezone.utc), submitted_project_id=PID))
        db.commit()
    assert client.get(BASE).json()["brief"] is None


def test_stale_run_shows_as_failed_without_writing(env, client):
    old = datetime.now(timezone.utc) - timedelta(hours=3)
    _add_row(env, run_number=1, role="logo", status="running", candidates=[], created_at=old)
    _add_row(env, run_number=1, role="hero", status="queued", candidates=[], created_at=old)
    _add_row(env, tier="premium", run_number=1, role="logo", status="running", candidates=[])

    tiers = {t["tier"]: t for t in client.get(BASE).json()["tiers"]}

    assert tiers["pro"]["status"] == "failed"
    assert tiers["pro"]["runs"][0]["roles"] == {"logo": "failed", "hero": "failed"}
    assert tiers["premium"]["status"] == "running"  # fresh, not stale
    with env.factory() as db:
        assert sorted(r.status for r in db.query(ImageBatch).filter(ImageBatch.tier == "pro")) == ["queued", "running"]


def test_image_costs_are_summed_by_purpose_for_this_project_only(env, client):
    _usage(env, "image_generation", 0.04)
    _usage(env, "image_generation", 0.06)
    _usage(env, "image_qc", 0.002)
    _usage(env, "image_moderation", 0.0001)
    _usage(env, "generation", 2.0)
    _usage(env, "seo", 1.0)
    _usage(env, "image_generation", 9.0, project_id=uuid.uuid4())

    body = client.get(BASE).json()

    costs = {c["purpose"]: (round(c["cost_usd"], 6), c["call_count"]) for c in body["image_costs"]}
    assert costs == {"image_generation": (0.1, 2), "image_qc": (0.002, 1), "image_moderation": (0.0001, 1)}
    assert round(body["image_cost_total_usd"], 6) == 0.1021


def _run_usage(state, purpose, cost, tier, run_number):
    with state.factory() as db:
        db.add(TokenUsageLog(project_id=PID, user_id=state.owner, job_id=None, model_name="m", purpose=purpose,
                             prompt_tokens=1, completion_tokens=1, cost_estimate_usd=cost, tier=tier,
                             run_number=run_number))
        db.commit()


def test_each_run_shows_its_own_image_cost(env, client):
    """T3.14: usage rows carry the run's tier / run_number."""
    _add_row(env, run_number=1, role="logo")
    _add_row(env, run_number=2, role="logo")
    _add_row(env, tier="premium", run_number=1, role="logo")
    _run_usage(env, "image_generation", 0.12, "pro", 1)
    _run_usage(env, "image_qc", 0.003, "pro", 1)
    _run_usage(env, "image_moderation", 0.0001, "pro", 1)
    _run_usage(env, "image_generation", 0.08, "pro", 2)
    _run_usage(env, "image_generation", 0.04, "premium", 1)
    _run_usage(env, "generation", 3.0, "pro", 1)  # not an image purpose
    _usage(env, "image_generation", 0.5)  # recorded before T3.14: project-level only

    body = client.get(BASE).json()

    runs = {(t["tier"], r["run_number"]): r["image_cost_usd"] for t in body["tiers"] for r in t["runs"]}
    assert {k: round(v, 6) for k, v in runs.items()} == {("pro", 1): 0.1231, ("pro", 2): 0.08, ("premium", 1): 0.04}
    assert round(body["image_cost_total_usd"], 6) == round(0.1231 + 0.08 + 0.04 + 0.5, 6)


def test_run_without_attributed_usage_has_no_cost(env, client):
    _add_row(env, run_number=1, role="logo")
    _usage(env, "image_generation", 0.5)
    [tier] = client.get(BASE).json()["tiers"]
    assert tier["runs"][0]["image_cost_usd"] is None


# --- candidate image ------------------------------------------------------------------


def test_serves_a_passed_candidate_of_any_tier(env, client):
    _add_row(env, tier="premium")
    resp = client.get(f"/api/v1/admin/projects/{PID}/tiers/premium/brand-images/r1-logo-a")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.content == (env.root / "brand_candidates" / "premium" / "1" / "logo-a.png").read_bytes()


def test_serve_refuses_unknown_wrong_tier_failed_and_outside_candidates(env, client):
    _add_row(env)
    (env.root / "secret.png").write_bytes(_png())
    _add_row(env, run_number=2, candidates=[{"id": "escape", "path": "secret.png", "passed": True}])
    _add_row(env, run_number=3, role="hero", status="running")
    base = f"/api/v1/admin/projects/{PID}/tiers"
    for tier, cid in (("pro", "nope"), ("pro", "bad.id"), ("pro", "escape"), ("pro", "r3-hero-a"),
                      ("premium", "r1-logo-a"), ("..", "r1-logo-a")):
        assert client.get(f"{base}/{tier}/brand-images/{cid}").status_code == 404, (tier, cid)


# --- existing detail response untouched --------------------------------------------------


def test_existing_admin_project_detail_schema_is_unchanged():
    assert set(AdminProjectDetailResponse.model_fields) == {
        "project_id", "source_url", "kind", "status", "rejection_reason", "owner_email", "owner_id", "created_at",
        "blueprint", "generation_jobs", "paid_tiers", "deleted_at", "deleted_by_email", "deletion_reason",
        "previews_expired_at", "brand_logo_path", "brand_hero_path", "brand_assets_later",
    }


def test_admin_sees_which_section_slots_were_auto_applied(env, client):
    """T9.3a: `applied_slot` from the section row; null for unplaced and for logo / hero."""
    env.project.kind = "new"
    folder = env.root / "brand_candidates" / "pro" / "1"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "section-a.png").write_bytes(_png())
    (folder / "section-b.png").write_bytes(_png())
    _add_row(env, run_number=1, role="logo")
    _add_row(env, run_number=1, role="section", candidates=[
        {"id": "r1-section-a", "path": "brand_candidates/pro/1/section-a.png", "passed": True, "qc": {},
         "applied_slot": 2},
        {"id": "r1-section-b", "path": "brand_candidates/pro/1/section-b.png", "passed": True, "qc": {}},
    ])

    [tier] = client.get(BASE).json()["tiers"]
    by_id = {c["candidate_id"]: c for c in tier["runs"][0]["candidates"]}
    assert by_id["r1-section-a"]["applied_slot"] == 2
    assert by_id["r1-section-b"]["applied_slot"] is None
    assert by_id["r1-logo-a"]["applied_slot"] is None
