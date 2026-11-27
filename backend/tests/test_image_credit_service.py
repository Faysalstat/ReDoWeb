"""image_credit_service (T3.1, PRD FR-P2-39 / FR-P2-35).

image_batches / project_drafts use JSONB, so they can't be created in the
SQLite test DB. The decision is pure, the charge only touches the wallet
tables (which SQLite has), the query builders are checked by compiling them
with the postgresql dialect, and settle_batch runs against an in-memory fake
of the batch rows. The FOR UPDATE row locks are Postgres-only; the
concurrency tests run the two settles in the order the lock would force.
"""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.models import CreditTransaction, User
from app.services import cost_settings_service, image_credit_service as ics, wallet_service
from app.services.wallet_service import InsufficientCreditsError

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _user(db, balance):
    user = User(email=f"img-{uuid.uuid4().hex[:8]}@example.com", is_email_verified=True)
    db.add(user)
    db.commit()
    wallet = wallet_service.get_or_create_wallet(db, user.id)
    wallet.balance = balance
    db.commit()
    return user


def _txns(db):
    return db.query(CreditTransaction).all()


# --- decide_batch_charge truth table ---


@pytest.mark.parametrize(
    "first, used, cap, price, expected",
    [
        (True, 0, 3, 2, ics.BatchCharge(is_free=True, credits=0)),  # first batch free
        (True, 2, 3, 2, ics.BatchCharge(is_free=True, credits=0)),  # last free one today
        (True, 3, 3, 2, ics.BatchCharge(is_free=False, credits=2)),  # cap reached -> paid
        (True, 0, 0, 2, ics.BatchCharge(is_free=False, credits=2)),  # cap 0 -> always paid
        (False, 0, 3, 2, ics.BatchCharge(is_free=False, credits=2)),  # not first -> paid
        (False, 0, 3, 5, ics.BatchCharge(is_free=False, credits=5)),  # admin price
        (False, 0, 3, 0, ics.BatchCharge(is_free=False, credits=0)),  # price 0: costless, not "free"
        (True, 0, 3, 0, ics.BatchCharge(is_free=True, credits=0)),
    ],
)
def test_decide_batch_charge(first, used, cap, price, expected):
    assert (
        ics.decide_batch_charge(
            is_first_for_role_in_draft=first, free_used_today=used, daily_cap=cap, regen_price=price
        )
        == expected
    )


def test_image_regen_key_format():
    draft_id = uuid.UUID("11111111-2222-3333-4444-555555555555")
    assert ics.image_regen_key(draft_id, "logo", 3) == "image_regen:11111111-2222-3333-4444-555555555555:logo:3"


# --- charge_batch ---


def test_charge_batch_zero_passed_no_spend(db_session):
    user = _user(db_session, 10)
    did = uuid.uuid4()
    assert not ics.charge_batch(
        db_session, user_id=user.id, draft_id=did, role="logo", batch_number=2, credits=2, passed_count=0
    )
    assert _txns(db_session) == []
    assert wallet_service.get_or_create_wallet(db_session, user.id).balance == 10


def test_charge_batch_free_no_spend(db_session):
    user = _user(db_session, 10)
    assert not ics.charge_batch(
        db_session, user_id=user.id, draft_id=uuid.uuid4(), role="logo", batch_number=1, credits=0, passed_count=3
    )
    assert _txns(db_session) == []


def test_charge_batch_success_spends_once_with_exact_key(db_session):
    user = _user(db_session, 10)
    did = uuid.uuid4()
    assert ics.charge_batch(
        db_session, user_id=user.id, draft_id=did, role="hero", batch_number=2, credits=2, passed_count=1
    )
    db_session.commit()
    (txn,) = _txns(db_session)
    assert txn.amount == -2
    assert txn.reason == "image_regen"
    assert txn.idempotency_key == f"image_regen:{did}:hero:2"
    assert wallet_service.get_or_create_wallet(db_session, user.id).balance == 8


def test_charge_batch_same_key_twice_charges_once(db_session):
    user = _user(db_session, 10)
    did = uuid.uuid4()
    for _ in range(2):
        ics.charge_batch(
            db_session, user_id=user.id, draft_id=did, role="logo", batch_number=2, credits=2, passed_count=2
        )
        db_session.commit()
    assert len(_txns(db_session)) == 1
    assert wallet_service.get_or_create_wallet(db_session, user.id).balance == 8


