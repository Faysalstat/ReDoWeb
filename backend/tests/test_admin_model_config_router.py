"""HTTP-level checks for the Phase 2 image-model fields on
routers/admin/model_config.py (T8.1, FR-P2-41): GET shows the stored
override and the effective model, an admin can set image_model and set or
clear image_qc_model (clear -> vision model), and the existing vision-model
route keeps its response shape. Non-admin 403s live in
test_admin_router_permissions.py. No AI or HTTP calls are made."""

import types
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.config import get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import AIModelSetting, User
from app.services import model_config_service

BASE = "/api/v1/admin/model-config"


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, AIModelSetting.__table__])
    make = sessionmaker(bind=engine)
    with make() as db:
        admin = User(email="image-model-admin@example.com", is_email_verified=True, is_admin=True)
        db.add(admin)
        db.commit()
        admin_id = admin.id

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


def test_image_model_get_shows_default_when_no_override(client):
    http, _, _ = client

    body = http.get(f"{BASE}/image-model").json()

    assert body["model_name"] is None
    assert body["effective_model_name"] == get_settings().image_model
    assert body["updated_at"] is None
    assert body["updated_by_admin_id"] is None


def test_admin_can_set_image_model(client):
    http, make, admin_id = client

    response = http.put(f"{BASE}/image-model", json={"model_name": "openai/gpt-image-1"})

    assert response.status_code == 200
    body = response.json()
    assert body["model_name"] == "openai/gpt-image-1"
    assert body["effective_model_name"] == "openai/gpt-image-1"
    assert body["updated_by_admin_id"] == str(admin_id)
    assert http.get(f"{BASE}/image-model").json()["model_name"] == "openai/gpt-image-1"
    with make() as db:
        assert model_config_service.get_image_model(db) == "openai/gpt-image-1"


def test_image_model_put_requires_model_name(client):
    http, _, _ = client

    assert http.put(f"{BASE}/image-model", json={}).status_code == 422


def test_image_qc_model_defaults_to_vision_model(client):
    http, _, _ = client

    body = http.get(f"{BASE}/image-qc-model").json()

    assert body["model_name"] is None
    assert body["effective_model_name"] == get_settings().vision_model


def test_image_qc_model_follows_vision_model_override(client):
    http, _, _ = client
    http.put(f"{BASE}/vision-model", json={"model_name": "some/vision-model"})

    body = http.get(f"{BASE}/image-qc-model").json()

    assert body["model_name"] is None
    assert body["effective_model_name"] == "some/vision-model"


def test_admin_can_set_and_clear_image_qc_model(client):
    http, make, admin_id = client

    set_body = http.put(f"{BASE}/image-qc-model", json={"model_name": "openai/gpt-4o-mini"}).json()
    assert set_body["model_name"] == "openai/gpt-4o-mini"
    assert set_body["effective_model_name"] == "openai/gpt-4o-mini"
    assert set_body["updated_by_admin_id"] == str(admin_id)

    cleared = http.put(f"{BASE}/image-qc-model", json={"model_name": None})
    assert cleared.status_code == 200
    cleared_body = cleared.json()
    assert cleared_body["model_name"] is None
    assert cleared_body["effective_model_name"] == get_settings().vision_model
    assert cleared_body["updated_at"] is None
    with make() as db:
        assert db.get(AIModelSetting, model_config_service.IMAGE_QC_MODEL_KEY) is None


@pytest.mark.parametrize("payload", [{}, {"model_name": ""}, {"model_name": "   "}])
def test_image_qc_model_blank_or_missing_clears(client, payload):
    http, make, _ = client
    http.put(f"{BASE}/image-qc-model", json={"model_name": "openai/gpt-4o-mini"})

    body = http.put(f"{BASE}/image-qc-model", json=payload).json()

    assert body["model_name"] is None
    with make() as db:
        assert db.get(AIModelSetting, model_config_service.IMAGE_QC_MODEL_KEY) is None


def test_clearing_image_qc_model_when_unset_is_a_no_op(client):
    http, _, _ = client

    response = http.put(f"{BASE}/image-qc-model", json={"model_name": None})

    assert response.status_code == 200
    assert response.json()["model_name"] is None


def test_image_settings_do_not_change_vision_model(client):
    http, _, _ = client
    http.put(f"{BASE}/image-model", json={"model_name": "openai/gpt-image-1"})
    http.put(f"{BASE}/image-qc-model", json={"model_name": "openai/gpt-4o-mini"})

    body = http.get(f"{BASE}/vision-model").json()

    assert set(body) == {"model_name", "effective_model_name", "updated_at", "updated_by_admin_id"}
    assert body["model_name"] is None
    assert body["effective_model_name"] == get_settings().vision_model


