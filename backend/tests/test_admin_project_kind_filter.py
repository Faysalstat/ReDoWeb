"""Admin projects list `kind` filter (FR-P2-42, T8.3). Project is
Postgres-only, so the clause builder is tested by compiling it with the
postgresql dialect, and the route is tested with the service faked out."""

import types

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.auth.dependencies import get_current_user
from app.db.session import get_db
from app.main import app
from app.models import Project
from app.services import admin_analytics_service
from app.services.admin_analytics_service import ProjectListPage, _kind_filter

ADMIN_USER = types.SimpleNamespace(id="22222222-2222-2222-2222-222222222222", is_admin=True, is_active=True)


def _sql(clause) -> str:
    return str(clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.parametrize("kind", [None, ""])
def test_no_kind_means_no_filter(kind):
    assert _kind_filter(kind) is None


@pytest.mark.parametrize("kind", ["redesign", "new"])
def test_kind_filter_compares_project_kind(kind):
    assert _sql(_kind_filter(kind)) == f"projects.kind = '{kind}'"


def test_kind_filter_value_is_bound_not_inlined():
    compiled = _kind_filter("new").compile(dialect=postgresql.dialect())
    assert "projects.kind = %(kind_1)s" == str(compiled)
    assert compiled.params == {"kind_1": "new"}


def test_kind_filter_in_query_adds_where_clause():
    sql = _sql(select(Project.id).where(_kind_filter("new")))
    assert "WHERE projects.kind = 'new'" in sql


@pytest.fixture
def admin_client(monkeypatch):
    calls: list[dict] = []

    def fake_list_projects(db, **kwargs):
        calls.append(kwargs)
        return ProjectListPage(items=[], total=0)

    monkeypatch.setattr(admin_analytics_service, "list_projects", fake_list_projects)

    def _get_db():
        yield None

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: ADMIN_USER
    try:
        yield TestClient(app), calls
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def test_route_rejects_unknown_kind(admin_client):
    client, calls = admin_client
    resp = client.get("/api/v1/admin/projects", params={"kind": "foo"})
    assert resp.status_code == 422
    assert calls == []


@pytest.mark.parametrize("kind", ["redesign", "new"])
def test_route_passes_valid_kind_to_service(admin_client, kind):
    client, calls = admin_client
    resp = client.get("/api/v1/admin/projects", params={"kind": kind})
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "total": 0, "page": 1, "page_size": 25}
    assert calls[-1]["kind"] == kind


def test_route_without_kind_passes_none(admin_client):
    client, calls = admin_client
    resp = client.get("/api/v1/admin/projects")
    assert resp.status_code == 200
    assert calls[-1]["kind"] is None


# --- kind combined with status / tier / search (T9.3a) ------------------------


class _RecordingSession:
    """Records the statements list_projects builds; returns an empty page."""

    def __init__(self):
        self.statements: list = []

    def scalar(self, stmt):
        self.statements.append(stmt)
        return 0

    def execute(self, stmt):
        self.statements.append(stmt)
        return types.SimpleNamespace(all=lambda: [])


def _list_sql(**kwargs) -> str:
    db = _RecordingSession()
    page = admin_analytics_service.list_projects(db, **kwargs)
    assert page.items == [] and page.total == 0
    # statements[0] is the count over the filtered query, statements[1] the page.
    assert len(db.statements) == 2
    return _sql(db.statements[1])


def test_kind_and_status_are_both_applied():
    sql = _list_sql(kind="new", status="ready")
    assert "projects.kind = 'new'" in sql
    assert "projects.status = 'ready'" in sql
    assert "projects.kind = 'new' AND" in sql or "AND projects.kind = 'new'" in sql


def test_kind_and_tier_are_both_applied():
    sql = _list_sql(kind="redesign", tier="pro")
    assert "projects.kind = 'redesign'" in sql
    assert "generation_jobs.tier = 'pro'" in sql


def test_kind_status_tier_and_search_together():
    sql = _list_sql(kind="new", status="failed", tier="premium", search="bakery")
    for fragment in (
        "projects.kind = 'new'",
        "projects.status = 'failed'",
        "generation_jobs.tier = 'premium'",
        "%bakery%",
    ):
        assert fragment in sql, fragment


def test_count_query_uses_the_same_filters():
    db = _RecordingSession()
    admin_analytics_service.list_projects(db, kind="new", status="ready", tier="pro")
    count_sql = _sql(db.statements[0])
    for fragment in ("projects.kind = 'new'", "projects.status = 'ready'", "generation_jobs.tier = 'pro'"):
        assert fragment in count_sql, fragment


def test_route_passes_kind_with_status_and_tier(admin_client):
    client, calls = admin_client
    resp = client.get("/api/v1/admin/projects", params={"kind": "new", "status": "ready", "tier": "pro"})
    assert resp.status_code == 200
    assert calls[-1]["kind"] == "new"
    assert calls[-1]["status"] == "ready"
    assert calls[-1]["tier"] == "pro"
