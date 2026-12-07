"""Phase 2 R3/R4 storage and settings (T10.1, FR-P2-56/59/60/61/67).

- brand_briefs table + the logo display-pref columns on
  brand_image_selections: metadata, SQLite round trip, and the migration run
  up and down against a stub SQLite schema (never a real database);
- logo_engine (default svg) in cost_settings, plus the admin
  phase2-settings endpoint (hero_generation_enabled was removed with AI
  hero generation in T11.1: not exposed, not accepted, an old row ignored);
- logo_model in ai_model_settings: admin override, else the given tier's
  generation model, plus the admin endpoints.

No AI or HTTP calls are made.
"""
import importlib.util
import types
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.config import get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import AIModelSetting, BrandBrief, BrandImageSelection, CostSetting, ImageBatch, Tier, User
from app.models import __all__ as models_all
from app.models.brand_image_selection import LOGO_THEMES
from app.services import cost_settings_service, model_config_service

_BACKEND = Path(__file__).resolve().parent.parent
_MIGRATION = _BACKEND / "alembic" / "versions" / "d0f821710a3c_phase2_r4_logo_brief.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("phase2_r4_logo_brief_migration", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- Models -------------------------------------------------------------------


def test_brand_brief_is_exported():
    assert "BrandBrief" in models_all


def test_brand_brief_metadata():
    t = BrandBrief.__table__
    assert t.name == "brand_briefs"
    for name in ("id", "project_id", "created_at", "updated_at"):
        assert t.c[name].nullable is False, name
    for name in ("brand_name", "logo_idea", "updated_by_user_id"):
        assert t.c[name].nullable is True, name
    assert t.c.brand_name.type.length == 80
    assert isinstance(t.c.logo_idea.type, sa.Text)
    assert t.c.project_id.unique is True
    (fk,) = t.c.project_id.foreign_keys
    assert fk.target_fullname == "projects.id"
    (fk,) = t.c.updated_by_user_id.foreign_keys
    assert fk.target_fullname == "users.id"


def test_selection_logo_pref_columns():
    t = BrandImageSelection.__table__
    assert t.c.logo_show_name.nullable is True
    assert isinstance(t.c.logo_show_name.type, sa.Boolean)
    assert t.c.logo_theme.nullable is False
    assert t.c.logo_theme.type.length == 8
    assert t.c.logo_theme.server_default.arg == "auto"
    assert LOGO_THEMES == ("auto", "light", "dark")


def test_tables_on_sqlite_round_trip():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[User.__table__, ImageBatch.__table__, BrandImageSelection.__table__, BrandBrief.__table__],
    )
    pid = uuid.uuid4()
    with Session(bind=engine) as db:
        db.add(BrandBrief(project_id=pid, brand_name="Acme Bakery", logo_idea="a wheat sheaf"))
        sel = BrandImageSelection(project_id=pid, tier="pro", role="logo")
        db.add(sel)
        db.commit()
        db.refresh(sel)
        assert sel.logo_show_name is None  # smart default
        assert sel.logo_theme == "auto"
        brief = db.query(BrandBrief).one()
        assert brief.brand_name == "Acme Bakery" and brief.updated_by_user_id is None

        db.add(BrandBrief(project_id=pid))
        with pytest.raises(IntegrityError):
            db.commit()


# --- Migration ----------------------------------------------------------------


def test_migration_revision_chain():
    module = _load_migration()
    assert module.revision == "d0f821710a3c"
    assert module.down_revision == "a3f7c1e9d5b2"


def test_single_alembic_head():
    cfg = Config(str(_BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND / "alembic"))
    assert ScriptDirectory.from_config(cfg).get_heads() == ["d0f821710a3c"]


