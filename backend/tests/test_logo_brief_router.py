"""Phase 2 T10.2: GET/PUT /api/v1/projects/{id}/logo-brief (PRD-phase2 R3
FR-P2-56) and brand_brief_service's pre-fill / cleaning.

brand_briefs and the ledger are real SQLite tables. Project is Postgres-only,
so the router's _fetch_project hook serves a stand-in object and the real
ownership / deleted_at / purchase checks run on it. The new-site draft
lookup is faked (the real draft_answers validation still runs). No AI or
HTTP calls.
"""

import json
import types
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import BrandBrief, CreditTransaction, CreditWallet, User
from app.rate_limit import limiter
from app.routers import brand_images as router_mod
from app.services import brand_brief_service, draft_service, tier_actions_service, wallet_service

# Letters in the hex on purpose (SQLite NUMERIC affinity, see test_brand_images_router.py).
PID = uuid.UUID("abcdef12-3456-4789-8abc-def123456789")
URL = f"/api/v1/projects/{PID}/logo-brief"

REDESIGN_BLUEPRINT = {
    "meta": {"site_name": "Crumb & Co", "tagline": "Fresh every morning"},
    "pages": [
        {"sections": {"services_features": [{"title": "Sourdough bread"}, {"title": "Pastries"}, {"title": "Cakes"}]}},
        {"sections": {"services_features": [{"title": "Catering"}]}},
    ],
}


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
        tables=[User.__table__, CreditWallet.__table__, CreditTransaction.__table__, BrandBrief.__table__],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)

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
        me=me_id,
        other=other_id,
        draft_answers=None,
        project=types.SimpleNamespace(id=PID, user_id=me_id, deleted_at=None, kind="redesign",
                                      previews_expired_at=None, brand_draft_id=None),
        root=storage / "projects" / str(PID),
    )

    def load_draft(db, project):
        if state.draft_answers is None:
            raise LookupError("no draft")
        return types.SimpleNamespace(answers=state.draft_answers)

    monkeypatch.setattr(router_mod, "_fetch_project", lambda db, pid: state.project if pid == PID else None)
    monkeypatch.setattr(draft_service, "load_project_draft", load_draft)
    monkeypatch.setattr(limiter, "enabled", False)
    app.dependency_overrides[get_db] = _get_db
    _login(me_id)
    _blueprint(state, REDESIGN_BLUEPRINT)
    yield state
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)


def _login(user_id):
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id=user_id, is_admin=False)


def _blueprint(state, data):
    (state.root / "blueprint").mkdir(parents=True, exist_ok=True)
    (state.root / "blueprint" / "blueprint.json").write_text(json.dumps(data), encoding="utf-8")


def _purchase(state, tier="premium"):
    with state.factory() as db:
        wallet = wallet_service.get_or_create_wallet(db, state.me)
        wallet.balance += 60
        wallet_service.spend(db, state.me, 60, "download_spend",
                             idempotency_key=wallet_service.download_spend_key(PID, tier))
        db.commit()


def _rows(state):
    with state.factory() as db:
        return db.query(BrandBrief).all()


@pytest.fixture
def client(env):
    return TestClient(app)


# --- gating ---------------------------------------------------------------------


@pytest.mark.parametrize("method", ["get", "put"])
def test_owner_only_hides_deleted_and_needs_a_purchase(env, client, method):
    call = lambda: getattr(client, method)(URL, **({"json": {"brand_name": "Acme"}} if method == "put" else {}))  # noqa: E731

    resp = call()
    assert resp.status_code == 403 and resp.json()["detail"] == "Buy this design first"
    _purchase(env)
    _login(env.other)
    assert call().status_code == 404
    _login(env.me)
    env.project.deleted_at = datetime.now(timezone.utc)
    assert call().status_code == 404
    env.project.deleted_at = None
    assert call().status_code == 200
    assert client.get("/api/v1/projects/not-a-uuid/logo-brief").status_code == 404
    assert client.get(f"/api/v1/projects/{uuid.uuid4()}/logo-brief").status_code == 404


def test_refused_requests_write_nothing(env, client):
    assert client.put(URL, json={"brand_name": "Acme"}).status_code == 403
    _purchase(env)
    _login(env.other)
    assert client.put(URL, json={"brand_name": "Acme"}).status_code == 404
    assert _rows(env) == []


def test_any_purchased_tier_counts_and_expired_previews_dont_block(env, client):
    _purchase(env, tier="pro")
    env.project.previews_expired_at = datetime.now(timezone.utc)
    assert client.get(URL).status_code == 200


def test_another_projects_purchase_does_not_count(env, client):
    with env.factory() as db:
        wallet = wallet_service.get_or_create_wallet(db, env.me)
        wallet.balance += 60
        wallet_service.spend(db, env.me, 60, "download_spend",
                             idempotency_key=wallet_service.download_spend_key(uuid.uuid4(), "pro"))
        db.commit()
    assert client.get(URL).status_code == 403
    with env.factory() as db:
        assert tier_actions_service.is_any_tier_purchased(db, env.project) is False


# --- GET pre-fill -----------------------------------------------------------------


def test_get_prefills_a_redesign_from_the_blueprint(env, client):
    _purchase(env)
    body = client.get(URL).json()
    assert body == {
        "brand_name": "Crumb & Co",
        "logo_idea": "A simple symbol for Crumb & Co, inspired by Sourdough bread and Pastries",
        "saved": False,
        "suggested_brand_name": "Crumb & Co",
        "suggested_logo_idea": "A simple symbol for Crumb & Co, inspired by Sourdough bread and Pastries",
    }
    assert _rows(env) == []  # GET writes nothing


