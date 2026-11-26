"""Phase 2 foundations (T1.1): model metadata and migration wiring.

project_drafts / image_batches use Postgres-only types (JSONB) and projects
uses INET, so none of them can be created in the SQLite test DB -- these
tests check the declared metadata instead of a live table.
"""
import importlib.util
from pathlib import Path

from app.models import ImageBatch, Project, ProjectDraft, SubmissionLog

_MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "2851f1f6b786_phase2_foundations.py"
)


def _index(table, name):
    return next(ix for ix in table.indexes if ix.name == name)


def test_project_kind_defaults_to_redesign():
    col = Project.__table__.c.kind
    assert col.nullable is False
    assert col.server_default.arg == "redesign"
    assert col.default.arg == "redesign"


def test_project_source_url_nullable_but_submission_log_url_not():
    assert Project.__table__.c.source_url.nullable is True
    assert SubmissionLog.__table__.c.url.nullable is False


def test_project_brand_draft_fk_is_use_alter():
    (fk,) = Project.__table__.c.brand_draft_id.foreign_keys
    assert fk.target_fullname == "project_drafts.id"
    assert fk.use_alter is True
    assert fk.constraint.name == "fk_projects_brand_draft_id"
    assert Project.__table__.c.brand_draft_id.nullable is True


def test_project_drafts_one_active_draft_per_user_per_kind():
    ix = _index(ProjectDraft.__table__, "uq_project_drafts_active_user_kind")
    assert ix.unique is True
    assert [c.name for c in ix.columns] == ["user_id", "kind"]
    where = ix.dialect_options["postgresql"]["where"]
    assert str(where) == "submitted_project_id IS NULL"
    (fk,) = ProjectDraft.__table__.c.submitted_project_id.foreign_keys
    assert fk.target_fullname == "projects.id"


def test_image_batches_columns_and_user_index():
    t = ImageBatch.__table__
    assert t.c.user_id.nullable is False
    assert t.c.draft_id.nullable is True
    assert t.c.project_id.nullable is True
    ix = _index(t, "ix_image_batches_user_id_created_at")
    assert [c.name for c in ix.columns] == ["user_id", "created_at"]


def test_migration_revision_chain():
    spec = importlib.util.spec_from_file_location("phase2_foundations_migration", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "2851f1f6b786"
    assert module.down_revision == "e7b1c4d9a2f6"
    assert callable(module.upgrade) and callable(module.downgrade)