def test_migration_upgrade_then_downgrade_on_stub_schema():
    module = _load_migration()
    engine = create_engine("sqlite:///:memory:")
    stub = sa.MetaData()
    sa.Table("projects", stub, sa.Column("id", sa.String(32), primary_key=True))
    sa.Table("users", stub, sa.Column("id", sa.String(32), primary_key=True))
    sa.Table(
        "brand_image_selections",
        stub,
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("project_id", sa.String(32), nullable=False),
        sa.Column("tier", sa.String(32), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
    )
    stub.create_all(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO brand_image_selections VALUES ('s1', 'p1', 'pro', 'logo')"))
    before = {c["name"] for c in inspect(engine).get_columns("brand_image_selections")}

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
    insp = inspect(engine)
    assert {c["name"] for c in insp.get_columns("brand_image_selections")} == before | {
        "logo_show_name",
        "logo_theme",
    }
    assert "brand_briefs" in insp.get_table_names()
    assert {c["name"] for c in insp.get_columns("brand_briefs")} == {
        "id",
        "project_id",
        "brand_name",
        "logo_idea",
        "updated_by_user_id",
        "created_at",
        "updated_at",
    }
    assert any(u["column_names"] == ["project_id"] for u in insp.get_unique_constraints("brand_briefs"))
    with engine.connect() as conn:
        row = conn.execute(sa.text("SELECT logo_show_name, logo_theme FROM brand_image_selections")).one()
    assert tuple(row) == (None, "auto")  # existing rows get the defaults

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            module.downgrade()
    insp = inspect(engine)
    assert {c["name"] for c in insp.get_columns("brand_image_selections")} == before
    assert "brand_briefs" not in insp.get_table_names()


# --- cost_settings getters ----------------------------------------------------


def _admin(db) -> User:
    admin = User(email=f"{uuid.uuid4().hex}@example.com", is_email_verified=True, is_admin=True)
    db.add(admin)
    db.commit()
    return admin


def test_hero_generation_setting_is_gone(db_session):
    """T11.1: AI hero generation was removed with its setting."""
    assert not hasattr(get_settings(), "hero_generation_enabled_default")
    assert not hasattr(cost_settings_service, "get_hero_generation_enabled")
    assert "hero_generation_enabled" not in cost_settings_service.PHASE2_SETTING_KEYS
    admin = _admin(db_session)
    with pytest.raises(ValueError):
        cost_settings_service.set_phase2_setting("hero_generation_enabled", True, admin.id, db_session)


def test_logo_engine_defaults_to_svg(db_session):
    assert cost_settings_service.get_logo_engine(db_session) == "svg"


def test_engine_overrides(db_session):
    admin = _admin(db_session)
    cost_settings_service.set_phase2_setting("logo_engine", "image", admin.id, db_session)
    db_session.commit()

    assert cost_settings_service.get_logo_engine(db_session) == "image"
    assert db_session.get(CostSetting, "logo_engine").value == 1.0

    cost_settings_service.set_phase2_setting("logo_engine", "svg", admin.id, db_session)
    db_session.commit()
    assert cost_settings_service.get_logo_engine(db_session) == "svg"


@pytest.mark.parametrize("bad", ["png", "", None, 1, True])
def test_set_logo_engine_refuses_unknown_values(db_session, bad):
    admin = _admin(db_session)
    with pytest.raises(ValueError):
        cost_settings_service.set_phase2_setting("logo_engine", bad, admin.id, db_session)
    assert db_session.get(CostSetting, "logo_engine") is None


def test_logo_engine_bad_config_default_falls_back_to_svg(db_session, monkeypatch):
    monkeypatch.setattr(
        cost_settings_service, "get_settings", lambda: types.SimpleNamespace(logo_engine_default="vector")
    )
    assert cost_settings_service.get_logo_engine(db_session) == "svg"


def test_existing_phase2_getters_unchanged(db_session):
    assert cost_settings_service.get_image_regen_credits(db_session) == 2
    assert cost_settings_service.get_section_image_count(db_session) == 3
    assert cost_settings_service.get_allow_people_in_images(db_session) is False


# --- logo_model ---------------------------------------------------------------


def _add_tier(db, key: str, generation_model: str | None) -> None:
    db.add(
        Tier(
            id=uuid.uuid4(),
            key=key,
            label=key.title(),
            is_active=True,
            sort_order=1 if key == "pro" else 0,
            download_credit_cost=50,
            generation_model=generation_model,
        )
    )
    db.commit()


def test_logo_model_falls_back_to_the_tier_generation_model(db_session):
    _add_tier(db_session, "pro", "anthropic/claude-opus-5")
    _add_tier(db_session, "premium", None)

    assert model_config_service.get_logo_model("pro", db_session) == "anthropic/claude-opus-5"
    assert model_config_service.get_logo_model("premium", db_session) == get_settings().generation_model
    assert model_config_service.get_logo_model("pro", db_session) == model_config_service.get_generation_model(
        "pro", db_session
    )


def test_logo_model_override_wins_and_clears(db_session):
    _add_tier(db_session, "pro", "anthropic/claude-opus-5")
    admin = _admin(db_session)

    model_config_service.set_logo_model("  openai/gpt-4o-mini  ", admin.id, db_session)
    db_session.commit()
    assert model_config_service.get_logo_model("pro", db_session) == "openai/gpt-4o-mini"
    assert db_session.get(AIModelSetting, "logo_model").model_name == "openai/gpt-4o-mini"

    assert model_config_service.set_logo_model("   ", admin.id, db_session) is None
    db_session.commit()
    assert db_session.get(AIModelSetting, "logo_model") is None
    assert model_config_service.get_logo_model("pro", db_session) == "anthropic/claude-opus-5"


def test_logo_model_does_not_change_other_models(db_session):
    _add_tier(db_session, "pro", None)
    admin = _admin(db_session)
    model_config_service.set_logo_model("openai/gpt-4o-mini", admin.id, db_session)
    db_session.commit()

    assert model_config_service.get_generation_model("pro", db_session) == get_settings().generation_model
    assert model_config_service.get_image_model(db_session) == get_settings().image_model
    assert model_config_service.get_vision_model(db_session) == get_settings().vision_model


# --- Admin endpoints ----------------------------------------------------------

SETTINGS_URL = "/api/v1/admin/cost-gate/phase2-settings"
LOGO_URL = "/api/v1/admin/model-config/logo-model"


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine, tables=[User.__table__, CostSetting.__table__, AIModelSetting.__table__, Tier.__table__]
    )
    make = sessionmaker(bind=engine)
    with make() as db:
        admin = User(email="logo-settings-admin@example.com", is_email_verified=True, is_admin=True)
        db.add(admin)
        db.commit()
        admin_id = admin.id
        _add_tier(db, "pro", "anthropic/claude-opus-5")
        _add_tier(db, "premium", None)

    def _get_db():
        session = make()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(
        id=admin_id, is_admin=True, is_active=True
    )
    try:
        yield TestClient(app), make, admin_id
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def test_settings_get_shows_new_defaults(client):
    http, _, _ = client

    body = http.get(SETTINGS_URL).json()

    assert "hero_generation_enabled" not in body
    assert body["logo_engine"]["value"] == "svg"
    assert body["logo_engine"]["is_default"] is True


def test_settings_get_ignores_a_legacy_hero_row(client):
    """T11.1: a stored hero_generation_enabled row is simply no longer read."""
    http, make, _ = client
    with make() as db:
        db.add(CostSetting(key="hero_generation_enabled", value=1.0))
        db.commit()

    response = http.get(SETTINGS_URL)

    assert response.status_code == 200
    assert "hero_generation_enabled" not in response.json()


def test_settings_put_round_trip(client):
    http, make, admin_id = client

    response = http.put(SETTINGS_URL, json={"logo_engine": "image"})

    assert response.status_code == 200
    body = response.json()
    assert body["logo_engine"] == {**body["logo_engine"], "value": "image", "is_default": False,
                                   "updated_by_admin_id": str(admin_id)}
    assert body["image_regen_credits"]["is_default"] is True
    assert http.get(SETTINGS_URL).json() == body
    with make() as db:
        assert cost_settings_service.get_logo_engine(db) == "image"


@pytest.mark.parametrize(
    "payload",
    [
        # T11.1: the removed hero setting is an unknown key now.
        {"hero_generation_enabled": True},
        {"hero_generation_enabled": False},
        {"logo_engine": "png"},
        {"logo_engine": "SVG"},
        {"logo_engine": ""},
        {"logo_engine": 0},
        {"logo_engine": None},
        {"logo_engine": ["svg"]},
    ],
)
def test_settings_put_rejects_bad_types(client, payload):
    http, make, _ = client

    assert http.put(SETTINGS_URL, json=payload).status_code == 422
    with make() as db:
        assert db.query(CostSetting).count() == 0


def test_logo_model_get_defaults_to_tier_models(client):
    http, _, _ = client

    body = http.get(LOGO_URL).json()

    assert set(body) == {"model_name", "effective_model_by_tier", "updated_at", "updated_by_admin_id"}
    assert body["model_name"] is None
    assert body["effective_model_by_tier"] == {
        "premium": get_settings().generation_model,
        "pro": "anthropic/claude-opus-5",
    }


def test_logo_model_put_set_and_clear(client):
    http, make, admin_id = client

    body = http.put(LOGO_URL, json={"model_name": "  openai/gpt-4o-mini "}).json()
    assert body["model_name"] == "openai/gpt-4o-mini"
    assert body["updated_by_admin_id"] == str(admin_id)
    assert set(body["effective_model_by_tier"].values()) == {"openai/gpt-4o-mini"}
    assert http.get(LOGO_URL).json() == body

    cleared = http.put(LOGO_URL, json={"model_name": ""})
    assert cleared.status_code == 200
    assert cleared.json()["model_name"] is None
    assert cleared.json()["effective_model_by_tier"]["pro"] == "anthropic/claude-opus-5"
    with make() as db:
        assert db.get(AIModelSetting, "logo_model") is None


@pytest.mark.parametrize("payload", [{"model_name": "x" * 129}, {"model_name": 5}])
def test_logo_model_put_validation(client, payload):
    http, make, _ = client

    assert http.put(LOGO_URL, json=payload).status_code == 422
    with make() as db:
        assert db.query(AIModelSetting).count() == 0


def test_logo_model_accepts_128_chars(client):
    http, _, _ = client

    assert http.put(LOGO_URL, json={"model_name": "x" * 128}).json()["model_name"] == "x" * 128


def test_logo_model_does_not_touch_image_model_responses(client):
    http, _, _ = client
    http.put(LOGO_URL, json={"model_name": "openai/gpt-4o-mini"})

    for route in ("image-model", "image-qc-model", "vision-model"):
        body = http.get(f"/api/v1/admin/model-config/{route}").json()
        assert set(body) == {"model_name", "effective_model_name", "updated_at", "updated_by_admin_id"}
        assert body["model_name"] is None


def test_non_admin_gets_403(client):
    http, _, _ = client
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(
        id=uuid.uuid4(), is_admin=False, is_active=True
    )

    assert http.get(LOGO_URL).status_code == 403
    assert http.put(LOGO_URL, json={"model_name": "a/b"}).status_code == 403
    assert http.put(SETTINGS_URL, json={"logo_engine": "image"}).status_code == 403
