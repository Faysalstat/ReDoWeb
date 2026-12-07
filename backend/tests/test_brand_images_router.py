"""Phase 2 T3.11: routers/brand_images.py (list / serve / select), the
additive tier_actions fields, and the preview route's deny-list for
brand_candidates/ and brand_swap/ (PRD-phase2 R2 FR-P2-46/49/50/55).

image_batches / brand_image_selections / the ledger are real SQLite tables
(conftest's JSONB hook). Project is Postgres-only, so the router's
_fetch_project hook serves a stand-in object and the real ownership /
deleted_at / purchase checks run on it. Tier lookup and GenerationJob
queries are faked. No AI or HTTP calls.
"""

import types
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import BrandImageSelection, CostSetting, CreditTransaction, CreditWallet, ImageBatch, User
from app.rate_limit import limiter
from app.routers import brand_images as router_mod
from app.schemas.project import ProjectTierActions
from app.services import (
    brand_images_service,
    brand_swap_service,
    preview_service,
    tier_actions_service,
    tier_service,
    wallet_service,
)

# Letters in the hex on purpose: an all-digit UUID becomes a float under
# SQLite's NUMERIC affinity (see test_brand_swap_hook.py).
PID = uuid.UUID("abcdef12-3456-4789-8abc-def123456789")
TIER = "pro"
ORIGINAL_INDEX = (
    '<html><head></head><body><img src="images/logo.png" alt="Acme" width="120" height="40">'
    "<h1>Hi</h1></body></html>"
)
BASE = f"/api/v1/projects/{PID}/tiers/{TIER}/brand-images"


def _png(size=(80, 40), color=(10, 120, 10)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def storage(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


@pytest.fixture
def env(storage, monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            CreditWallet.__table__,
            CreditTransaction.__table__,
            CostSetting.__table__,
            ImageBatch.__table__,
            BrandImageSelection.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    statements: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda conn, cur, stmt, *a: statements.append(stmt))

    def _get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    with factory() as db:
        me = User(email="me@example.com", is_email_verified=True)
        other = User(email="other@example.com", is_email_verified=True)
        db.add_all([me, other])
        db.commit()
        me_id, other_id = me.id, other.id

    state = types.SimpleNamespace(
        factory=factory,
        statements=statements,
        me=me_id,
        other=other_id,
        jobs={},
        recent_running=False,
        project=types.SimpleNamespace(
            id=PID,
            user_id=me_id,
            deleted_at=None,
            status="ready",
            updated_at=datetime.now(timezone.utc) - timedelta(days=2),
            kind="redesign",
        ),
        root=storage / "projects" / str(PID),
    )
    monkeypatch.setattr(router_mod, "_fetch_project", lambda db, pid: state.project if pid == PID else None)
    monkeypatch.setattr(
        tier_service, "get_tier", lambda key, db=None: types.SimpleNamespace(is_active=True) if key == TIER else None
    )
    monkeypatch.setattr(tier_actions_service, "latest_job", lambda db, pid, tier, scope: state.jobs.get(scope))
    monkeypatch.setattr(brand_images_service, "has_recent_running_job", lambda db, pid, now: state.recent_running)

    def tier_lock(db, project_id, tier):
        statements.append(f"TIER_LOCK {project_id} {tier}")

    monkeypatch.setattr(brand_swap_service, "tier_lock", tier_lock)
    monkeypatch.setattr(limiter, "enabled", False)
    app.dependency_overrides[get_db] = _get_db
    _login(me_id)
    _site(state.root)
    yield state
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)


def _login(user_id):
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id=user_id, is_admin=False)


def _site(root):
    (root / "generated" / TIER / "images").mkdir(parents=True)
    (root / "generated" / TIER / "index.html").write_text(ORIGINAL_INDEX, encoding="utf-8")
    (root / "generated" / TIER / "images" / "logo.png").write_bytes(_png((120, 40), (200, 0, 0)))
    (root / "metadata.json").write_text("{}", encoding="utf-8")
    (root / "blueprint").mkdir()
    (root / "blueprint" / "blueprint.json").write_text('{"meta": {"logo": "snapshot/assets/logo.png"}}')


def _purchase(state, tier=TIER):
    with state.factory() as db:
        wallet = wallet_service.get_or_create_wallet(db, state.me)
        wallet.balance += 60
        wallet_service.spend(db, state.me, 60, "download_spend", idempotency_key=wallet_service.download_spend_key(PID, tier))
        db.commit()


