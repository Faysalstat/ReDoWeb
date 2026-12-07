"""Phase 2 T8.5: per-user image run counts on the admin Users pages
(GET /api/v1/admin/users/{id}/image-runs and the users list columns).

image_batches / users are real SQLite tables (conftest's JSONB hook).
Project is Postgres-only, so rows carry a bare project_id and the users
list's own query (admin_users_service.list_users) is replaced by a stub.
No AI or HTTP calls.
"""

import types
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import ImageBatch, User
from app.services import admin_user_images_service, admin_users_service

# Letters in the hex on purpose (SQLite NUMERIC affinity, see test_brand_swap_hook.py).
P1 = uuid.UUID("abcdef12-3456-4789-8abc-def123456789")
P2 = uuid.UUID("bcdefa12-3456-4789-8abc-def123456789")


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, ImageBatch.__table__])
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def _get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    with factory() as db:
        users = [User(email=f"u{i}@example.com", is_email_verified=True) for i in range(3)]
        db.add_all(users)
        db.commit()
        ids = [u.id for u in users]

    app.dependency_overrides[get_db] = _get_db
    _login(admin=True)
    yield types.SimpleNamespace(engine=engine, factory=factory, users=ids)
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)


def _login(admin: bool):
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(
        id=uuid.uuid4(), is_admin=admin, is_active=True
    )


@pytest.fixture
def client(env):
    return TestClient(app)


def _run(env, user_id, run_number, roles, project_id=P1, tier="pro", is_free=False, charged=0, created_at=None):
    """One run: `roles` maps role -> status. The whole charge goes on the
    first row, like settle_run does."""
    with env.factory() as db:
        for index, (role, status) in enumerate(roles.items()):
            db.add(
                ImageBatch(
                    id=uuid.uuid4(), user_id=user_id, project_id=project_id, tier=tier, run_number=run_number,
                    role=role, status=status, candidates=[], quoted_credits=charged, is_free=is_free,
                    charged_credits=charged if index == 0 else 0,
                    created_at=created_at or datetime.now(timezone.utc),
                )
            )
        db.commit()


def _get(client, user_id):
    response = client.get(f"/api/v1/admin/users/{user_id}/image-runs")
    assert response.status_code == 200, response.text
    return response.json()


# --- permissions / lookup -------------------------------------------------------


def test_route_is_admin_only(env, client):
    _login(admin=False)
    assert client.get(f"/api/v1/admin/users/{env.users[0]}/image-runs").status_code == 403
    _login(admin=True)
    assert client.get(f"/api/v1/admin/users/{env.users[0]}/image-runs").status_code == 200


def test_unknown_or_invalid_user_is_404(env, client):
    assert client.get(f"/api/v1/admin/users/{uuid.uuid4()}/image-runs").status_code == 404
    assert client.get("/api/v1/admin/users/not-a-uuid/image-runs").status_code == 404


# --- counts -------------------------------------------------------------------


def test_user_with_no_runs_is_all_zeros(env, client):
    body = _get(client, env.users[0])
    assert body == {
        "user_id": str(env.users[0]),
        "included_runs": 0,
        "paid_runs": 0,
        "failed_runs": 0,
        "running_runs": 0,
        "credits_charged": 0,
    }


def test_included_paid_and_failed_runs(env, client):
    user = env.users[0]
    _run(env, user, 1, {"logo": "succeeded", "section": "succeeded"}, is_free=True)
    _run(env, user, 2, {"logo": "succeeded", "section": "failed"}, charged=5)
    _run(env, user, 3, {"logo": "refused", "section": "failed"})
    body = _get(client, user)
    assert (body["included_runs"], body["paid_runs"], body["failed_runs"], body["running_runs"]) == (1, 1, 1, 0)
    assert body["credits_charged"] == 5


def test_charges_sum_over_runs_and_tiers(env, client):
    user = env.users[0]
    _run(env, user, 1, {"logo": "succeeded", "section": "succeeded"}, is_free=True)
    _run(env, user, 2, {"logo": "succeeded", "section": "succeeded"}, charged=5)
    _run(env, user, 1, {"logo": "succeeded", "section": "failed"}, tier="premium", is_free=True)
    _run(env, user, 2, {"logo": "succeeded"}, tier="premium", charged=7)
    _run(env, user, 1, {"logo": "succeeded"}, project_id=P2, is_free=True)
    body = _get(client, user)
    assert (body["included_runs"], body["paid_runs"]) == (3, 2)
    assert body["credits_charged"] == 12


def test_section_only_success_counts_as_failed(env, client):
    user = env.users[0]
    _run(env, user, 1, {"logo": "failed", "section": "succeeded"})
    body = _get(client, user)
    assert (body["included_runs"], body["paid_runs"], body["failed_runs"]) == (0, 0, 1)
    assert body["credits_charged"] == 0