def test_vision_model_put_response_shape_unchanged(client):
    http, _, admin_id = client

    body = http.put(f"{BASE}/vision-model", json={"model_name": "some/vision-model"}).json()

    assert set(body) == {"model_name", "effective_model_name", "updated_at", "updated_by_admin_id"}
    assert body["model_name"] == "some/vision-model"
    assert body["updated_by_admin_id"] == str(admin_id)


def test_set_image_qc_model_service_clear_returns_none(db_session):
    admin = User(email="svc-admin@example.com", is_email_verified=True, is_admin=True)
    db_session.add(admin)
    db_session.commit()
    model_config_service.set_image_qc_model("openai/gpt-4o-mini", admin.id, db_session)
    db_session.commit()

    assert model_config_service.set_image_qc_model(None, admin.id, db_session) is None
    db_session.commit()
    assert model_config_service.get_image_qc_model(db_session) == get_settings().vision_model


# --- Input validation (review round 1) ---------------------------------------


@pytest.mark.parametrize("route", ["image-model", "image-qc-model"])
def test_model_name_over_128_chars_is_422(client, route):
    http, make, _ = client

    response = http.put(f"{BASE}/{route}", json={"model_name": "x" * 129})

    assert response.status_code == 422
    with make() as db:
        assert db.query(AIModelSetting).count() == 0


@pytest.mark.parametrize("route", ["image-model", "image-qc-model"])
def test_model_name_of_exactly_128_chars_is_accepted(client, route):
    http, _, _ = client

    response = http.put(f"{BASE}/{route}", json={"model_name": "x" * 128})

    assert response.status_code == 200
    assert response.json()["model_name"] == "x" * 128


@pytest.mark.parametrize("route", ["image-model", "image-qc-model"])
def test_model_name_is_stored_stripped(client, route):
    http, make, _ = client

    body = http.put(f"{BASE}/{route}", json={"model_name": " x "}).json()

    assert body["model_name"] == "x"
    key = model_config_service.IMAGE_MODEL_KEY if route == "image-model" else model_config_service.IMAGE_QC_MODEL_KEY
    with make() as db:
        assert db.get(AIModelSetting, key).model_name == "x"


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_image_model_is_422(client, value):
    http, make, _ = client

    response = http.put(f"{BASE}/image-model", json={"model_name": value})

    assert response.status_code == 422
    with make() as db:
        assert db.get(AIModelSetting, model_config_service.IMAGE_MODEL_KEY) is None


def test_vision_get_returns_stored_value_with_spaces_unchanged(client):
    """The vision-model response is not stripped or validated (pinned)."""
    http, make, _ = client
    with make() as db:
        db.add(AIModelSetting(key=model_config_service.VISION_MODEL_KEY, model_name="  some/vision-model  "))
        db.commit()

    body = http.get(f"{BASE}/vision-model").json()

    assert body["model_name"] == "  some/vision-model  "
    assert body["effective_model_name"] == "  some/vision-model  "


# --- Vision-model PUT validation (T9.3a) -------------------------------------
# T9.3a (board): the vision PUT now strips and length-checks like the image
# models, replacing the T8.1 "stored as sent" pin. The GET above is unchanged.


def test_vision_model_over_128_chars_is_422_not_500(client):
    http, make, _ = client

    response = http.put(f"{BASE}/vision-model", json={"model_name": "x" * 129})

    assert response.status_code == 422
    with make() as db:
        assert db.query(AIModelSetting).count() == 0


def test_vision_model_of_exactly_128_chars_is_accepted(client):
    http, _, _ = client

    response = http.put(f"{BASE}/vision-model", json={"model_name": "x" * 128})

    assert response.status_code == 200
    assert response.json()["model_name"] == "x" * 128


def test_vision_model_is_stored_stripped(client):
    http, make, _ = client

    body = http.put(f"{BASE}/vision-model", json={"model_name": " some/vision-model "}).json()

    assert body["model_name"] == "some/vision-model"
    with make() as db:
        assert db.get(AIModelSetting, model_config_service.VISION_MODEL_KEY).model_name == "some/vision-model"


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_vision_model_is_422(client, value):
    http, make, _ = client

    assert http.put(f"{BASE}/vision-model", json={"model_name": value}).status_code == 422
    with make() as db:
        assert db.get(AIModelSetting, model_config_service.VISION_MODEL_KEY) is None