def _add_run(state, run_number=1, status="succeeded", role="logo", candidates=None, **fields):
    folder = state.root / "brand_candidates" / TIER / str(run_number)
    folder.mkdir(parents=True, exist_ok=True)
    if candidates is None:
        (folder / f"{role}-a.png").write_bytes(_png())
        (folder / f"{role}-b.png").write_bytes(_png((40, 40)))
        candidates = [
            {"id": f"{role}{run_number}a", "path": f"brand_candidates/{TIER}/{run_number}/{role}-a.png", "passed": True, "qc": {"score": 8}},
            {"id": f"{role}{run_number}b", "path": f"brand_candidates/{TIER}/{run_number}/{role}-b.png", "passed": False, "qc": {"score": 2}},
        ]
    with state.factory() as db:
        batch = ImageBatch(
            id=uuid.uuid4(), user_id=state.me, project_id=PID, tier=TIER, run_number=run_number, role=role,
            status=status, candidates=candidates, quoted_credits=fields.get("quoted_credits", 0),
            is_free=fields.get("is_free", run_number == 1), charged_credits=fields.get("charged_credits", 0),
        )
        db.add(batch)
        db.commit()
        return batch.id


def _index(state, sub=""):
    return (state.root / "generated" / TIER / sub / "index.html").read_text(encoding="utf-8")


@pytest.fixture
def client(env):
    return TestClient(app)


# --- owner / deleted_at / purchase gating ---------------------------------------


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("get", BASE, None),
        ("get", f"{BASE}/logo1a", None),
        ("post", f"{BASE}/select", {"role": "logo", "candidate_id": "logo1a"}),
    ],
)
def test_routes_are_owner_only_and_hide_deleted_and_need_a_purchase(env, client, method, path, body):
    _add_run(env)
    call = lambda: getattr(client, method)(path, **({"json": body} if body else {}))  # noqa: E731

    assert call().status_code == 403  # mine, not purchased
    _purchase(env)
    _login(env.other)
    assert call().status_code == 404  # not mine
    _login(env.me)
    env.project.deleted_at = datetime.now(timezone.utc)
    assert call().status_code == 404  # admin-deleted
    env.project.deleted_at = None
    assert call().status_code == 200
    assert client.get(f"/api/v1/projects/not-a-uuid/tiers/{TIER}/brand-images").status_code == 404
    assert client.get(f"/api/v1/projects/{uuid.uuid4()}/tiers/{TIER}/brand-images").status_code == 404
    assert client.get(f"/api/v1/projects/{PID}/tiers/basic/brand-images").status_code == 400


def test_expired_previews_keep_a_purchased_tier(env, client):
    _purchase(env)
    env.project.previews_expired_at = datetime.now(timezone.utc)
    assert client.get(BASE).status_code == 200


# --- GET list ---------------------------------------------------------------------


def test_list_shows_runs_candidates_selection_quote_and_v(env, client):
    _purchase(env)
    _add_run(env, 1)
    _add_run(env, 1, role="section")
    _add_run(env, 2, status="running", candidates=[], quoted_credits=2, is_free=False)

    body = client.get(BASE).json()

    assert body["status"] == "running" and body["run_active"] is True
    assert body["next_run_credits"] == 2 and body["next_run_included"] is False
    assert body["v"] == 0
    assert body["selections"] == [
        {"role": "logo", "candidate_id": None, "batch_id": None, "version": 0, "applied_at": None, "dirs": {},
         "original_image_url": f"{BASE}/original/logo"},
    ]
    assert "hero_enabled" not in body  # T11.1: the field went with the setting
    assert [r["run_number"] for r in body["runs"]] == [2, 1]
    run1 = body["runs"][1]
    assert run1["status"] == "succeeded" and run1["included"] is True
    assert run1["roles"] == {"logo": "succeeded", "section": "succeeded"}
    by_id = {c["candidate_id"]: c for c in run1["candidates"]}
    assert by_id["logo1a"]["image_url"] == f"{BASE}/logo1a" and by_id["logo1a"]["qc"] == {"score": 8}
    assert by_id["logo1b"]["passed"] is False and by_id["logo1b"]["image_url"] is None
    assert body["runs"][0]["roles"] == {"logo": "running"} and body["runs"][0]["quoted_credits"] == 2


def test_list_with_no_run_quotes_the_included_run(env, client):
    _purchase(env)
    body = client.get(BASE).json()
    assert body["status"] == "none" and body["run_active"] is False
    assert body["next_run_credits"] == 0 and body["next_run_included"] is True
    assert body["runs"] == []


