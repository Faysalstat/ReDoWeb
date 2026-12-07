"""image_credit_service for post-purchase image runs (T3.8, PRD R2 FR-P2-48 /
FR-P2-35).

`image_batches` is created for real (the conftest JSONB hook lets SQLite
build it). `projects` can't be (INET), so the project row lock is faked
with a stand-in that records the lock order. The FOR UPDATE locks are
Postgres-only; the concurrency tests run the two calls in the order the
lock would force.
"""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import CreditTransaction, ImageBatch, User
from app.services import cost_settings_service, image_credit_service as ics, wallet_service
from app.services.wallet_service import InsufficientCreditsError

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
TIER = "pro"


@pytest.fixture
def db(db_session):
    ImageBatch.__table__.create(db_session.get_bind())
    return db_session


@pytest.fixture
def locks(monkeypatch):
    """Fakes the project lock and records project/wallet lock order."""
    seen = []
    real_lock_wallet = ics._lock_wallet

    def lock_project(db, project_id):
        seen.append(("project", project_id))
        return SimpleNamespace(id=project_id)

    def lock_wallet(db, user_id):
        seen.append(("wallet", user_id))
        real_lock_wallet(db, user_id)

    monkeypatch.setattr(ics, "_lock_project", lock_project)
    monkeypatch.setattr(ics, "_lock_wallet", lock_wallet)
    return seen


def _user(db, balance):
    user = User(email=f"img-{uuid.uuid4().hex[:8]}@example.com", is_email_verified=True)
    db.add(user)
    db.commit()
    wallet_service.get_or_create_wallet(db, user.id).balance = balance
    db.commit()
    return user


def _project(db, user, *, purchased=True, tier=TIER):
    project = SimpleNamespace(id=uuid.uuid4(), user_id=user.id)
    if purchased:
        wallet = wallet_service.get_or_create_wallet(db, user.id)
        wallet.balance += 50
        wallet_service.spend(
            db, user.id, 50, "download_spend", idempotency_key=wallet_service.download_spend_key(project.id, tier)
        )
        db.commit()
    return project


def _regen_txns(db):
    return db.query(CreditTransaction).filter(CreditTransaction.reason == "image_regen").all()


def _rows(db, project, run_number):
    return db.query(ImageBatch).filter(ImageBatch.project_id == project.id, ImageBatch.run_number == run_number).all()


def _finish(db, project, run_number, status):
    for row in _rows(db, project, run_number):
        row.status = status
    db.commit()


def _balance(db, user):
    return wallet_service.get_or_create_wallet(db, user.id).balance


# --- pure decision + key ---


@pytest.mark.parametrize(
    "before, price, expected",
    [
        (0, 2, ics.RunCharge(included=True, credits=0)),
        (1, 2, ics.RunCharge(included=False, credits=2)),
        (4, 5, ics.RunCharge(included=False, credits=5)),
        (1, 0, ics.RunCharge(included=False, credits=0)),  # costless, not the included run
        (0, 0, ics.RunCharge(included=True, credits=0)),
    ],
)
def test_decide_run_charge(before, price, expected):
    assert ics.decide_run_charge(before, price) == expected


def test_image_regen_key_format():
    pid = uuid.UUID("11111111-2222-3333-4444-555555555555")
    assert ics.image_regen_key(pid, "pro", 3) == "image_regen:11111111-2222-3333-4444-555555555555:pro:3"


# --- quote / start ---


def test_quote_refuses_unpurchased_tier(db):
    user = _user(db, 10)
    project = _project(db, user, purchased=False)
    with pytest.raises(ics.TierNotPurchasedError):
        ics.quote_run(db, project, TIER)
    # Another tier's purchase doesn't count.
    other = _project(db, user, tier="premium")
    with pytest.raises(ics.TierNotPurchasedError):
        ics.quote_run(db, other, TIER)


def test_start_refuses_unpurchased_tier_and_writes_nothing(db, locks):
    user = _user(db, 10)
    project = _project(db, user, purchased=False)
    with pytest.raises(ics.TierNotPurchasedError):
        ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    assert db.query(ImageBatch).count() == 0


