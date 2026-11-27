"""Phase 2 T4.5: tier_actions_service.latest_page_count's new-site fallback
(docs/phase2-implementation-plan.md M4 "Page count", PRD-phase2 FR-P2-23).
The redesign behaviour itself is pinned in tests/test_redesign_pins.py."""

import json
import logging
import types
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.models import CrawlSnapshot
from app.services import tier_actions_service


@pytest.fixture
def snapshot_session():
    """crawl_snapshots alone compiles on SQLite; projects (INET/JSONB) isn't
    needed because the caller passes the project's kind in."""
    engine = create_engine("sqlite:///:memory:")
    CrawlSnapshot.__table__.create(engine)
    statements: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    session = Session(bind=engine)
    session.statements = statements
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def storage(tmp_path, monkeypatch):
    fake = types.SimpleNamespace(storage_root=str(tmp_path), max_pages=20)
    monkeypatch.setattr(tier_actions_service, "get_settings", lambda: fake)
    return tmp_path


def _write_metadata(root, project_id, payload) -> None:
    project_root = root / "projects" / str(project_id)
    project_root.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    (project_root / "metadata.json").write_text(text, encoding="utf-8")


def _fallback_events(caplog):
    return [r for r in caplog.records if getattr(r, "event", None) == "tier_actions.page_count_fallback"]


def test_redesign_with_snapshot_uses_snapshot(snapshot_session, storage):
    project_id = uuid.uuid4()
    snapshot_session.add(
        CrawlSnapshot(project_id=project_id, page_count=4, crawl_finished_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    )
    snapshot_session.commit()
    # A metadata.json with a different count must not matter for redesign.
    _write_metadata(storage, project_id, {"page_count": 9})
    assert tier_actions_service.latest_page_count(snapshot_session, project_id, kind="redesign") == 4
    assert tier_actions_service.latest_page_count(snapshot_session, project_id) == 4


def test_snapshot_wins_for_new_kind_too(snapshot_session, storage):
    project_id = uuid.uuid4()
    snapshot_session.add(
        CrawlSnapshot(project_id=project_id, page_count=2, crawl_finished_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    )
    snapshot_session.commit()
    _write_metadata(storage, project_id, {"page_count": 9})
    assert tier_actions_service.latest_page_count(snapshot_session, project_id, kind="new") == 2


def test_redesign_without_snapshot_is_one_and_ignores_metadata(snapshot_session, storage, caplog):
    project_id = uuid.uuid4()
    _write_metadata(storage, project_id, {"page_count": 5})
    with caplog.at_level(logging.WARNING):
        assert tier_actions_service.latest_page_count(snapshot_session, project_id, kind="redesign") == 1
        assert tier_actions_service.latest_page_count(snapshot_session, project_id) == 1
    assert _fallback_events(caplog) == []


def test_new_site_reads_metadata_page_count(snapshot_session, storage):
    project_id = uuid.uuid4()
    _write_metadata(storage, project_id, {"kind": "new", "page_count": 3, "pages": []})
    assert tier_actions_service.latest_page_count(snapshot_session, project_id, kind="new") == 3


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (None, "missing"),
        ("{not json", "unreadable"),
        ("[1, 2]", "unreadable"),
        ({"page_count": 0}, "invalid"),
        ({"page_count": "3"}, "invalid"),
        ({"page_count": True}, "invalid"),
        ({}, "invalid"),
    ],
)
def test_new_site_bad_metadata_falls_back_to_one(snapshot_session, storage, caplog, payload, reason):
    project_id = uuid.uuid4()
    if payload is not None:
        _write_metadata(storage, project_id, payload)
    with caplog.at_level(logging.WARNING, logger="app.services.tier_actions_service"):
        assert tier_actions_service.latest_page_count(snapshot_session, project_id, kind="new") == 1
    events = _fallback_events(caplog)
    assert len(events) == 1
    assert events[0].reason == reason
    assert events[0].project_id == str(project_id)


def test_new_site_page_count_capped_at_max_pages(snapshot_session, storage):
    project_id = uuid.uuid4()
    _write_metadata(storage, project_id, {"page_count": 57})
    assert tier_actions_service.latest_page_count(snapshot_session, project_id, kind="new") == 20


def test_only_the_snapshot_query_runs(snapshot_session, storage):
    """No Project lookup: the snapshot query is the only SQL, with or
    without a snapshot (the kind comes from the caller's Project row)."""
    with_snapshot = uuid.uuid4()
    snapshot_session.add(
        CrawlSnapshot(project_id=with_snapshot, page_count=6, crawl_finished_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    )
    snapshot_session.commit()
    _write_metadata(storage, uuid.UUID(int=1), {"page_count": 3})
    snapshot_session.statements.clear()

    assert tier_actions_service.latest_page_count(snapshot_session, with_snapshot, kind="new") == 6
    assert tier_actions_service.latest_page_count(snapshot_session, uuid.UUID(int=1), kind="new") == 3
    assert len(snapshot_session.statements) == 2
    assert all("crawl_snapshots" in s and "projects" not in s for s in snapshot_session.statements)