def test_legacy_hero_rows_are_ignored_by_get_serve_and_select(env, client):
    """T11.1: image_batches / brand_image_selections rows with the old
    "hero" role stay in the DB (no data migration) and the owner routes
    ignore them: no 500, not listed, not served, not switchable."""
    _purchase(env)
    _add_run(env, 1)
    hero_batch = _add_run(env, 1, role="hero")
    _add_run(env, 2, role="hero", is_free=False)  # a run with only a legacy hero row
    with env.factory() as db:
        db.add(BrandImageSelection(project_id=PID, tier=TIER, role="hero", batch_id=hero_batch,
                                   candidate_id="hero1a", version=3, original_ref="hero.png"))
        db.commit()

    resp = client.get(BASE)

    assert resp.status_code == 200
    body = resp.json()
    assert [s["role"] for s in body["selections"]] == ["logo"]
    assert [r["run_number"] for r in body["runs"]] == [1]
    assert body["runs"][0]["roles"] == {"logo": "succeeded"}
    assert {c["role"] for c in body["runs"][0]["candidates"]} == {"logo"}
    assert body["status"] == "succeeded"
    assert client.get(f"{BASE}/hero1a").status_code == 404
    assert client.get(f"{BASE}/original/hero").status_code == 404
    assert client.post(f"{BASE}/select", json={"role": "hero", "candidate_id": "hero1a"}).status_code == 422
    assert client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "hero1a"}).status_code == 404
    assert _index(env) == ORIGINAL_INDEX


# --- serve ------------------------------------------------------------------------


def test_serve_returns_a_passed_candidate_with_its_content_type(env, client):
    _purchase(env)
    _add_run(env)
    resp = client.get(f"{BASE}/logo1a")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.content == (env.root / "brand_candidates" / TIER / "1" / "logo-a.png").read_bytes()


def test_serve_refuses_failed_unknown_unfinished_and_outside_candidates(env, client):
    _purchase(env)
    _add_run(env)
    (env.root / "secret.png").write_bytes(_png())
    _add_run(env, 2, candidates=[{"id": "escape", "path": "secret.png", "passed": True}])
    _add_run(env, 3, status="running", role="hero")
    for cid in ("logo1b", "nope", "bad.id", "escape", "hero3a"):
        assert client.get(f"{BASE}/{cid}").status_code == 404, cid


# --- select -----------------------------------------------------------------------


def test_select_applies_switches_and_restores_original(env, client):
    _purchase(env)
    _add_run(env)
    _add_run(env, 2, is_free=False)

    body = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"}).json()
    assert 'src="images/brand-logo.png"' in _index(env) and body["v"] == 1
    assert body["selections"][0]["candidate_id"] == "logo1a" and body["selections"][0]["dirs"] == {"preview": "applied"}

    body = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo2a"}).json()
    assert body["selections"][0]["candidate_id"] == "logo2a" and body["v"] == 2

    body = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": None}).json()
    assert _index(env) == ORIGINAL_INDEX
    assert body["selections"][0]["candidate_id"] is None and body["v"] == 3

    # Original again: nothing to undo, nothing written.
    body = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": None}).json()
    assert body["v"] == 3


def test_select_logs_one_image_gen_applied_per_switch(env, client, caplog):
    """T3.5: one `image_gen.applied` per successful switch, after the commit;
    none for a no-op Original or a refused / failed select."""
    import logging

    caplog.set_level(logging.INFO)
    _purchase(env)
    _add_run(env)

    def applied():
        return [r for r in caplog.records if getattr(r, "event", None) == "image_gen.applied"]

    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"})
    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": None})
    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": None})  # no-op
    # T11.1: hero is no longer a switchable role.
    assert client.post(f"{BASE}/select", json={"role": "hero", "candidate_id": None}).status_code == 422
    assert client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1b"}).status_code == 404

    events = applied()
    assert [(r.role, r.candidate_id, r.version) for r in events] == [("logo", "logo1a", 1), ("logo", "original", 2)]
    for r in events:
        assert (r.project_id, r.tier, r.user_id) == (str(PID), TIER, str(env.me))


def test_select_original_without_any_switch_writes_nothing(env, client):
    _purchase(env)
    resp = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": None})
    assert resp.status_code == 200 and resp.json()["v"] == 0
    with env.factory() as db:
        assert db.query(BrandImageSelection).count() == 0
    assert _index(env) == ORIGINAL_INDEX


def test_select_refuses_bad_role_failed_or_other_role_candidate(env, client):
    _purchase(env)
    _add_run(env)
    _add_run(env, 1, role="section")
    for role in ("section", "hero"):  # T11.1: logo is the only switchable role
        assert client.post(f"{BASE}/select", json={"role": role, "candidate_id": "logo1a"}).status_code == 422
    for role, cid in (("logo", "logo1b"), ("logo", "section1a"), ("logo", "../../x")):
        assert client.post(f"{BASE}/select", json={"role": role, "candidate_id": cid}).status_code == 404
    assert _index(env) == ORIGINAL_INDEX
    with env.factory() as db:
        assert db.query(BrandImageSelection).count() == 0


@pytest.mark.parametrize("cause", ["full_site", "seo", "recent_running_job", "project_busy"])
def test_select_is_409_while_a_build_may_be_writing(env, client, cause):
    _purchase(env)
    _add_run(env)
    if cause in ("full_site", "seo"):
        env.jobs[cause] = types.SimpleNamespace(overall_status="running")
    elif cause == "recent_running_job":
        env.recent_running = True
    else:
        env.project.status, env.project.updated_at = "generating", datetime.now(timezone.utc)

    resp = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"})

    assert resp.status_code == 409
    assert _index(env) == ORIGINAL_INDEX
    with env.factory() as db:
        assert db.query(BrandImageSelection).count() == 0


