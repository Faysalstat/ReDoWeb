"""HTTP-level checks for the Phase 2 settings endpoint on
routers/admin/cost_gate_config.py (T8.2, FR-P2-41): GET shows the effective
value and whether it is overridden, PUT is a partial update that records the
admin, and validation rejects out-of-range values, floats or bools for int
fields, and NaN/inf. The two older cost-gate routes keep their exact
response keys. Non-admin 403s live in test_admin_router_permissions.py. No
AI or HTTP calls are made."""

import types

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import CostSetting, User
from app.services import cost_settings_service

URL = "/api/v1/admin/cost-gate/phase2-settings"

ALL_KEYS = {
    "image_regen_credits",
    "image_free_batches_per_day",
    "image_qc_min_score",
    "section_image_count",
    "new_site_generation_credits",
    "draft_expiry_days",
    "allow_people_in_images",
    "image_cost_estimate_usd",
    # T10.1, additive (hero_generation_enabled removed in T11.1).
    "logo_engine",
}
SETTING_KEYS = {"value", "is_default", "updated_at", "updated_by_admin_id"}


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, CostSetting.__table__])
    make = sessionmaker(bind=engine)
    with make() as db:
        admin = User(email="phase2-settings-admin@example.com", is_email_verified=True, is_admin=True)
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


def test_get_shows_defaults(client):
    http, _, _ = client

    body = http.get(URL).json()

    assert set(body) == ALL_KEYS
    for key in ALL_KEYS:
        assert set(body[key]) == SETTING_KEYS
        assert body[key]["is_default"] is True
        assert body[key]["updated_by_admin_id"] is None
    assert body["image_regen_credits"]["value"] == 2
    assert body["image_free_batches_per_day"]["value"] == 3
    assert body["image_qc_min_score"]["value"] == 3
    assert body["section_image_count"]["value"] == 3
    assert body["new_site_generation_credits"]["value"] == 1
    assert body["draft_expiry_days"]["value"] == 7
    assert body["allow_people_in_images"]["value"] is False
    assert body["image_cost_estimate_usd"]["value"] == 0.05


