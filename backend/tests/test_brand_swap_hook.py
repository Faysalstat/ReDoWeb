"""Phase 2 T3.10: the brand re-apply hook at the end of generate_full_site_task
and run_seo_task. The task sessions are the recording fakes of the T4.0 pins
(Project / GenerationJob are Postgres-only); brand selection queries go to a
real SQLite session. No AI or HTTP calls."""
import shutil
import uuid
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import BrandImageSelection, ImageBatch, User
from app.services import brand_swap_service
from tests.test_redesign_pins import (  # noqa: F401  (fixtures)
    TASK_PROJECT_ID,
    full_site_task_env,
    seo_task_env,
)

# The selection rows' project id. TASK_PROJECT_ID's hex is all digits, which
# SQLite's NUMERIC affinity for the UUID column turns into a float, so the
# fake project gets this id instead (files still live under TASK_PROJECT_ID).
PID = uuid.UUID("abcdef12-3456-4789-8abc-def123456789")
ORIGINAL_IMG = '<img src="images/logo.png" width="120" height="40">'
SWAPPED_IMG = '<img src="images/brand-logo.png" width="80" height="40">'


def _png(size, color=(10, 120, 10)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


CANDIDATE = _png((80, 40))


@pytest.fixture
def real_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[User.__table__, ImageBatch.__table__, BrandImageSelection.__table__])
    with Session(bind=engine) as session:
        yield session


def _hybrid(fake, real):
    """The task's fake session, with brand-selection calls (and the lock's
    get_bind) answered by the real SQLite session."""
    brand_models = (BrandImageSelection, ImageBatch)
    fake_query, fake_get, fake_commit = fake.query, fake.get, fake.commit

    def query(target):
        if any(target is m for m in brand_models):
            fake.events.append(("query", target.__name__))
            return real.query(target)
        return fake_query(target)

    def get(model, key):
        if any(model is m for m in brand_models):
            fake.events.append(("get", model.__name__))
            return real.get(model, key)
        return fake_get(model, key)

    def commit():
        fake_commit()
        real.commit()

    def rollback():
        fake.events.append(("rollback",))
        real.rollback()

    fake.query, fake.get, fake.commit, fake.rollback = query, get, commit, rollback
    fake.get_bind = real.get_bind
    fake.project.id = PID
    return fake


def _select_logo(root: Path, db) -> BrandImageSelection:
    path = root / "brand_candidates" / "pro" / "1" / "logo-1.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(CANDIDATE)
    user = User(email="hook@example.com")
    db.add(user)
    db.flush()
    batch = ImageBatch(
        user_id=user.id, project_id=PID, tier="pro", run_number=1, role="logo", status="succeeded",
        candidates=[{"id": "logo-1", "path": "brand_candidates/pro/1/logo-1.png", "passed": True}],
    )
    db.add(batch)
    db.flush()
    sel = BrandImageSelection(project_id=PID, tier="pro", role="logo", batch_id=batch.id, candidate_id="logo-1", version=0)
    db.add(sel)
    db.commit()
    return sel


def _preview(root: Path) -> Path:
    preview = root / "generated" / "pro"
    (preview / "images").mkdir(parents=True, exist_ok=True)
    (preview / "index.html").write_text(f"<html><head><title>Acme</title></head><body>{ORIGINAL_IMG}</body></html>", encoding="utf-8")
    (preview / "images" / "logo.png").write_bytes(_png((300, 100), (0, 0, 255)))
    return preview


# --- full site --------------------------------------------------------------


def _build_full_from_preview(env, monkeypatch, fail=False):
    """generate_full_site's contract: preview files copied into full/, plus
    new pages (here one that still references the original logo)."""
    real_build = env.task.generate_full_site

    def build(project_root, tier, **kwargs):
        if fail:
            raise RuntimeError("model fell over")
        preview = project_root / "generated" / tier
        full = preview / "full"
        for p in preview.rglob("*"):
            rel = p.relative_to(preview)
            if p.is_file() and rel.parts[0] not in ("full", "seo"):
                (full / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, full / rel)
        (full / "about-us.html").write_text(f"<header>{ORIGINAL_IMG}</header><p>About</p>", encoding="utf-8")
        return real_build(project_root, tier, **kwargs)

    monkeypatch.setattr(env.task, "generate_full_site", build)


def test_full_site_build_uses_the_chosen_logo(full_site_task_env, real_db, monkeypatch):
    env = full_site_task_env
    preview = _preview(env.root)
    sel = _select_logo(env.root, real_db)
    brand_swap_service.apply_selection(env.root, sel, env.root / "brand_candidates/pro/1/logo-1.png")
    real_db.commit()
    assert sel.details["dirs"] == {"preview": "applied"}
    _hybrid(env.session, real_db)
    _build_full_from_preview(env, monkeypatch)

    env.task.generate_full_site_task(TASK_PROJECT_ID, "pro", str(env.job.id))

    assert env.job.overall_status == "succeeded"
    full = preview / "full"
    assert SWAPPED_IMG in (full / "index.html").read_text(encoding="utf-8")
    assert (full / "about-us.html").read_text(encoding="utf-8") == f"<header>{SWAPPED_IMG}</header><p>About</p>"
    assert (full / "images" / "brand-logo.png").read_bytes() == CANDIDATE
    real_db.expire_all()
    row = real_db.get(BrandImageSelection, sel.id)
    assert row.version == 2 and row.details["dirs"] == {"preview": "applied", "full": "applied"}
    # The hook runs after the job's own commit, in its own transaction.
    events = env.session.events
    assert events.index(("query", "BrandImageSelection")) > events.index(("commit",))
    assert events[-2:] == [("commit",), ("close",)]

    # Original restores the new full/ build to what the generator wrote.
    brand_swap_service.restore_original(env.root, row)
    assert ORIGINAL_IMG in (full / "index.html").read_text(encoding="utf-8")
    assert (full / "about-us.html").read_text(encoding="utf-8") == f"<header>{ORIGINAL_IMG}</header><p>About</p>"