def test_select_takes_the_tier_lock_before_any_selection_or_batch_query(env, client):
    _purchase(env)
    _add_run(env)
    env.statements.clear()
    assert client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"}).status_code == 200
    lock = next(i for i, s in enumerate(env.statements) if s.startswith("TIER_LOCK"))
    assert env.statements[lock] == f"TIER_LOCK {PID} {TIER}"
    brand = [i for i, s in enumerate(env.statements) if "brand_image_selections" in s or "image_batches" in s]
    assert brand and lock < brand[0]


def test_failed_apply_rolls_back_the_selection(env, client, monkeypatch):
    _purchase(env)
    _add_run(env)

    def boom(*a, **k):
        raise brand_swap_service.BrandSwapError("Unsupported candidate file.")

    monkeypatch.setattr(brand_swap_service, "apply_selection", boom)
    assert client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"}).status_code == 404
    with env.factory() as db:
        assert db.query(BrandImageSelection).count() == 0


# --- applied logo for the ZIP -----------------------------------------------------


def test_applied_logo_file_follows_the_selection(env, client):
    with env.factory() as db:
        assert brand_images_service.applied_logo_file(db, env.root, PID, TIER) is None  # no candidates dir
    _purchase(env)
    _add_run(env)
    with env.factory() as db:
        assert brand_images_service.applied_logo_file(db, env.root, PID, TIER) is None  # nothing selected
    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"})
    with env.factory() as db:
        path = brand_images_service.applied_logo_file(db, env.root, PID, TIER)
        assert path == (env.root / "brand_candidates" / TIER / "1" / "logo-a.png").resolve()
    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": None})
    with env.factory() as db:
        assert brand_images_service.applied_logo_file(db, env.root, PID, TIER) is None


def test_applied_logo_returns_the_contained_kit_files_only(env, client):
    """T10.7b: the ZIP's kit comes from the candidate record's variants,
    known keys only, each inside brand_candidates/{tier}/ with its suffix."""
    _purchase(env)
    folder = env.root / "brand_candidates" / TIER / "1"
    folder.mkdir(parents=True)
    rel = f"brand_candidates/{TIER}/1"
    for name in ("k.png", "k.svg", "k-black.svg", "k-lockup-dark.png"):
        (folder / name).write_bytes(_png() if name.endswith(".png") else b"<svg/>")
    (env.root / "evil.svg").write_bytes(b"<svg/>")
    variants = {"symbol_png": f"{rel}/k.png", "symbol_svg": f"{rel}/k.svg", "black_svg": f"{rel}/k-black.svg",
                "white_svg": "evil.svg", "lockup_dark_svg": f"{rel}/k-lockup-dark.png",
                "lockup_light_svg": f"{rel}/missing.svg", "other": f"{rel}/k.svg"}
    _add_run(env, candidates=[{"id": "kit1", "path": f"{rel}/k.png", "passed": True, "qc": {},
                               "variants": variants}])
    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "kit1"})
    with env.factory() as db:
        logo = brand_images_service.applied_logo(db, env.root, PID, TIER)
    assert logo.path == (folder / "k.png").resolve()
    assert logo.variants == {k: (folder / v).resolve() for k, v in
                             (("symbol_png", "k.png"), ("symbol_svg", "k.svg"), ("black_svg", "k-black.svg"))}


# --- tier_actions (additive) --------------------------------------------------------


def _rows(*statuses, role="logo", created_at=None):
    return [types.SimpleNamespace(status=s, role=role, created_at=created_at) for s in statuses]


@pytest.mark.parametrize(
    "statuses, expected",
    [
        ((), "none"),
        (("queued",), "running"),
        (("succeeded", "running"), "running"),
        (("succeeded", "failed"), "succeeded"),
        (("failed", "refused"), "failed"),
    ],
)
def test_brand_images_status(statuses, expected):
    assert tier_actions_service.brand_images_status(_rows(*statuses)) == expected


def test_tier_actions_adds_brand_images_fields_and_keeps_the_rest(env):
    _add_run(env, 1, status="failed", candidates=[])
    _add_run(env, 2, status="succeeded")
    with env.factory() as db:
        before = tier_actions_service.tier_actions(db, env.project, [TIER, "premium"])
        _purchase(env)
        after = tier_actions_service.tier_actions(db, env.project, [TIER, "premium"])

    legacy = {
        "full_site_status": "none",
        "full_site_failure_reason": None,
        "seo_available": True,
        "seo_status": "none",
        "seo_failure_reason": None,
        "seo_progress": None,
    }
    for actions in (before, after):
        for tier in (TIER, "premium"):
            assert {k: v for k, v in actions[tier].__dict__.items() if k in legacy} == legacy
    assert (before[TIER].brand_images_available, before[TIER].brand_images_status) == (False, "none")
    assert (after[TIER].brand_images_available, after[TIER].brand_images_status) == (True, "succeeded")
    assert (after["premium"].brand_images_available, after["premium"].brand_images_status) == (False, "none")


