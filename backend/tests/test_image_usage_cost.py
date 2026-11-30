"""Phase 2 T3.14: provider-reported cost in record_usage, and the
token_usage_logs.tier / run_number migration.

The image run end to end is in test_tasks_images.py, the admin per-run cost
in test_admin_project_images.py. The migration is run up and down against a
stub SQLite table, never against a real database.
"""

import importlib.util
import types
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.ai import image_agent
from app.db.base import Base
from app.models import TokenUsageLog, User
from app.services.token_usage_service import record_usage
from app.workers import tasks_images

_MIGRATION = (
    Path(__file__).resolve().parent.parent / "alembic" / "versions" / "ce82fdaaeb00_token_usage_image_run.py"
)


class _FakeScalars:
    def all(self):
        return []


class _FakeSession:
    """No admin model_pricing rows: the hardcoded seed dict is used."""

    def __init__(self):
        self.added = []
        self.pricing_lookups = 0

    def add(self, obj):
        self.added.append(obj)

    def scalars(self, _query):
        self.pricing_lookups += 1
        return _FakeScalars()


def _call(db, **extra):
    return record_usage(
        db, project_id=uuid.uuid4(), user_id=uuid.uuid4(), job_id=None, model_name="openai/gpt-4o-mini",
        purpose="image_generation", prompt_tokens=2_000_000, completion_tokens=1_000_000, **extra,
    )


# --- record_usage ---------------------------------------------------------------------


def test_existing_callers_get_identical_rows():
    """Pin: no new kwargs -> pricing-table estimate, no tier / run, one pricing lookup."""
    db = _FakeSession()
    job_id = uuid.uuid4()
    log = record_usage(
        db, project_id=uuid.uuid4(), user_id=uuid.uuid4(), job_id=job_id, model_name="openai/gpt-4o-mini",
        purpose="generation", prompt_tokens=2_000_000, completion_tokens=1_000_000,
    )
    assert db.added == [log] and db.pricing_lookups == 1
    assert log.cost_estimate_usd == 0.90 and log.job_id == job_id and log.purpose == "generation"
    assert log.tier is None and log.run_number is None


def test_reported_cost_is_stored_instead_of_the_estimate():
    db = _FakeSession()
    log = _call(db, cost_override_usd=0.12, tier="pro", run_number=2)
    assert log.cost_estimate_usd == 0.12
    assert (log.tier, log.run_number) == ("pro", 2)
    assert db.pricing_lookups == 0


def test_reported_zero_cost_is_kept():
    assert _call(_FakeSession(), cost_override_usd=0).cost_estimate_usd == 0.0


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), -0.01, True, "0.5", {}])
def test_unusable_reported_cost_falls_back_to_the_pricing_table(bad):
    log = _call(_FakeSession(), cost_override_usd=bad)
    assert log.cost_estimate_usd == 0.90


# --- batches where only some calls reported a cost (T9.3a) ----------------------------


def _aggregate(*usages):
    total = image_agent._empty_usage()
    for usage in usages:
        image_agent._add_usage(total, usage)
    return total


def test_all_reported_keeps_the_old_usage_shape():
    total = _aggregate({"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.04},
                       {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.04})
    assert total == {"prompt_tokens": 20, "completion_tokens": 10, "cost": pytest.approx(0.08)}


def test_unreported_calls_keep_their_tokens_apart():
    total = _aggregate({"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.04},
                       {"prompt_tokens": 1_000_000, "completion_tokens": 0})
    assert total["prompt_tokens"] == 1_000_010 and total["cost"] == pytest.approx(0.04)
    assert total["unreported_prompt_tokens"] == 1_000_000 and total["unreported_completion_tokens"] == 0


def _record(db, usage):
    project = types.SimpleNamespace(id=uuid.uuid4(), user_id=uuid.uuid4())
    tasks_images._record(db, project, "openai/gpt-4o-mini", "image_generation", usage, "pro", 1)
    [log] = db.added
    return log


def test_partial_reported_cost_adds_the_estimate_for_the_unreported_calls():
    usage = _aggregate({"prompt_tokens": 10, "completion_tokens": 0, "cost": 0.04},
                       {"prompt_tokens": 2_000_000, "completion_tokens": 1_000_000})
    log = _record(_FakeSession(), usage)
    # 0.04 reported + 0.90 estimated for the call without a cost.
    assert log.cost_estimate_usd == pytest.approx(0.94)
    assert log.prompt_tokens == 2_000_010 and (log.tier, log.run_number) == ("pro", 1)


def test_all_reported_cost_is_stored_as_is():
    db = _FakeSession()
    log = _record(db, _aggregate({"prompt_tokens": 2_000_000, "completion_tokens": 0, "cost": 0.04}))
    assert log.cost_estimate_usd == pytest.approx(0.04) and db.pricing_lookups == 0


def test_none_reported_falls_back_to_the_estimate_of_all_tokens():
    log = _record(_FakeSession(), _aggregate({"prompt_tokens": 2_000_000, "completion_tokens": 1_000_000}))
    assert log.cost_estimate_usd == pytest.approx(0.90)


# --- migration ------------------------------------------------------------------------


def _load_migration():
    spec = importlib.util.spec_from_file_location("token_usage_image_run_migration", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_model_columns_are_nullable():
    t = TokenUsageLog.__table__
    assert t.c.tier.nullable is True and t.c.tier.type.length == 32
    assert t.c.run_number.nullable is True


def test_migration_revision_chain():
    module = _load_migration()
    assert module.revision == "ce82fdaaeb00"
    assert module.down_revision == "f1eb28eeeedb"


def test_migration_upgrade_then_downgrade_on_stub_schema():
    module = _load_migration()
    engine = create_engine("sqlite:///:memory:")
    stub = sa.MetaData()
    sa.Table(
        "token_usage_logs",
        stub,
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("cost_estimate_usd", sa.Float, nullable=False),
    )
    stub.create_all(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO token_usage_logs VALUES ('a', 'generation', 1.5)"))
    before = {c["name"] for c in inspect(engine).get_columns("token_usage_logs")}

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
    cols = {c["name"]: c for c in inspect(engine).get_columns("token_usage_logs")}
    assert set(cols) == before | {"tier", "run_number"}
    assert cols["tier"]["nullable"] and cols["run_number"]["nullable"]
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT tier, run_number FROM token_usage_logs")).all() == [(None, None)]

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            module.downgrade()
    assert {c["name"] for c in inspect(engine).get_columns("token_usage_logs")} == before
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM token_usage_logs")).scalar() == 1


def test_sqlite_table_accepts_rows_without_the_new_columns():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[User.__table__, TokenUsageLog.__table__])
    with Session(bind=engine) as db:
        db.add(TokenUsageLog(project_id=uuid.uuid4(), user_id=uuid.uuid4(), job_id=None, model_name="m",
                             purpose="seo", prompt_tokens=1, completion_tokens=1, cost_estimate_usd=0.2))
        db.commit()
        row = db.query(TokenUsageLog).one()
        assert (row.tier, row.run_number) == (None, None)