def test_run_1_included_no_ledger(db, locks):
    user = _user(db, 0)
    project = _project(db, user)
    assert ics.quote_run(db, project, TIER) == ics.RunQuote(run_number=1, included=True, credits=0)

    quote = ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    db.commit()
    assert quote == ics.RunQuote(run_number=1, included=True, credits=0)
    rows = _rows(db, project, 1)
    assert sorted(r.role for r in rows) == ["logo", "section"]
    assert {(r.status, r.tier, r.quoted_credits, r.user_id) for r in rows} == {("queued", TIER, 0, user.id)}

    _finish(db, project, 1, "succeeded")
    res = ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=4, now=NOW)
    db.commit()
    assert res == ics.SettleResult(charged=False, included=True, credits=0, run_number=1)
    assert all(r.is_free and r.charged_credits == 0 and r.finished_at is not None for r in _rows(db, project, 1))
    assert _regen_txns(db) == []
    assert locks == [("project", project.id), ("project", project.id), ("wallet", user.id)]


def test_run_2_charged_with_key_n2(db, locks):
    user = _user(db, 5)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    _finish(db, project, 1, "succeeded")
    ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=2, now=NOW)
    db.commit()

    assert ics.quote_run(db, project, TIER) == ics.RunQuote(run_number=2, included=False, credits=2)
    quote = ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    db.commit()
    assert quote == ics.RunQuote(run_number=2, included=False, credits=2)
    assert {r.quoted_credits for r in _rows(db, project, 2)} == {2}

    _finish(db, project, 2, "succeeded")
    res = ics.settle_run(db, project_id=project.id, tier=TIER, run_number=2, passed_count=1, now=NOW)
    db.commit()
    assert res == ics.SettleResult(charged=True, included=False, credits=2, run_number=2)
    (txn,) = _regen_txns(db)
    assert txn.amount == -2 and txn.idempotency_key == f"image_regen:{project.id}:{TIER}:2"
    assert txn.related_project_id == project.id
    assert _balance(db, user) == 3
    rows = _rows(db, project, 2)
    assert sum(r.charged_credits for r in rows) == 2
    assert {r.role: r.charged_credits for r in rows} == {"logo": 2, "section": 0}
    assert not any(r.is_free for r in rows)

    # A repeat settle is a no-op on the ledger.
    ics.settle_run(db, project_id=project.id, tier=TIER, run_number=2, passed_count=1, now=NOW)
    db.commit()
    assert len(_regen_txns(db)) == 1 and _balance(db, user) == 3
    assert sum(r.charged_credits for r in _rows(db, project, 2)) == 2


@pytest.mark.parametrize("status", ["refused", "failed"])
def test_refused_or_empty_run_is_free_and_keeps_the_included_run(db, locks, status):
    user = _user(db, 5)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    _finish(db, project, 1, status)
    assert ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=0, now=NOW) is None
    db.commit()
    assert all(not r.is_free and r.charged_credits == 0 and r.finished_at is None for r in _rows(db, project, 1))
    assert _regen_txns(db) == []

    # The next run is still the included one.
    assert ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"]) == ics.RunQuote(
        run_number=2, included=True, credits=0
    )
    _finish(db, project, 2, "succeeded")
    res = ics.settle_run(db, project_id=project.id, tier=TIER, run_number=2, passed_count=1, now=NOW)
    assert res.included and not res.charged
    assert _regen_txns(db) == [] and _balance(db, user) == 5


def test_runs_are_per_tier(db, locks):
    user = _user(db, 5)
    project = _project(db, user)
    wallet_service.get_or_create_wallet(db, user.id).balance += 50
    wallet_service.spend(
        db, user.id, 50, "download_spend", idempotency_key=wallet_service.download_spend_key(project.id, "premium")
    )
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
    _finish(db, project, 1, "succeeded")
    assert ics.quote_run(db, project, TIER).run_number == 2
    # premium has its own run numbering and its own included run.
    assert ics.quote_run(db, project, "premium") == ics.RunQuote(run_number=1, included=True, credits=0)


def test_quote_honoured_when_price_rises(db, locks, monkeypatch):
    user = _user(db, 20)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
    _finish(db, project, 1, "succeeded")
    ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=1, now=NOW)
    quote = ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
    db.commit()
    assert quote.credits == 2

    monkeypatch.setattr(cost_settings_service, "get_image_regen_credits", lambda db=None: 7)
    _finish(db, project, 2, "succeeded")
    res = ics.settle_run(db, project_id=project.id, tier=TIER, run_number=2, passed_count=1, now=NOW)
    db.commit()
    assert res.credits == 2
    (txn,) = _regen_txns(db)
    assert txn.amount == -2 and _balance(db, user) == 18