def test_project_tier_actions_schema_keeps_old_fields_and_defaults():
    dumped = ProjectTierActions().model_dump()
    assert dumped == {
        "full_site_status": "none",
        "full_site_failure_reason": None,
        "seo_available": False,
        "seo_status": "none",
        "seo_failure_reason": None,
        "seo_progress": None,
        "brand_images_available": False,
        "brand_images_status": "none",
    }


# --- preview route deny-list (FR-P2-55) ----------------------------------------------


@pytest.mark.parametrize("folder", ["brand_candidates", "brand_swap"])
def test_preview_token_route_refuses_brand_folders(env, client, folder):
    target = env.root / folder / TIER / "1" / "file.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_png())
    token = preview_service.mint_preview_token(str(PID))

    resp = client.get(f"/api/v1/preview/{PID}/{folder}/{TIER}/1/file.png", params={"preview_token": token})
    assert resp.status_code == 403
    ok = client.get(f"/api/v1/preview/{PID}/generated/{TIER}/images/logo.png", params={"preview_token": token})
    assert ok.status_code == 200


@pytest.mark.parametrize(
    "rel",
    ["brand_candidates/pro/1/a.png", "brand_swap/pro/logo.json", "generated/../brand_swap/pro/logo.json", "Brand_Candidates/x.png"],
)
def test_resolve_safe_path_refuses_brand_folders(env, rel):
    with pytest.raises(preview_service.PreviewPathError):
        preview_service.resolve_safe_path(str(PID), rel)


def test_resolve_safe_path_still_serves_output_files(env):
    path = preview_service.resolve_safe_path(str(PID), "generated/pro/index.html")
    assert path == (env.root / "generated" / "pro" / "index.html").resolve()


# --- POST start (T3.12) ---------------------------------------------------------


@pytest.fixture
def start_env(env, monkeypatch):
    """start_run's project row lock is faked (projects can't be created in
    SQLite); enqueue is captured instead of writing a queued_jobs row."""
    from app.services import cost_settings_service, image_credit_service

    env.enqueued = []
    monkeypatch.setattr(image_credit_service, "_lock_project", lambda db, pid: env.project)
    monkeypatch.setattr(router_mod, "enqueue", lambda db, task, payload: env.enqueued.append((task, payload)))
    return env


def _batches(state, run_number=None):
    with state.factory() as db:
        rows = db.query(ImageBatch).filter(ImageBatch.project_id == PID).all()
        return [r for r in rows if run_number is None or r.run_number == run_number]


def test_start_needs_owner_purchase_active_tier_and_not_deleted(start_env, client):
    assert client.post(BASE).status_code == 403
    _purchase(start_env)
    _login(start_env.other)
    assert client.post(BASE).status_code == 404
    _login(start_env.me)
    start_env.project.deleted_at = datetime.now(timezone.utc)
    assert client.post(BASE).status_code == 404
    start_env.project.deleted_at = None
    assert client.post(f"/api/v1/projects/{PID}/tiers/basic/brand-images").status_code == 400
    assert client.post(f"/api/v1/projects/{uuid.uuid4()}/tiers/{TIER}/brand-images").status_code == 404
    assert _batches(start_env) == [] and start_env.enqueued == []


def test_start_first_run_is_included_and_enqueues_the_task(start_env, client):
    _purchase(start_env)
    resp = client.post(BASE, json={})
    assert resp.status_code == 200
    assert resp.json() == {"run_number": 1, "quoted_credits": 0}
    assert start_env.enqueued == [("run_brand_images", {"project_id": str(PID), "tier": TIER, "run_number": 1})]
    rows = _batches(start_env, 1)
    assert [r.role for r in rows] == ["logo"]  # redesign: no section row, never a hero row (T11.1)
    assert {r.status for r in rows} == {"queued"} and {r.quoted_credits for r in rows} == {0}


def test_start_never_creates_a_hero_row(start_env, client):
    """T11.1: AI hero generation was removed -> logo only, plus the section
    row for a new site."""
    _purchase(start_env)
    assert client.post(BASE).status_code == 200
    assert [r.role for r in _batches(start_env, 1)] == ["logo"]
    with start_env.factory() as db:
        assert brand_images_service.run_roles(db, "new") == ["logo", "section"]
        assert brand_images_service.run_roles(db, "redesign") == ["logo"]