def test_partial_update_persists_and_leaves_other_keys_alone(client):
    http, make, admin_id = client

    response = http.put(
        URL, json={"image_regen_credits": 0, "allow_people_in_images": True, "image_cost_estimate_usd": 0.1}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["image_regen_credits"] == {
        **body["image_regen_credits"],
        "value": 0,
        "is_default": False,
        "updated_by_admin_id": str(admin_id),
    }
    assert body["allow_people_in_images"]["value"] is True
    assert body["image_cost_estimate_usd"]["value"] == 0.1
    assert body["draft_expiry_days"]["is_default"] is True
    assert http.get(URL).json() == body
    with make() as db:
        assert cost_settings_service.get_image_regen_credits(db) == 0
        assert cost_settings_service.get_allow_people_in_images(db) is True
        assert db.get(CostSetting, "allow_people_in_images").value == 1.0
        assert db.get(CostSetting, "draft_expiry_days") is None

    http.put(URL, json={"allow_people_in_images": False})
    with make() as db:
        assert db.get(CostSetting, "allow_people_in_images").value == 0.0
        assert cost_settings_service.get_image_regen_credits(db) == 0


def test_limits_are_inclusive(client):
    http, _, _ = client

    response = http.put(
        URL,
        json={
            "image_qc_min_score": 5,
            "section_image_count": 6,
            "draft_expiry_days": 90,
            "image_cost_estimate_usd": 5,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["image_qc_min_score"]["value"] == 5
    assert body["section_image_count"]["value"] == 6
    assert body["draft_expiry_days"]["value"] == 90
    assert body["image_cost_estimate_usd"]["value"] == 5.0


@pytest.mark.parametrize(
    "payload",
    [
        {"image_regen_credits": -1},
        {"image_free_batches_per_day": -1},
        {"image_qc_min_score": 0},
        {"image_qc_min_score": 6},
        {"section_image_count": 7},
        {"new_site_generation_credits": -1},
        {"draft_expiry_days": 0},
        {"draft_expiry_days": 91},
        {"image_cost_estimate_usd": -0.01},
        {"image_cost_estimate_usd": 5.01},
        {"image_regen_credits": 2.5},
        {"image_regen_credits": 2.0},
        {"image_regen_credits": "2"},
        {"draft_expiry_days": True},
        {"image_cost_estimate_usd": True},
        {"image_cost_estimate_usd": "0.05"},
        {"allow_people_in_images": 1},
        {"allow_people_in_images": "true"},
        {"image_regen_credits": None},
        {"image_cost_estimate_usd": None},
        {"not_a_setting": 1},
    ],
)
def test_invalid_values_are_rejected(client, payload):
    http, make, _ = client

    assert http.put(URL, json=payload).status_code == 422
    with make() as db:
        assert db.query(CostSetting).count() == 0


@pytest.mark.parametrize(
    "raw",
    [
        b'{"image_cost_estimate_usd": NaN}',
        b'{"image_cost_estimate_usd": Infinity}',
        b'{"image_cost_estimate_usd": -Infinity}',
        b'{"image_regen_credits": NaN}',
        b'{"draft_expiry_days": Infinity}',
    ],
)
def test_nan_and_inf_are_rejected(client, raw):
    http, make, _ = client

    response = http.put(URL, content=raw, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    with make() as db:
        assert db.query(CostSetting).count() == 0


def test_invalid_payload_changes_nothing_even_with_valid_keys(client):
    http, make, _ = client

    assert http.put(URL, json={"image_regen_credits": 1, "draft_expiry_days": 0}).status_code == 422
    with make() as db:
        assert db.query(CostSetting).count() == 0


@pytest.mark.parametrize("path", ["/api/v1/admin/cost-gate/threshold", "/api/v1/admin/cost-gate/usd-per-credit"])
def test_existing_cost_gate_responses_unchanged(client, path):
    http, _, _ = client

    get_body = http.get(path).json()
    put_body = http.put(path, json={"value": 1.5}).json()

    assert set(get_body) == SETTING_KEYS
    assert set(put_body) == SETTING_KEYS
    assert put_body["value"] == 1.5
    assert get_body["is_default"] is True
    assert put_body["is_default"] is False


# --- Older cost-gate PUTs: NaN/Infinity (T9.3a) ------------------------------

OLD_PATHS = ["/api/v1/admin/cost-gate/threshold", "/api/v1/admin/cost-gate/usd-per-credit"]


@pytest.mark.parametrize("path", OLD_PATHS)
@pytest.mark.parametrize(
    "raw", [b'{"value": NaN}', b'{"value": Infinity}', b'{"value": -Infinity}', b'{"value": 1e400}']
)
def test_old_cost_gate_puts_reject_non_finite_with_422(client, path, raw):
    http, make, _ = client

    response = http.put(path, content=raw, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    with make() as db:
        assert db.query(CostSetting).count() == 0


@pytest.mark.parametrize("path", OLD_PATHS)
@pytest.mark.parametrize("payload", [{}, {"value": "abc"}, {"value": None}])
def test_old_cost_gate_puts_still_reject_invalid_values(client, path, payload):
    http, make, _ = client

    assert http.put(path, json=payload).status_code == 422
    with make() as db:
        assert db.query(CostSetting).count() == 0


@pytest.mark.parametrize("path", OLD_PATHS)
@pytest.mark.parametrize("payload, stored", [({"value": 2}, 2.0), ({"value": 0.25}, 0.25), ({"value": "3.5"}, 3.5)])
def test_old_cost_gate_puts_accept_valid_values_as_before(client, path, payload, stored):
    http, _, admin_id = client

    response = http.put(path, json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["value"] == stored
    assert body["is_default"] is False
    assert body["updated_by_admin_id"] == str(admin_id)
    assert http.get(path).json()["value"] == stored


# --- Phase 2 settings PUT: a failure partway through writes nothing (T9.3a) ---


def test_failure_partway_through_the_write_loop_commits_nothing(client, monkeypatch):
    http, make, _ = client
    real_set = cost_settings_service.set_phase2_setting
    calls = []

    def flaky_set(key, value, admin_id, db=None):
        calls.append(key)
        if len(calls) == 2:
            raise RuntimeError("db write failed")
        return real_set(key, value, admin_id, db)

    monkeypatch.setattr(cost_settings_service, "set_phase2_setting", flaky_set)
    no_raise = TestClient(app, raise_server_exceptions=False)

    response = no_raise.put(URL, json={"image_regen_credits": 4, "draft_expiry_days": 10, "section_image_count": 2})

    assert response.status_code == 500
    assert len(calls) == 2
    with make() as db:
        assert db.query(CostSetting).count() == 0
