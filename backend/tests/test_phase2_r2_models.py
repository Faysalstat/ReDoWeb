"""Phase 2 R2 schema (T3.7): image_batches run columns and
brand_image_selections.

brand_image_selections / image_batches declare JSONB; conftest.py renders it
as JSON on SQLite, so the tables can be created here. The FK to `projects`
(INET, not creatable on SQLite) is emitted but not enforced by SQLite.
The migration itself is run up and down against a stub SQLite schema shaped
like the pre-R2 image_batches table -- never against a real database.
"""
import importlib.util
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import BrandImageSelection, ImageBatch, User

_MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "f1eb28eeeedb_phase2_r2_image_runs.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("phase2_r2_migration", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_image_batches_r2_columns_and_index():
    t = ImageBatch.__table__
    for name in ("tier", "run_number", "quoted_credits"):
        assert t.c[name].nullable is True
    assert t.c.tier.type.length == 32
    ix = next(ix for ix in t.indexes if ix.name == "ix_image_batches_project_tier_run")
    assert [c.name for c in ix.columns] == ["project_id", "tier", "run_number"]
    assert ix.unique is not True


def test_brand_image_selection_metadata():
    t = BrandImageSelection.__table__
    assert t.name == "brand_image_selections"
    for name in ("project_id", "tier", "role", "version", "created_at", "updated_at"):
        assert t.c[name].nullable is False, name
    for name in ("batch_id", "candidate_id", "original_ref", "details", "applied_at"):
        assert t.c[name].nullable is True, name
    assert t.c.version.server_default.arg == "0"
    (fk,) = t.c.project_id.foreign_keys
    assert fk.target_fullname == "projects.id"
    (fk,) = t.c.batch_id.foreign_keys
    assert fk.target_fullname == "image_batches.id"
    (uq,) = [c for c in t.constraints if isinstance(c, sa.UniqueConstraint)]
    assert [c.name for c in uq.columns] == ["project_id", "tier", "role"]


def test_brand_image_selection_table_on_sqlite_enforces_unique():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine, tables=[User.__table__, ImageBatch.__table__, BrandImageSelection.__table__]
    )
    pid = uuid.uuid4()
    with Session(bind=engine) as db:
        row = BrandImageSelection(project_id=pid, tier="pro", role="logo", original_ref="logo.png")
        db.add(row)
        db.commit()
        db.refresh(row)
        assert row.version == 0
        assert row.candidate_id is None and row.batch_id is None  # Original
        db.add(BrandImageSelection(project_id=pid, tier="pro", role="hero"))
        db.add(BrandImageSelection(project_id=pid, tier="premium", role="logo"))
        db.commit()
        db.add(BrandImageSelection(project_id=pid, tier="pro", role="logo"))
        with pytest.raises(IntegrityError):
            db.commit()


def test_migration_revision_chain():
    module = _load_migration()
    assert module.revision == "f1eb28eeeedb"
    assert module.down_revision == "2851f1f6b786"


def test_migration_upgrade_then_downgrade_on_stub_schema():
    module = _load_migration()
    engine = create_engine("sqlite:///:memory:")
    stub = sa.MetaData()
    sa.Table("projects", stub, sa.Column("id", sa.String(32), primary_key=True))
    sa.Table(
        "image_batches",
        stub,
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=True),
        sa.Column("role", sa.String(16), nullable=False),
    )
    stub.create_all(engine)
    before = {c["name"] for c in inspect(engine).get_columns("image_batches")}

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns("image_batches")}
    assert cols == before | {"tier", "run_number", "quoted_credits"}
    assert "ix_image_batches_project_tier_run" in {
        ix["name"] for ix in insp.get_indexes("image_batches")
    }
    assert "brand_image_selections" in insp.get_table_names()
    uqs = insp.get_unique_constraints("brand_image_selections")
    assert any(u["column_names"] == ["project_id", "tier", "role"] for u in uqs)

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            module.downgrade()
    insp = inspect(engine)
    assert {c["name"] for c in insp.get_columns("image_batches")} == before
    assert "brand_image_selections" not in insp.get_table_names()
    assert "ix_image_batches_project_tier_run" not in {
        ix["name"] for ix in insp.get_indexes("image_batches")
    }