def test_quote_of_zero_is_never_charged(db, locks, monkeypatch):
    """An included quote stays free even if the settle would decide paid."""
    user = _user(db, 20)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
    db.commit()
    # Simulate an earlier succeeded run appearing (decide would say paid).
    db.add(ImageBatch(user_id=user.id, project_id=project.id, tier=TIER, run_number=0, role="logo", status="succeeded"))
    _finish(db, project, 1, "succeeded")
    res = ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=1, now=NOW)
    assert res.credits == 0 and not res.charged
    assert _regen_txns(db) == []


def test_insufficient_balance_at_settle_raises_and_writes_nothing(db, locks):
    user = _user(db, 2)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
    _finish(db, project, 1, "succeeded")
    ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=1, now=NOW)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    _finish(db, project, 2, "succeeded")
    db.commit()
    wallet_service.get_or_create_wallet(db, user.id).balance = 1  # spent elsewhere meanwhile
    db.commit()

    with pytest.raises(InsufficientCreditsError):
        ics.settle_run(db, project_id=project.id, tier=TIER, run_number=2, passed_count=1, now=NOW)
    assert _regen_txns(db) == []
    assert all(r.charged_credits == 0 and not r.is_free and r.finished_at is None for r in _rows(db, project, 2))
    assert _balance(db, user) == 1


def test_start_402_when_paid_quote_above_balance(db, locks):
    user = _user(db, 1)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
    _finish(db, project, 1, "succeeded")
    ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=1, now=NOW)
    db.commit()
    with pytest.raises(InsufficientCreditsError):
        ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    assert _rows(db, project, 2) == []


def test_included_run_needs_no_balance(db, locks):
    user = _user(db, 0)
    project = _project(db, user)
    quote = ics.quote_run(db, project, TIER)
    ics.check_can_start(db, user.id, project.id, TIER, quote)  # no raise


def test_start_409_while_a_run_is_active(db, locks):
    user = _user(db, 10)
    project = _project(db, user)
    first = ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    db.commit()
    with pytest.raises(ics.ImageRunActiveError):
        ics.check_can_start(db, user.id, project.id, TIER, first)
    # Two concurrent starts serialize on the project lock: the second sees the first's rows.
    with pytest.raises(ics.ImageRunActiveError):
        ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    assert len(_rows(db, project, 1)) == 2 and _rows(db, project, 2) == []

    for row in _rows(db, project, 1):
        row.status = "running"
    db.commit()
    with pytest.raises(ics.ImageRunActiveError):
        ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])


def test_run_number_is_max_plus_one_under_the_project_lock(db, locks):
    user = _user(db, 10)
    project = _project(db, user)
    for n in (1, 2, 3):
        quote = ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
        assert quote.run_number == n
        _finish(db, project, n, "failed")
    assert all(kind == "project" for kind, _ in locks)
    assert len(locks) == 3


def test_start_requires_a_role(db, locks):
    user = _user(db, 10)
    project = _project(db, user)
    with pytest.raises(ValueError):
        ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=[])


def test_settle_unknown_run_raises(db, locks):
    user = _user(db, 10)
    project = _project(db, user)
    with pytest.raises(ValueError):
        ics.settle_run(db, project_id=project.id, tier=TIER, run_number=9, passed_count=1, now=NOW)


def test_price_getter_receives_the_session(db, locks, monkeypatch):
    seen = []

    def price(db=None):
        seen.append(db)
        return 2

    monkeypatch.setattr(cost_settings_service, "get_image_regen_credits", price)
    user = _user(db, 10)
    project = _project(db, user)
    ics.quote_run(db, project, TIER)
    assert seen == [db]


# --- T3.12: repeat settle is a true no-op; stale runs ---


def test_repeat_settle_never_restamps_a_charged_run_after_a_price_change(db, locks, monkeypatch):
    user = _user(db, 10)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"])
    _finish(db, project, 1, "succeeded")
    ics.settle_run(db, project_id=project.id, tier=TIER, run_number=1, passed_count=1, now=NOW)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    _finish(db, project, 2, "succeeded")
    ics.settle_run(db, project_id=project.id, tier=TIER, run_number=2, passed_count=1, now=NOW)
    db.commit()

    monkeypatch.setattr(cost_settings_service, "get_image_regen_credits", lambda db=None: 0)
    res = ics.settle_run(db, project_id=project.id, tier=TIER, run_number=2, passed_count=1, now=NOW)
    db.commit()

    assert res == ics.SettleResult(charged=True, included=False, credits=2, run_number=2)
    assert {r.role: r.charged_credits for r in _rows(db, project, 2)} == {"logo": 2, "section": 0}
    assert len(_regen_txns(db)) == 1 and _balance(db, user) == 8