def test_charge_batch_insufficient_writes_nothing(db_session):
    user = _user(db_session, 1)
    with pytest.raises(InsufficientCreditsError):
        ics.charge_batch(
            db_session, user_id=user.id, draft_id=uuid.uuid4(), role="logo", batch_number=2, credits=2, passed_count=1
        )
    assert _txns(db_session) == []


# --- request-time fast-fail ---


@pytest.mark.parametrize(
    "balance, quote, ok",
    [
        (0, ics.BatchCharge(True, 0), False),
        (1, ics.BatchCharge(True, 0), True),
        (1, ics.BatchCharge(False, 2), False),
        (2, ics.BatchCharge(False, 2), True),
        (1, ics.BatchCharge(False, 0), True),
    ],
)
def test_check_can_request(db_session, balance, quote, ok):
    user = _user(db_session, balance)
    if ok:
        ics.check_can_request(db_session, user.id, quote)
    else:
        with pytest.raises(InsufficientCreditsError):
            ics.check_can_request(db_session, user.id, quote)


# --- query builders (Postgres-only tables, compiled not executed) ---


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_free_batches_query_counts_succeeded_free_in_window_for_user():
    uid = uuid.uuid4()
    sql = _sql(ics._free_batches_since_stmt(uid, NOW - ics.FREE_WINDOW))
    assert "count(image_batches.id)" in sql
    assert f"image_batches.user_id = '{uid}'" in sql
    assert "image_batches.is_free IS true" in sql
    assert "image_batches.status = 'succeeded'" in sql
    assert "image_batches.created_at >= '2026-11-26 12:00:00+00:00'" in sql
    assert "draft_id" not in sql  # across all of the user's drafts


def test_succeeded_for_role_query_is_draft_and_role_scoped():
    did, bid = uuid.uuid4(), uuid.uuid4()
    sql = _sql(ics._succeeded_for_role_stmt(did, "logo", bid))
    assert f"image_batches.draft_id = '{did}'" in sql
    assert "image_batches.role = 'logo'" in sql
    assert "image_batches.status = 'succeeded'" in sql
    assert f"image_batches.id != '{bid}'" in sql


# --- settle_batch against a fake batch store ---


class FakeStore:
    """Stands in for image_batches/project_drafts rows. The real locks
    serialize settles, so calling settle_batch one after the other is the
    order Postgres would force on two concurrent tasks."""

    def __init__(self, monkeypatch):
        self.batches = {}
        self.drafts = {}
        self.locked = []
        monkeypatch.setattr(ics, "_reload_batch", lambda db, bid: self.batches[bid])
        monkeypatch.setattr(ics, "_lock_draft", self._lock_draft)
        monkeypatch.setattr(ics, "_lock_wallet", lambda db, uid: self.locked.append(("wallet", uid)))
        monkeypatch.setattr(ics, "count_succeeded_batches_for_role", self._count_role)
        monkeypatch.setattr(ics, "count_free_batches_today", self._count_free)

    def _lock_draft(self, db, did):
        self.locked.append(("draft", did))
        return self.drafts[did]

    def _count_role(self, db, did, role, *, exclude_batch_id=None):
        return sum(
            1 for b in self.batches.values()
            if b.draft_id == did and b.role == role and b.status == "succeeded" and b.id != exclude_batch_id
        )

    def _count_free(self, db, uid, now, *, exclude_batch_id=None):
        return sum(
            1 for b in self.batches.values()
            if b.user_id == uid and b.is_free and b.status == "succeeded"
            and b.created_at >= now - ics.FREE_WINDOW and b.id != exclude_batch_id
        )

    def draft(self, user_id):
        d = SimpleNamespace(id=uuid.uuid4(), user_id=user_id, free_batches_used=0, paid_batches_used=0)
        self.drafts[d.id] = d
        return d

    def batch(self, draft, role="logo", status="running", is_free=False, created_at=NOW):
        b = SimpleNamespace(
            id=uuid.uuid4(), user_id=draft.user_id, draft_id=draft.id, role=role, status=status,
            is_free=is_free, charged_credits=0, created_at=created_at, finished_at=None,
        )
        self.batches[b.id] = b
        return b


