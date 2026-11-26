"""project_display: the non-null `source_url` every API response returns
(docs/PRD-phase2.md section 10, row 1). A redesign's URL must come back
byte-identical; only a project without a URL gets a label."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.schemas.admin.projects import AdminProjectListItem
from app.schemas.project import ProjectListItem, ProjectStatusResponse
from app.services import admin_analytics_service
from app.services.project_display import (
    NEW_SITE_LABEL,
    current_site_names,
    display_source,
    project_display_source,
)


def _project(source_url, kind="redesign"):
    return SimpleNamespace(source_url=source_url, kind=kind)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/",
        "http://example.com",
        "https://sub.example.co.uk/path/page.html?q=1&x=%20y#frag",
        "https://xn--bcher-kva.example/",
        "  https://padded.example/  ",
        "https://example.com/New site",
    ],
)
def test_redesign_returns_url_unchanged(url):
    # Even with a site name available, a set URL always wins, untouched.
    assert project_display_source(_project(url), "Acme") == url
    assert project_display_source(_project(url)) is url
    assert display_source(url, "Acme") == url


def test_new_site_with_site_name():
    assert project_display_source(_project(None, "new"), "Acme Bakery") == "Acme Bakery (new site)"


def test_new_site_site_name_is_trimmed():
    assert project_display_source(_project(None, "new"), "  Acme  ") == "Acme (new site)"


@pytest.mark.parametrize("site_name", [None, "", "   "])
def test_new_site_without_site_name(site_name):
    assert project_display_source(_project(None, "new"), site_name) == NEW_SITE_LABEL == "New site"


def test_current_site_names_skips_query_when_no_ids():
    class NoQueryDb:
        def execute(self, *args, **kwargs):
            raise AssertionError("no query expected for a page of redesigns")

    assert current_site_names(NoQueryDb(), []) == {}


def test_schemas_default_kind_to_redesign():
    now = datetime.now(timezone.utc)
    item = ProjectListItem(project_id="p", source_url="https://example.com/", status="ready", created_at=now)
    assert item.kind == "redesign"
    status = ProjectStatusResponse(project_id="p", status="ready", source_url="https://example.com/")
    assert status.kind == "redesign"
    admin_item = AdminProjectListItem(
        project_id="p", source_url="https://example.com/", status="ready", owner_email="a@b.c", created_at=now
    )
    assert admin_item.kind == "redesign"


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeDb:
    """Answers db.scalar (the count) and db.execute in call order."""

    def __init__(self, execute_results, total):
        self._execute_results = list(execute_results)
        self._total = total
        self.execute_calls = 0

    def scalar(self, *args, **kwargs):
        return self._total

    def execute(self, *args, **kwargs):
        self.execute_calls += 1
        return _Result(self._execute_results.pop(0))


def test_cost_by_project_redesign_rows_unchanged_and_no_extra_query():
    pid = uuid.uuid4()
    db = _FakeDb([[(pid, "https://example.com/", 1.5, 3)]], total=1)
    page = admin_analytics_service.cost_by_project(db, days=30)
    assert db.execute_calls == 1
    assert page.items[0].source_url == "https://example.com/"
    assert page.total == 1


def test_cost_by_project_null_url_gets_display_label():
    named, unnamed = uuid.uuid4(), uuid.uuid4()
    db = _FakeDb(
        [
            [(named, None, 2.0, 1), (unnamed, None, 1.0, 1)],
            [(named, "Acme")],  # current_site_names lookup
        ],
        total=2,
    )
    page = admin_analytics_service.cost_by_project(db, days=30)
    assert [item.source_url for item in page.items] == ["Acme (new site)", "New site"]