def _age(db, project, run_number, minutes):
    for row in _rows(db, project, run_number):
        row.created_at = NOW - timedelta(minutes=minutes)
    db.commit()


@pytest.mark.parametrize("status", ["queued", "running"])
def test_stale_run_is_failed_uncharged_before_the_active_check(db, locks, status):
    user = _user(db, 10)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"], now=NOW)
    _finish(db, project, 1, status)
    _age(db, project, 1, 31)

    quote = ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"], now=NOW)
    db.commit()

    # The dead run never succeeded, so the new one is still the included run.
    assert quote == ics.RunQuote(run_number=2, included=True, credits=0)
    old = _rows(db, project, 1)
    assert {r.status for r in old} == {"failed"}
    assert all(r.error == ics.STALE_RUN_ERROR and r.charged_credits == 0 and not r.is_free for r in old)
    assert _regen_txns(db) == []


def test_recent_active_run_still_409s(db, locks):
    user = _user(db, 10)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"], now=NOW)
    _finish(db, project, 1, "running")
    _age(db, project, 1, 29)
    with pytest.raises(ics.ImageRunActiveError):
        ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"], now=NOW)
    assert ics.expire_stale_runs(db, project.id, TIER, NOW) == []
    assert {r.status for r in _rows(db, project, 1)} == {"running"}


def test_expire_stale_runs_leaves_finished_runs_and_other_tiers(db, locks):
    user = _user(db, 10)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo"], now=NOW)
    _finish(db, project, 1, "succeeded")
    _age(db, project, 1, 120)
    db.add(ImageBatch(user_id=user.id, project_id=project.id, tier="premium", run_number=1, role="logo",
                      status="running", created_at=NOW - timedelta(minutes=120)))
    db.commit()

    assert ics.expire_stale_runs(db, project.id, TIER, NOW) == []
    assert {r.status for r in _rows(db, project, 1) if r.tier == TIER} == {"succeeded"}
    assert {r.status for r in _rows(db, project, 1) if r.tier == "premium"} == {"running"}


def test_section_only_succeeded_run_does_not_use_up_the_included_run(db, locks):
    user = _user(db, 10)
    project = _project(db, user)
    ics.start_run(db, project=project, tier=TIER, user_id=user.id, roles=["logo", "section"])
    for row in _rows(db, project, 1):
        row.status = "succeeded" if row.role == "section" else "failed"
    db.commit()
    assert ics.count_succeeded_runs_before(db, project.id, TIER, 2) == 0
    assert ics.quote_run(db, project, TIER) == ics.RunQuote(run_number=2, included=True, credits=0)

    for row in _rows(db, project, 1):
        if row.role == "logo":
            row.status = "succeeded"
    db.commit()
    assert ics.count_succeeded_runs_before(db, project.id, TIER, 2) == 1


def test_a_legacy_hero_row_never_counts_as_a_succeeded_run(db, locks):
    """T11.1: only the logo is chargeable; a legacy hero row (from before AI
    hero generation was removed) that succeeded doesn't use up the included
    run, and sorts after the logo so the charge stays on the logo row."""
    assert ics.CHARGEABLE_ROLES == ("logo",)
    user = _user(db, 10)
    project = _project(db, user)
    db.add(ImageBatch(user_id=user.id, project_id=project.id, tier=TIER, run_number=1, role="hero",
                      status="succeeded"))
    db.add(ImageBatch(user_id=user.id, project_id=project.id, tier=TIER, run_number=1, role="logo",
                      status="failed"))
    db.commit()
    assert ics.count_succeeded_runs_before(db, project.id, TIER, 2) == 0
    assert ics.quote_run(db, project, TIER) == ics.RunQuote(run_number=2, included=True, credits=0)
    assert [r.role for r in ics._run_rows(db, project.id, TIER, 1)] == ["logo", "hero"]


def test_stale_predicates_are_read_only():
    fresh = SimpleNamespace(status="running", created_at=NOW - timedelta(minutes=5))
    old = SimpleNamespace(status="queued", created_at=(NOW - timedelta(minutes=31)).replace(tzinfo=None))
    done = SimpleNamespace(status="succeeded", created_at=NOW - timedelta(days=3))
    assert [ics.is_stale(r, NOW) for r in (fresh, old, done)] == [False, True, False]
    assert [ics.display_status(r, NOW) for r in (fresh, old, done)] == ["running", "failed", "succeeded"]
    assert [ics.is_active(r, NOW) for r in (fresh, old, done)] == [True, False, False]
    assert old.status == "queued"  # nothing written