def test_settle_first_batch_is_free_and_locks_draft_then_wallet(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    b = store.batch(d)

    res = ics.settle_batch(db_session, batch_id=b.id, passed_count=2, now=NOW)

    assert res == ics.SettleResult(charged=False, is_free=True, credits=0, batch_number=1)
    assert (b.status, b.is_free, b.charged_credits, b.finished_at) == ("succeeded", True, 0, NOW)
    assert d.free_batches_used == 1 and d.paid_batches_used == 0
    assert store.locked == [("draft", d.id), ("wallet", user.id)]
    assert _txns(db_session) == []


def test_settle_zero_passed_no_charge_and_free_counter_unchanged(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    b = store.batch(d)

    assert ics.settle_batch(db_session, batch_id=b.id, passed_count=0, now=NOW) is None
    assert b.status == "running" and not b.is_free
    assert d.free_batches_used == 0
    assert _txns(db_session) == []


def test_refused_and_failed_batches_dont_use_the_free_batch(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    store.batch(d, status="refused")
    store.batch(d, status="failed")
    b = store.batch(d)

    res = ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)
    assert res.is_free and not res.charged
    assert _txns(db_session) == []


def test_settle_second_batch_paid_with_key_n2(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    store.batch(d, status="succeeded", is_free=True)
    b = store.batch(d)

    res = ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)
    db_session.commit()

    assert res == ics.SettleResult(charged=True, is_free=False, credits=2, batch_number=2)
    assert b.charged_credits == 2 and d.paid_batches_used == 1
    (txn,) = _txns(db_session)
    assert txn.idempotency_key == f"image_regen:{d.id}:logo:2" and txn.amount == -2


def test_settle_twice_charges_once(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    store.batch(d, status="succeeded", is_free=True)
    b = store.batch(d)

    ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)
    again = ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)
    db_session.commit()

    assert again.already_settled and again.credits == 2 and again.batch_number == 2
    assert len(_txns(db_session)) == 1
    assert d.paid_batches_used == 1
    assert wallet_service.get_or_create_wallet(db_session, user.id).balance == 3


def test_two_concurrent_requests_dont_both_get_the_free_batch(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    a, b = store.batch(d), store.batch(d)

    # At request time neither has succeeded, so both quotes say "free".
    assert ics.quote_batch(db_session, user.id, d.id, "logo", NOW).is_free

    # The draft lock makes the tasks settle one after the other.
    first = ics.settle_batch(db_session, batch_id=a.id, passed_count=1, now=NOW)
    second = ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)
    db_session.commit()

    assert first.is_free and not first.charged
    assert not second.is_free and second.charged and second.credits == 2
    assert d.free_batches_used == 1 and d.paid_batches_used == 1
    (txn,) = _txns(db_session)
    assert txn.idempotency_key == f"image_regen:{d.id}:logo:2"


def test_daily_cap_holds_across_two_drafts(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    monkeypatch.setattr(cost_settings_service, "get_image_free_batches_per_day", lambda db=None: 1)
    user = _user(db_session, 5)
    d1, d2 = store.draft(user.id), store.draft(user.id)
    a, b = store.batch(d1), store.batch(d2)

    first = ics.settle_batch(db_session, batch_id=a.id, passed_count=1, now=NOW)
    second = ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)

    assert first.is_free
    assert not second.is_free and second.credits == 2


def test_daily_cap_window_is_24h(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    monkeypatch.setattr(cost_settings_service, "get_image_free_batches_per_day", lambda db=None: 1)
    user = _user(db_session, 5)
    old = store.draft(user.id)
    store.batch(old, status="succeeded", is_free=True, created_at=NOW - timedelta(hours=25))
    d = store.draft(user.id)
    b = store.batch(d)

    assert ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW).is_free


def test_settle_insufficient_balance_writes_nothing(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 1)
    d = store.draft(user.id)
    store.batch(d, status="succeeded", is_free=True)
    b = store.batch(d)

    with pytest.raises(InsufficientCreditsError):
        ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)
    assert b.status == "running" and b.charged_credits == 0
    assert d.paid_batches_used == 0
    assert _txns(db_session) == []


def test_settings_getters_receive_the_session(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    seen = []

    def cap(db=None):
        seen.append(("cap", db))
        return 3

    def price(db=None):
        seen.append(("price", db))
        return 2

    monkeypatch.setattr(cost_settings_service, "get_image_free_batches_per_day", cap)
    monkeypatch.setattr(cost_settings_service, "get_image_regen_credits", price)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    ics.quote_batch(db_session, user.id, d.id, "hero", NOW)
    assert seen == [("cap", db_session), ("price", db_session)]


def test_settle_rejects_batch_without_draft(db_session, monkeypatch):
    store = FakeStore(monkeypatch)
    user = _user(db_session, 5)
    d = store.draft(user.id)
    b = store.batch(d)
    b.draft_id = None
    with pytest.raises(ValueError):
        ics.settle_batch(db_session, batch_id=b.id, passed_count=1, now=NOW)