def test_get_prefills_a_new_site_and_the_wizard_name_wins(env, client):
    _purchase(env)
    env.project.kind = "new"
    _blueprint(env, {"meta": {"site_name": "Generated Name"},
                     "pages": [{"sections": {"services_features": [{"title": "Wedding cakes"}]}}]})
    env.draft_answers = {
        "business_name": "Rosa's Bakery",
        "industry": "restaurant_cafe",
        "services": [{"title": "Fresh bread"}, {"title": "fresh bread"}, {"title": "Pastries"}],
    }
    body = client.get(URL).json()
    assert body["brand_name"] == body["suggested_brand_name"] == "Rosa's Bakery"
    assert body["logo_idea"] == "A simple symbol for a restaurant / café business, inspired by Fresh bread and Pastries"
    assert body["saved"] is False


def test_get_without_blueprint_or_services_has_no_idea(env, client):
    _purchase(env)
    (env.root / "blueprint" / "blueprint.json").unlink()
    body = client.get(URL).json()
    assert body["brand_name"] == "" and body["logo_idea"] is None and body["suggested_logo_idea"] is None


def test_suggest_is_pure_and_sanitised():
    blueprint = {"meta": {"site_name": 'Bad\n"Name"\x00'},
                 "pages": [{"sections": {"services_features": [{"title": "A\tB"}, "junk", {"title": None}]}}]}
    assert brand_brief_service.suggest(blueprint) == ("Bad 'Name'", "A simple symbol for Bad 'Name', inspired by A B")
    assert brand_brief_service.suggest({}) == ("", None)
    assert brand_brief_service.suggest({"meta": "x", "pages": "y"}) == ("", None)
    # "other" industry is no industry; no services -> no idea.
    answers = types.SimpleNamespace(business_name="Acme", industry="other", services=None)
    assert brand_brief_service.suggest({}, answers) == ("Acme", None)


# --- PUT validation ----------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"brand_name": ""},
        {"brand_name": "   \n\t "},
        {"brand_name": "x" * 81},
        {"brand_name": "Acme", "logo_idea": "y" * 301},
        {"brand_name": 5},
        {"logo_idea": "a cake"},
        {"brand_name": None},
    ],
)
def test_put_rejects_bad_bodies(env, client, body):
    _purchase(env)
    assert client.put(URL, json=body).status_code == 422
    assert _rows(env) == []


def test_put_accepts_the_caps_and_cleans_text(env, client):
    _purchase(env)
    body = client.put(URL, json={"brand_name": "  " + "x" * 80 + "  ","logo_idea": "y" * 300}).json()
    assert body["brand_name"] == "x" * 80 and body["logo_idea"] == "y" * 300

    body = client.put(URL, json={"brand_name": 'Rosa\'s\n"Best"\x07 `Bakery`', "logo_idea": "a  wheat\r\nsheaf"}).json()
    assert body["brand_name"] == "Rosa's 'Best' 'Bakery'"
    assert body["logo_idea"] == "a wheat sheaf"
    assert body["saved"] is True


def test_put_counts_length_after_cleaning(env, client):
    _purchase(env)
    # 80 visible characters padded with control characters / spaces is fine.
    assert client.put(URL, json={"brand_name": "\x00" * 10 + "n" * 80 + "   "}).status_code == 200


@pytest.mark.parametrize("idea", ["", "   ", "\n\x00", None])
def test_put_empty_idea_is_stored_as_null(env, client, idea):
    _purchase(env)
    body = client.put(URL, json={"brand_name": "Acme", "logo_idea": idea}).json()
    assert body["logo_idea"] is None
    assert _rows(env)[0].logo_idea is None


# --- PUT save -----------------------------------------------------------------------


def test_put_is_idempotent_and_get_returns_the_saved_values(env, client):
    _purchase(env)
    payload = {"brand_name": "Crumb and Co", "logo_idea": "a rolling pin"}
    first = client.put(URL, json=payload).json()
    second = client.put(URL, json=payload).json()
    assert first == second == {
        "brand_name": "Crumb and Co",
        "logo_idea": "a rolling pin",
        "saved": True,
        "suggested_brand_name": "Crumb & Co",
        "suggested_logo_idea": "A simple symbol for Crumb & Co, inspired by Sourdough bread and Pastries",
    }
    rows = _rows(env)
    assert len(rows) == 1
    assert (rows[0].project_id, rows[0].brand_name, rows[0].logo_idea, rows[0].updated_by_user_id) == (
        PID, "Crumb and Co", "a rolling pin", env.me
    )
    assert client.get(URL).json() == first

    client.put(URL, json={"brand_name": "Crumb"})
    assert client.get(URL).json()["logo_idea"] is None  # cleared on purpose, not re-suggested
    assert len(_rows(env)) == 1


def test_put_logs_without_user_text(env, client, caplog):
    import logging

    caplog.set_level(logging.INFO)
    _purchase(env)
    client.put(URL, json={"brand_name": "Secret Name", "logo_idea": "secret idea"})
    (record,) = [r for r in caplog.records if getattr(r, "event", None) == "logo_brief.saved"]
    assert record.project_id == str(PID) and record.user_id == str(env.me) and record.has_logo_idea is True
    assert "Secret" not in record.getMessage()
