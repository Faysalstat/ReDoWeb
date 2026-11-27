"""T9.2: daily cleanup of expired wizard drafts' folders (FR-P2-9).

project_drafts / image_batches are real SQLite tables here (conftest's JSONB
hook); storage goes to a tmp_path. The worker-hook tests monkeypatch both
passes and SessionLocal, since the advisory lock is Postgres-only.
"""

import os
import subprocess
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models import ImageBatch, ProjectDraft, User
from app.services import storage_cleanup_service as svc
from app.workers import storage_cleanup as worker

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
PAST = NOW - timedelta(days=1)
FUTURE = NOW + timedelta(days=1)


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    return tmp_path


@pytest.fixture
def db(storage):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, ProjectDraft.__table__, ImageBatch.__table__])
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    user = User(email="me@example.com", is_email_verified=True)
    session.add(user)
    session.commit()
    session.info["user_id"] = user.id
    yield session
    session.close()


def _draft(db, expires_at, submitted=False, kind="new"):
    draft = ProjectDraft(
        id=uuid.uuid4(), user_id=db.info["user_id"], kind=kind, answers={"a": 1}, expires_at=expires_at,
        submitted_project_id=uuid.uuid4() if submitted else None,
    )
    db.add(draft)
    db.commit()
    return draft.id


def _files(storage, draft_id, size=100):
    folder = storage / "drafts" / str(draft_id) / "candidates"
    folder.mkdir(parents=True)
    (folder / "logo-1.png").write_bytes(b"x" * size)
    return folder.parent


def _batch(db, draft_id, status):
    db.add(ImageBatch(id=uuid.uuid4(), user_id=db.info["user_id"], draft_id=draft_id, role="logo", status=status))
    db.commit()


# --- pure decision -------------------------------------------------------------


def test_drafts_to_clean_picks_expired_submitted_or_not_and_skips_busy():
    a, b, c, d = (uuid.uuid4() for _ in range(4))
    rows = [(a, PAST, None), (b, FUTURE, None), (c, PAST, uuid.uuid4()), (d, PAST, None)]
    assert svc.drafts_to_clean(rows, NOW, busy_draft_ids={d}) == [a, c]
    # Naive datetimes (SQLite) are treated as UTC.
    assert svc.drafts_to_clean([(a, PAST.replace(tzinfo=None), None)], NOW) == [a]
    # Exactly at expiry is not yet "< now".
    assert svc.drafts_to_clean([(a, NOW, None)], NOW) == []


# --- filesystem step -----------------------------------------------------------


def test_apply_dry_run_reports_bytes_and_deletes_nothing(storage):
    did = uuid.uuid4()
    folder = _files(storage, did, size=250)
    assert svc.apply_draft_cleanup(storage, [did], dry_run=True) == 250
    assert folder.is_dir()
    assert svc.apply_draft_cleanup(storage, [did]) == 250
    assert not folder.exists()
    # Missing folder: skipped, nothing freed.
    assert svc.apply_draft_cleanup(storage, [did]) == 0


def test_apply_rejects_crafted_ids(storage):
    victim = storage / "drafts" / ".." / "projects"
    (storage / "projects" / "keep").mkdir(parents=True)
    (storage / "drafts").mkdir()
    for bad in ("../projects", "..", "", "drafts/../projects", str(victim)):
        assert svc.apply_draft_cleanup(storage, [bad]) == 0
    assert (storage / "projects" / "keep").is_dir()


def test_apply_does_not_follow_a_symlinked_draft_folder(storage):
    outside = storage / "projects" / "victim"
    outside.mkdir(parents=True)
    (outside / "index.html").write_bytes(b"keep")
    (storage / "drafts").mkdir()
    did = uuid.uuid4()
    link = storage / "drafts" / str(did)
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        # Windows without symlink rights: a directory junction needs none,
        # and isn't reported by is_symlink(), so it exercises the resolve check.
        if os.name != "nt":
            pytest.skip("symlinks not permitted here")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    assert link.exists()
    assert svc.apply_draft_cleanup(storage, [did]) == 0
    assert (outside / "index.html").read_bytes() == b"keep"


# --- DB pass -------------------------------------------------------------------