def test_start_new_site_adds_a_section_row_capped_and_off_at_zero(start_env, client, monkeypatch):
    from app.services import cost_settings_service

    _purchase(start_env)
    start_env.project.kind = "new"
    client.post(BASE)
    assert sorted(r.role for r in _batches(start_env, 1)) == ["logo", "section"]

    monkeypatch.setattr(cost_settings_service, "get_section_image_count", lambda db=None: 0)
    with start_env.factory() as db:
        assert brand_images_service.run_roles(db, "new") == ["logo"]
        assert brand_images_service.run_roles(db, "redesign") == ["logo"]
    monkeypatch.setattr(cost_settings_service, "get_section_image_count", lambda db=None: 9)
    with start_env.factory() as db:
        assert brand_images_service.section_count(db, "new") == 3
        assert brand_images_service.section_count(db, "redesign") == 0


def test_start_409_while_a_run_is_active(start_env, client):
    _purchase(start_env)
    assert client.post(BASE).status_code == 200
    resp = client.post(BASE)
    assert resp.status_code == 409
    assert len(_batches(start_env)) == 1 and len(start_env.enqueued) == 1


def test_start_402_with_shortfall_when_a_paid_run_is_above_the_balance(start_env, client):
    _purchase(start_env)
    _add_run(start_env, 1)  # the included run is used up
    resp = client.post(BASE)
    assert resp.status_code == 402
    assert resp.json()["detail"] == {
        "message": "Insufficient credits to generate more images",
        "required": 2,
        "balance": 0,
        "shortfall": 2,
    }
    assert [r.run_number for r in _batches(start_env)] == [1] and start_env.enqueued == []

    with start_env.factory() as db:
        wallet_service.get_or_create_wallet(db, start_env.me).balance = 5
        db.commit()
    resp = client.post(BASE)
    assert resp.status_code == 200 and resp.json() == {"run_number": 2, "quoted_credits": 2}
    with start_env.factory() as db:
        assert wallet_service.get_or_create_wallet(db, start_env.me).balance == 5  # charged at settle, not start


def test_get_shows_a_stale_run_as_failed_and_not_active_without_writing(start_env, client):
    _purchase(start_env)
    assert client.post(BASE).status_code == 200
    with start_env.factory() as db:
        for row in db.query(ImageBatch).all():
            row.status = "running" if row.role == "logo" else "queued"
            row.created_at = datetime.now(timezone.utc) - timedelta(minutes=45)
        db.commit()

    body = client.get(BASE).json()

    assert body["run_active"] is False and body["status"] == "failed"
    assert body["runs"][0]["roles"] == {"logo": "failed"}
    assert sorted(r.status for r in _batches(start_env)) == ["running"]  # GET wrote nothing
    # start_run then expires it and the new run is still the included one.
    assert client.post(BASE).json() == {"run_number": 2, "quoted_credits": 0}


@pytest.mark.parametrize(
    "rows, expected",
    [
        (_rows("running", created_at=datetime.now(timezone.utc) - timedelta(hours=2)), "failed"),
        (_rows("running", created_at=datetime.now(timezone.utc)), "running"),
        (_rows("succeeded", role="section") + _rows("failed", "refused"), "failed"),
        (_rows("succeeded", role="logo") + _rows("succeeded", role="section"), "succeeded"),
        # T11.1: a legacy hero row never makes a run succeeded.
        (_rows("succeeded", role="hero") + _rows("succeeded", role="section"), "failed"),
    ],
)
def test_brand_images_status_stale_and_section_only(rows, expected):
    assert tier_actions_service.brand_images_status(rows) == expected


# --- T9.3a: Original thumbnail + sections_applied ---------------------------------


def test_original_logo_is_served_before_and_after_a_switch(env, client):
    _purchase(env)
    _add_run(env)
    original = (env.root / "generated" / TIER / "images" / "logo.png").read_bytes()

    res = client.get(f"{BASE}/original/logo")
    assert res.status_code == 200 and res.content == original
    assert res.headers["content-type"] == "image/png"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in res.headers["content-security-policy"]

    body = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"}).json()
    assert body["selections"][0]["original_image_url"] == f"{BASE}/original/logo"
    assert client.get(f"{BASE}/original/logo").content == original


def test_original_overwritten_at_the_stable_name_comes_from_the_backup(env, client):
    images = env.root / "generated" / TIER / "images"
    original = _png((60, 30), (0, 0, 200))
    (images / "brand-logo.png").write_bytes(original)
    (env.root / "generated" / TIER / "index.html").write_text(
        ORIGINAL_INDEX.replace("images/logo.png", "images/brand-logo.png"), encoding="utf-8"
    )
    (env.root / "blueprint" / "blueprint.json").write_text('{"meta": {"logo": "brand_assets/brand-logo.png"}}')
    _purchase(env)
    _add_run(env)

    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "logo1a"})
    assert (images / "brand-logo.png").read_bytes() != original  # the candidate took the stable name

    res = client.get(f"{BASE}/original/logo")
    assert res.status_code == 200 and res.content == original