def test_full_site_reapply_failure_keeps_the_job_succeeded(full_site_task_env, real_db, monkeypatch, caplog):
    env = full_site_task_env
    _preview(env.root)
    _select_logo(env.root, real_db)
    _hybrid(env.session, real_db)
    _build_full_from_preview(env, monkeypatch)

    def boom(*args, **kwargs):
        raise RuntimeError("selection table unreachable")

    monkeypatch.setattr(brand_swap_service, "reapply_if_selected", boom)
    with caplog.at_level("WARNING"):
        result = env.task.generate_full_site_task(TASK_PROJECT_ID, "pro", str(env.job.id))
    assert result["output_dir"] == "generated/pro/full"
    assert env.job.overall_status == "succeeded"
    assert ("rollback",) in env.session.events
    assert any(getattr(r, "event", None) == "brand_swap.reapply_failed" for r in caplog.records)


def test_failed_full_site_job_does_not_reapply(full_site_task_env, real_db, monkeypatch):
    env = full_site_task_env
    _preview(env.root)
    _select_logo(env.root, real_db)
    _hybrid(env.session, real_db)
    _build_full_from_preview(env, monkeypatch, fail=True)
    called = []
    monkeypatch.setattr(brand_swap_service, "reapply_after_build", lambda *a: called.append(a))
    with pytest.raises(RuntimeError):
        env.task.generate_full_site_task(TASK_PROJECT_ID, "pro", str(env.job.id))
    assert env.job.overall_status == "failed"
    assert called == []


# --- SEO --------------------------------------------------------------------


def test_seo_copy_uses_the_chosen_logo(seo_task_env, real_db):
    env = seo_task_env
    preview = env.root / "generated" / "pro"
    (preview / "images" / "logo.png").write_bytes(_png((300, 100), (0, 0, 255)))
    sel = _select_logo(env.root, real_db)
    brand_swap_service.apply_selection(env.root, sel, env.root / "brand_candidates/pro/1/logo-1.png")
    real_db.commit()
    _hybrid(env.session, real_db)

    result = env.task.run_seo_task(TASK_PROJECT_ID, "pro", str(env.job.id))

    assert result["output_dir"] == "generated/pro/seo"
    assert env.job.overall_status == "succeeded"
    seo = preview / "seo"
    html = (seo / "index.html").read_text(encoding="utf-8")
    assert "<title>Acme | Home</title>" in html and SWAPPED_IMG in html
    assert (seo / "images" / "brand-logo.png").read_bytes() == CANDIDATE
    real_db.expire_all()
    row = real_db.get(BrandImageSelection, sel.id)
    assert row.details["dirs"] == {"preview": "applied", "seo": "applied"}
    assert env.persisted[-1]["status"] == "succeeded"

    brand_swap_service.restore_original(env.root, row)
    assert (seo / "index.html").read_text(encoding="utf-8") == (
        f"<html><head><title>Acme | Home</title></head><body>{ORIGINAL_IMG}</body></html>"
    )


def test_seo_reapply_failure_keeps_the_job_succeeded(seo_task_env, real_db, monkeypatch, caplog):
    env = seo_task_env
    _select_logo(env.root, real_db)
    _hybrid(env.session, real_db)

    def boom(*args, **kwargs):
        raise OSError("disk went away")

    monkeypatch.setattr(brand_swap_service, "apply_selection", boom)
    with caplog.at_level("WARNING"):
        result = env.task.run_seo_task(TASK_PROJECT_ID, "pro", str(env.job.id))
    assert result["output_dir"] == "generated/pro/seo"
    assert env.job.overall_status == "succeeded"
    assert env.persisted[-1]["status"] == "succeeded"
    assert any(getattr(r, "event", None) == "brand_swap.reapply_failed" for r in caplog.records)


def test_failed_seo_job_does_not_reapply(seo_task_env, real_db, monkeypatch):
    env = seo_task_env
    _select_logo(env.root, real_db)
    _hybrid(env.session, real_db)
    called = []
    monkeypatch.setattr(brand_swap_service, "reapply_after_build", lambda *a: called.append(a))

    def failing_pass(*args, **kwargs):
        raise RuntimeError("model fell over")

    monkeypatch.setattr(env.task, "run_seo_pass", failing_pass)
    with pytest.raises(RuntimeError):
        env.task.run_seo_task(TASK_PROJECT_ID, "pro", str(env.job.id))
    assert env.job.overall_status == "failed"
    assert called == []