def test_a_legacy_hero_only_success_counts_as_failed(env, client):
    """T11.1: only the logo makes a run succeeded; a legacy hero row (from
    before AI hero generation was removed) is ignored, without errors."""
    user = env.users[0]
    _run(env, user, 1, {"logo": "failed", "hero": "succeeded"})
    body = _get(client, user)
    assert (body["included_runs"], body["paid_runs"], body["failed_runs"]) == (0, 0, 1)


def test_paid_run_at_zero_price_is_paid_not_included(env, client):
    _run(env, env.users[0], 2, {"logo": "succeeded", "section": "succeeded"}, charged=0)
    body = _get(client, env.users[0])
    assert (body["included_runs"], body["paid_runs"], body["credits_charged"]) == (0, 1, 0)


def test_active_run_is_running_until_stale(env, client):
    user = env.users[0]
    _run(env, user, 1, {"logo": "running", "section": "queued"})
    _run(env, user, 2, {"logo": "running", "section": "running"}, created_at=datetime.now(timezone.utc) - timedelta(days=1))
    body = _get(client, user)
    assert (body["running_runs"], body["failed_runs"]) == (1, 1)


def test_rows_without_tier_are_ignored(env, client):
    user = env.users[0]
    with env.factory() as db:
        db.add(ImageBatch(id=uuid.uuid4(), user_id=user, project_id=None, tier=None, run_number=None, role="logo",
                          status="succeeded", candidates=[], is_free=True, charged_credits=9))
        db.commit()
    assert _get(client, user)["credits_charged"] == 0
    assert _get(client, user)["included_runs"] == 0


def test_runs_of_other_users_are_not_counted(env, client):
    _run(env, env.users[1], 1, {"logo": "succeeded"}, is_free=True)
    assert _get(client, env.users[0])["included_runs"] == 0
    assert _get(client, env.users[1])["included_runs"] == 1


# --- one grouped query --------------------------------------------------------


def test_stats_for_many_users_is_one_query(env):
    for index, user in enumerate(env.users):
        _run(env, user, 1, {"logo": "succeeded", "section": "succeeded"}, is_free=True)
        _run(env, user, 2, {"logo": "succeeded"}, charged=index + 1)
        _run(env, user, 3, {"logo": "failed"})
    statements = []

    def _count(conn, cursor, statement, *args):
        statements.append(statement)

    with env.factory() as db:
        event.listen(env.engine, "before_cursor_execute", _count)
        try:
            stats = admin_user_images_service.image_run_stats(db, env.users + [uuid.uuid4()])
        finally:
            event.remove(env.engine, "before_cursor_execute", _count)
    assert len(statements) == 1
    for index, user in enumerate(env.users):
        assert (stats[user].included_runs, stats[user].paid_runs, stats[user].failed_runs) == (1, 1, 1)
        assert stats[user].credits_charged == index + 1
    assert len(stats) == len(env.users) + 1


def test_no_users_runs_no_query(env):
    with env.factory() as db:
        assert admin_user_images_service.image_run_stats(db, []) == {}


# --- users list columns ---------------------------------------------------------


def test_users_list_has_image_run_columns(env, client, monkeypatch):
    user, other = env.users[0], env.users[1]
    _run(env, user, 1, {"logo": "succeeded", "section": "succeeded"}, is_free=True)
    _run(env, user, 2, {"logo": "succeeded"}, charged=5)
    _run(env, user, 3, {"logo": "failed"})

    def _list_users(db, *, search=None, page=1, page_size=25):
        items = [
            admin_users_service.UserListItem(
                user_id=uid, email=f"{uid}@example.com", is_admin=False, is_active=True,
                wallet_balance=0, projects_count=0, created_at=datetime(2026, 11, 29, tzinfo=timezone.utc),
            )
            for uid in (user, other)
        ]
        return admin_users_service.UserListPage(items=items, total=2)

    calls = []
    real = admin_user_images_service.image_run_stats

    def _stats(db, user_ids, now=None):
        calls.append(list(user_ids))
        return real(db, user_ids, now)

    monkeypatch.setattr(admin_users_service, "list_users", _list_users)
    monkeypatch.setattr(admin_user_images_service, "image_run_stats", _stats)
    response = client.get("/api/v1/admin/users")
    assert response.status_code == 200, response.text
    items = {row["user_id"]: row for row in response.json()["items"]}
    assert (items[str(user)]["image_runs_included"], items[str(user)]["image_runs_paid"]) == (1, 1)
    assert (items[str(other)]["image_runs_included"], items[str(other)]["image_runs_paid"]) == (0, 0)
    # The existing fields are still there, unchanged.
    assert set(items[str(user)]) == {
        "user_id", "email", "is_admin", "is_active", "wallet_balance", "projects_count", "created_at",
        "image_runs_included", "image_runs_paid",
    }
    assert len(calls) == 1