def test_no_original_image_is_null_and_404(env, client):
    _purchase(env)
    assert client.get(f"{BASE}/original/hero").status_code == 404
    # A missing file is "no original" too.
    (env.root / "generated" / TIER / "images" / "logo.png").unlink()
    assert client.get(BASE).json()["selections"][0]["original_image_url"] is None
    assert client.get(f"{BASE}/original/logo").status_code == 404


@pytest.mark.parametrize("role", ["section", "LOGO", "logo.png", "favicon", "..%2Flogo"])
def test_original_route_refuses_other_roles(env, client, role):
    _purchase(env)
    assert client.get(f"{BASE}/original/{role}").status_code == 404


def test_original_svg_is_never_served(env, client):
    (env.root / "generated" / TIER / "images" / "logo.svg").write_text("<svg><script>alert(1)</script></svg>")
    (env.root / "blueprint" / "blueprint.json").write_text('{"meta": {"logo": "snapshot/assets/logo.svg"}}')
    _purchase(env)
    assert client.get(BASE).json()["selections"][0]["original_image_url"] is None
    assert client.get(f"{BASE}/original/logo").status_code == 404


def test_original_route_is_owner_only_hides_deleted_and_needs_a_purchase(env, client):
    path = f"{BASE}/original/logo"
    assert client.get(path).status_code == 403
    _purchase(env)
    _login(env.other)
    assert client.get(path).status_code == 404
    _login(env.me)
    env.project.deleted_at = datetime.now(timezone.utc)
    assert client.get(path).status_code == 404
    env.project.deleted_at = None
    assert client.get(path).status_code == 200


def test_runs_report_whether_section_images_were_placed(env, client):
    _purchase(env)
    _add_run(env, 1)
    folder = env.root / "brand_candidates" / TIER / "1"
    (folder / "section-a.webp").write_bytes(b"x")
    _add_run(
        env, 1, role="section",
        candidates=[{"id": "s1a", "path": f"brand_candidates/{TIER}/1/section-a.webp", "passed": True,
                     "qc": {}, "applied_slot": 1}],
    )
    _add_run(env, 2, is_free=False)
    _add_run(
        env, 2, role="section", is_free=False,
        candidates=[{"id": "s2a", "path": f"brand_candidates/{TIER}/2/section-a.webp", "passed": True, "qc": {}}],
    )

    runs = {r["run_number"]: r for r in client.get(BASE).json()["runs"]}
    assert runs[1]["sections_applied"] is True
    assert runs[2]["sections_applied"] is False
    # applied_slot never reaches the candidate entries.
    assert all(set(c) == {"candidate_id", "batch_id", "role", "passed", "qc", "image_url"}
               for r in runs.values() for c in r["candidates"])


# --- logo display (T10.7) -----------------------------------------------------------


def _add_kit_run(state):
    folder = state.root / "brand_candidates" / TIER / "1"
    folder.mkdir(parents=True, exist_ok=True)
    rel = f"brand_candidates/{TIER}/1"
    (folder / "k.png").write_bytes(_png((40, 40)))
    (folder / "k-lockup-light.png").write_bytes(_png((120, 40), (0, 0, 0)))
    (folder / "k-lockup-dark.png").write_bytes(_png((120, 40), (255, 255, 255)))
    variants = {"symbol_png": f"{rel}/k.png", "lockup_light_png": f"{rel}/k-lockup-light.png",
                "lockup_dark_png": f"{rel}/k-lockup-dark.png"}
    return _add_run(state, candidates=[{"id": "kit1", "path": f"{rel}/k.png", "passed": True, "qc": {},
                                        "variants": variants}])


def test_get_reports_logo_display_defaults(env, client):
    _purchase(env)
    body = client.get(BASE).json()
    # No site name known and short text ("Hi") beside the logo: off; no header colour: light.
    assert body["logo_display"] == {"show_name": None, "show_name_default": False, "theme": "auto",
                                    "theme_resolved": "light"}


def _spy_context(monkeypatch):
    calls = []
    real = brand_swap_service.logo_context

    def spy(*a, **kw):
        calls.append(a)
        return real(*a, **kw)

    monkeypatch.setattr(brand_swap_service, "logo_context", spy)
    return calls


def test_get_caches_the_logo_display_by_file_stats(env, client, monkeypatch):
    """T10.7b: the poll doesn't re-parse index.html + CSS when nothing changed."""
    _purchase(env)
    calls = _spy_context(monkeypatch)
    first = client.get(BASE).json()["logo_display"]
    assert client.get(BASE).json()["logo_display"] == first and len(calls) == 1
    # A changed page is parsed again: a dark header now resolves Auto to dark.
    index = env.root / "generated" / TIER / "index.html"
    index.write_text(ORIGINAL_INDEX.replace("<body>", '<body><header class="bg-black">').replace(
        "<h1>", "</header><h1>"), encoding="utf-8")
    second = client.get(BASE).json()["logo_display"]
    assert len(calls) == 2 and second["theme_resolved"] == "dark"
    # Prefs come from the row on every call; the cached context still applies.
    client.put(f"{BASE}/logo-display", json={"show_name": True, "theme": "light"})
    body = client.get(BASE).json()["logo_display"]
    assert body["show_name"] is True and body["theme_resolved"] == "light"