def test_expired_unsubmitted_folder_deleted_row_kept(db, storage):
    did = _draft(db, PAST)
    folder = _files(storage, did, size=100)
    _batch(db, did, "succeeded")
    report = svc.cleanup_expired_drafts(db, now=NOW)
    assert not folder.exists()
    assert (report.drafts_checked, report.drafts_cleaned, report.bytes_freed) == (1, 1, 100)
    assert db.query(ProjectDraft).filter_by(id=did).one().answers == {"a": 1}
    assert db.query(ImageBatch).filter_by(draft_id=did).count() == 1


def test_expired_submitted_folder_deleted_too(db, storage):
    did = _draft(db, PAST, submitted=True)
    folder = _files(storage, did)
    svc.cleanup_expired_drafts(db, now=NOW)
    assert not folder.exists()
    assert db.query(ProjectDraft).filter_by(id=did).one().submitted_project_id is not None


def test_not_expired_kept(db, storage):
    did = _draft(db, FUTURE)
    folder = _files(storage, did)
    report = svc.cleanup_expired_drafts(db, now=NOW)
    assert folder.is_dir()
    assert (report.drafts_checked, report.drafts_cleaned) == (0, 0)


@pytest.mark.parametrize("status", ["queued", "running"])
def test_in_flight_batch_skips_draft(db, storage, status):
    did = _draft(db, PAST)
    folder = _files(storage, did)
    _batch(db, did, status)
    report = svc.cleanup_expired_drafts(db, now=NOW)
    assert folder.is_dir()
    assert (report.drafts_cleaned, report.drafts_skipped_busy) == (0, 1)


def test_dry_run_pass_deletes_nothing_but_reports(db, storage, caplog):
    did = _draft(db, PAST)
    folder = _files(storage, did, size=300)
    with caplog.at_level("INFO"):
        report = svc.cleanup_expired_drafts(db, now=NOW, dry_run=True)
    assert folder.is_dir()
    assert report.dry_run and report.bytes_freed == 300
    events = [r for r in caplog.records if getattr(r, "event", None) == "storage.draft_cleanup"]
    assert events and events[-1].bytes_freed == 300 and events[-1].dry_run is True


def test_expired_draft_without_folder_is_not_counted(db, storage):
    _draft(db, PAST)
    report = svc.cleanup_expired_drafts(db, now=NOW)
    assert (report.drafts_checked, report.drafts_cleaned, report.bytes_freed) == (1, 0, 0)


def test_one_bad_draft_does_not_stop_the_rest(db, storage, monkeypatch):
    first, second = _draft(db, PAST), _draft(db, PAST, kind="redesign_assets")
    _files(storage, first)
    folder2 = _files(storage, second)
    real = svc.apply_draft_cleanup

    def _flaky(root, ids, dry_run=False):
        if ids == [first]:
            raise OSError("disk says no")
        return real(root, ids, dry_run=dry_run)

    monkeypatch.setattr(svc, "apply_draft_cleanup", _flaky)
    report = svc.cleanup_expired_drafts(db, now=NOW)
    assert not folder2.exists()
    assert report.drafts_cleaned == 1 and len(report.errors) == 1


# --- worker hook ---------------------------------------------------------------


class _FakeSession:
    def close(self):
        pass


def _hook(monkeypatch, project_fn, draft_fn):
    calls = []

    def _project(db, dry_run=False):
        calls.append("project")
        return project_fn()

    def _drafts(db, dry_run=False):
        calls.append("drafts")
        return draft_fn()

    monkeypatch.setattr(worker, "SessionLocal", _FakeSession)
    monkeypatch.setattr(worker, "run_storage_cleanup", _project)
    monkeypatch.setattr(worker, "cleanup_expired_drafts", _drafts)
    return calls


def _boom():
    raise RuntimeError("boom")


def test_project_pass_failure_does_not_stop_draft_pass(monkeypatch):
    draft_report = svc.DraftCleanupReport(dry_run=False)
    calls = _hook(monkeypatch, _boom, lambda: draft_report)
    assert worker.run_all_passes() == (None, draft_report)
    assert calls == ["project", "drafts"]


def test_draft_pass_failure_does_not_stop_project_pass(monkeypatch):
    project_report = svc.CleanupReport(dry_run=False, retention_days=45)
    calls = _hook(monkeypatch, lambda: project_report, _boom)
    assert worker.run_all_passes() == (project_report, None)
    assert calls == ["project", "drafts"]