def test_get_does_not_parse_pages_while_a_run_is_active(env, client, monkeypatch):
    _purchase(env)
    _add_run(env, 1, status="running", candidates=[])
    calls = _spy_context(monkeypatch)
    body = client.get(BASE).json()
    assert body["run_active"] is True and calls == []
    # No known context yet: the no-page defaults (a redesign: name off, light).
    assert body["logo_display"] == {"show_name": None, "show_name_default": False, "theme": "auto",
                                    "theme_resolved": "light"}


def test_get_while_a_run_is_active_returns_the_last_known_context(env, client, monkeypatch):
    _purchase(env)
    index = env.root / "generated" / TIER / "index.html"
    index.write_text(ORIGINAL_INDEX.replace("<body>", '<body><header class="bg-black">').replace(
        "<h1>", "</header><h1>"), encoding="utf-8")
    assert client.get(BASE).json()["logo_display"]["theme_resolved"] == "dark"
    _add_run(env, 1, status="running", candidates=[])
    calls = _spy_context(monkeypatch)
    index.write_text(ORIGINAL_INDEX, encoding="utf-8")  # not read while the run is active
    body = client.get(BASE).json()
    assert calls == [] and body["logo_display"]["theme_resolved"] == "dark"


def test_logo_display_validates_theme_and_show_name(env, client):
    _purchase(env)
    for body in ({"show_name": True, "theme": "blue"}, {"show_name": "yes", "theme": "auto"}, {"theme": "auto"}):
        assert client.put(f"{BASE}/logo-display", json=body).status_code == 422
    with env.factory() as db:
        assert db.query(BrandImageSelection).count() == 0


def test_logo_display_creates_the_row_bumps_v_and_reapplies_the_logo(env, client):
    _purchase(env)
    _add_kit_run(env)
    body = client.put(f"{BASE}/logo-display", json={"show_name": True, "theme": "dark"}).json()
    assert body["v"] == 1 and _index(env) == ORIGINAL_INDEX  # nothing applied yet: prefs only
    assert body["logo_display"] == {"show_name": True, "show_name_default": False, "theme": "dark",
                                    "theme_resolved": "dark"}
    with env.factory() as db:
        row = db.query(BrandImageSelection).one()
        assert (row.role, row.logo_show_name, row.logo_theme, row.candidate_id) == ("logo", True, "dark", None)

    body = client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": "kit1"}).json()
    images = env.root / "generated" / TIER / "images"
    assert body["v"] == 2 and (images / "brand-logo.png").read_bytes() == _png((120, 40), (255, 255, 255))
    assert 'src="images/brand-logo.png" alt="Acme" width="120" height="40"' in _index(env)

    body = client.put(f"{BASE}/logo-display", json={"show_name": False, "theme": "auto"}).json()
    assert body["v"] == 3 and (images / "brand-logo.png").read_bytes() == _png((40, 40))
    assert body["selections"][0]["candidate_id"] == "kit1"
    body = client.put(f"{BASE}/logo-display", json={"show_name": None, "theme": "light"}).json()
    assert body["v"] == 4 and body["logo_display"]["show_name"] is None

    client.post(f"{BASE}/select", json={"role": "logo", "candidate_id": None})
    assert _index(env) == ORIGINAL_INDEX


def test_logo_display_is_409_while_busy_and_needs_owner_and_purchase(env, client):
    body = {"show_name": True, "theme": "auto"}
    assert client.put(f"{BASE}/logo-display", json=body).status_code == 403
    _purchase(env)
    _login(env.other)
    assert client.put(f"{BASE}/logo-display", json=body).status_code == 404
    _login(env.me)
    env.project.deleted_at = datetime.now(timezone.utc)
    assert client.put(f"{BASE}/logo-display", json=body).status_code == 404
    env.project.deleted_at = None
    env.jobs["seo"] = types.SimpleNamespace(overall_status="running")
    assert client.put(f"{BASE}/logo-display", json=body).status_code == 409
    with env.factory() as db:
        assert db.query(BrandImageSelection).count() == 0
    env.jobs.clear()
    env.statements.clear()
    assert client.put(f"{BASE}/logo-display", json=body).status_code == 200
    lock = next(i for i, s in enumerate(env.statements) if s.startswith("TIER_LOCK"))
    brand = [i for i, s in enumerate(env.statements) if "brand_image_selections" in s]
    assert brand and lock < brand[0]
