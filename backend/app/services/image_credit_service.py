"""Credits for Phase 2 post-purchase image runs (PRD R2 FR-P2-48, FR-P2-35).

A **run** is the set of `image_batches` rows (logo, hero, + section for new
sites) sharing `project_id`, `tier` and `run_number`. A run **succeeded**
when at least one of its rows has `status == "succeeded"` (the run task sets
a row to succeeded when at least one of its candidates passed QC). That is
the single source of truth for "the included run is used up"; there is no
counter column.

Rules:
- the first succeeded run per purchased (project, tier) is included in the
  purchase: nothing charged, the ledger is not touched;
- every later run costs `image_regen_credits` (admin setting, may be 0);
- the price is quoted when the run starts (`quoted_credits` on its rows) and
  settlement never charges more than the quote;
- a run is charged only when at least one candidate passed. A refused,
  failed or empty run is free and doesn't use up the included run;
- ledger key `image_regen:{project}:{tier}:{run_number}`, reason
  `image_regen`.

Call order for T3.11 / T3.12:

1. GET route (display): `quote_run(db, project, tier)` -> `RunQuote` for
   `next_run_credits`. Read-only, no lock.
2. POST start route: `start_run(db, project=..., tier=..., user_id=...,
   roles=[...])`, then commit and enqueue the task. Under a FOR UPDATE lock
   on the project row it checks the tier is purchased (`TierNotPurchasedError`
   -> 403/404 at the route's choice), that no run for (project, tier) is
   queued/running (`ImageRunActiveError` -> 409), quotes, checks the balance
   covers a paid quote (`InsufficientCreditsError` -> 402, nothing written),
   assigns `run_number = max + 1` and **inserts one queued row per role**
   with `tier`, `run_number` and `quoted_credits`. Two concurrent starts
   serialize on the project lock, so they can't share a run number or both
   start. `check_can_start` is the same check without the lock or insert.
3. Run task, after the candidates are on disk and each row's status is set:
   `settle_run(db, project_id=..., tier=..., run_number=..., passed_count=...,
   now=...)`, then commit. It locks the project row, then the wallet row,
   re-decides from committed rows (succeeded runs with a lower number),
   charges `min(decided, quoted_credits)` and stamps `is_free` /
   `charged_credits` on the run's rows in the same transaction. The whole
   charge is stored on the run's first row (by role order, then id); the
   others get 0, so `sum(charged_credits)` over a run is its charge.
   `passed_count == 0` changes nothing. A repeat settle is a no-op on the
   ledger (same key). `InsufficientCreditsError` propagates with nothing
   written; the task marks the run failed, uncharged. Charged rows are
   never deleted.

The row locks are Postgres-only in effect (SQLite ignores FOR UPDATE), and
`projects` can't be created in the SQLite test DB (INET), so the tests fake
the project lock and use a real `image_batches` table.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import CreditWallet, ImageBatch, Project
from . import cost_settings_service, tier_actions_service, wallet_service
from .wallet_service import InsufficientCreditsError

logger = logging.getLogger(__name__)

IMAGE_REGEN_REASON = "image_regen"
_IMAGE_REGEN_KEY_PREFIX = "image_regen:"
ACTIVE_STATUSES = ("queued", "running")
_ROLE_ORDER = {"logo": 0, "hero": 1, "section": 2}

__all__ = [
    "ImageRunActiveError",
    "InsufficientCreditsError",
    "RunCharge",
    "RunQuote",
    "SettleResult",
    "TierNotPurchasedError",
    "check_can_start",
    "decide_run_charge",
    "image_regen_key",
    "quote_run",
    "settle_run",
    "start_run",
]


class TierNotPurchasedError(Exception):
    """Image runs are a post-purchase action for this tier."""


class ImageRunActiveError(Exception):
    """A run for this (project, tier) is still queued or running (409)."""


@dataclass(frozen=True)
class RunCharge:
    included: bool
    credits: int


@dataclass(frozen=True)
class RunQuote:
    run_number: int
    included: bool
    credits: int


@dataclass(frozen=True)
class SettleResult:
    charged: bool
    included: bool
    credits: int
    run_number: int


def decide_run_charge(succeeded_runs_before: int, regen_price: int) -> RunCharge:
    """Included when no earlier run for this (project, tier) succeeded;
    otherwise `regen_price`. With `regen_price == 0` a later run comes out
    as `included=False, credits=0`: costless, but not the included run."""
    if succeeded_runs_before <= 0:
        return RunCharge(included=True, credits=0)
    return RunCharge(included=False, credits=max(0, int(regen_price)))


def image_regen_key(project_id: uuid.UUID, tier: str, run_number: int) -> str:
    """The one place the image-run ledger key is built."""
    return f"{_IMAGE_REGEN_KEY_PREFIX}{project_id}:{tier}:{run_number}"


# --- thin queries ---


def _run_filter(stmt, project_id: uuid.UUID, tier: str):
    return stmt.where(ImageBatch.project_id == project_id, ImageBatch.tier == tier)


def count_succeeded_runs_before(db: Session, project_id: uuid.UUID, tier: str, run_number: int) -> int:
    """Distinct runs numbered below `run_number` with a succeeded row."""
    stmt = _run_filter(select(func.count(func.distinct(ImageBatch.run_number))), project_id, tier).where(
        ImageBatch.status == "succeeded", ImageBatch.run_number < run_number
    )
    return int(db.execute(stmt).scalar_one())


def max_run_number(db: Session, project_id: uuid.UUID, tier: str) -> int:
    stmt = _run_filter(select(func.max(ImageBatch.run_number)), project_id, tier)
    return int(db.execute(stmt).scalar_one() or 0)


def has_active_run(db: Session, project_id: uuid.UUID, tier: str) -> bool:
    stmt = _run_filter(select(ImageBatch.id), project_id, tier).where(ImageBatch.status.in_(ACTIVE_STATUSES))
    return db.execute(stmt.limit(1)).first() is not None


def _run_rows(db: Session, project_id: uuid.UUID, tier: str, run_number: int) -> list[ImageBatch]:
    rows = (
        db.query(ImageBatch)
        .filter(ImageBatch.project_id == project_id, ImageBatch.tier == tier, ImageBatch.run_number == run_number)
        .populate_existing()
        .all()
    )
    return sorted(rows, key=lambda r: (_ROLE_ORDER.get(r.role, 99), str(r.id)))


def _quote(db: Session, project_id: uuid.UUID, tier: str) -> RunQuote:
    run_number = max_run_number(db, project_id, tier) + 1
    charge = decide_run_charge(
        count_succeeded_runs_before(db, project_id, tier, run_number),
        cost_settings_service.get_image_regen_credits(db=db),
    )
    return RunQuote(run_number=run_number, included=charge.included, credits=charge.credits)


def _require_purchased(db: Session, project: Project, tier: str) -> None:
    if not tier_actions_service.is_purchased(db, project, tier):
        raise TierNotPurchasedError(f"Tier {tier!r} of project {project.id} isn't purchased")


def quote_run(db: Session, project: Project, tier: str) -> RunQuote:
    """What the next run would cost (GET route's `next_run_credits`).
    Read-only and not binding: `start_run` re-quotes under the lock.
    `run_number` is a hint; `start_run` assigns the real one."""
    _require_purchased(db, project, tier)
    return _quote(db, project.id, tier)


def check_can_start(db: Session, user_id: uuid.UUID, project_id: uuid.UUID, tier: str, quote: RunQuote) -> None:
    """Fast-fail: 409-style `ImageRunActiveError` when a run is queued or
    running, 402-style `InsufficientCreditsError` when a paid quote is above
    the balance. An included run needs no balance."""
    if has_active_run(db, project_id, tier):
        raise ImageRunActiveError(f"An image run for tier {tier!r} is already in progress")
    balance = wallet_service.get_or_create_wallet(db, user_id).balance
    if quote.credits > balance:
        raise InsufficientCreditsError(
            f"You need {quote.credits} credit(s) to generate more images (balance {balance})."
        )


# --- locked start / settle ---


def _lock_project(db: Session, project_id: uuid.UUID) -> Project:
    return db.query(Project).filter(Project.id == project_id).with_for_update().populate_existing().one()


def _lock_wallet(db: Session, user_id: uuid.UUID) -> None:
    wallet_service.get_or_create_wallet(db, user_id)
    db.query(CreditWallet).filter(CreditWallet.user_id == user_id).with_for_update().one()


def start_run(
    db: Session, *, project: Project, tier: str, user_id: uuid.UUID, roles: Sequence[str]
) -> RunQuote:
    """Locks the project row, re-checks purchase / active run / balance,
    assigns `run_number = max + 1` and inserts one queued row per role with
    the quote. Raises TierNotPurchasedError, ImageRunActiveError or
    InsufficientCreditsError with nothing written. Caller commits."""
    if not roles:
        raise ValueError("an image run needs at least one role")
    locked = _lock_project(db, project.id)
    _require_purchased(db, locked, tier)
    quote = _quote(db, locked.id, tier)
    check_can_start(db, user_id, locked.id, tier, quote)
    for role in roles:
        db.add(
            ImageBatch(
                user_id=user_id,
                project_id=locked.id,
                tier=tier,
                run_number=quote.run_number,
                quoted_credits=quote.credits,
                role=role,
                status="queued",
            )
        )
    db.flush()
    logger.info(
        "image run started",
        extra={
            "event": "image_gen.run_started",
            "project_id": str(locked.id),
            "tier": tier,
            "run_number": quote.run_number,
            "included": quote.included,
            "quoted_credits": quote.credits,
        },
    )
    return quote


def settle_run(
    db: Session, *, project_id: uuid.UUID, tier: str, run_number: int, passed_count: int, now: datetime
) -> SettleResult | None:
    """Decides and applies the charge for a finished run (see the module
    docstring). Returns None when nothing passed (nothing written). Raises
    InsufficientCreditsError with nothing written. Caller commits."""
    if passed_count <= 0:
        return None

    _lock_project(db, project_id)
    rows = _run_rows(db, project_id, tier, run_number)
    if not rows:
        raise ValueError(f"no image run {run_number} for project {project_id} tier {tier!r}")
    user_id = rows[0].user_id
    _lock_wallet(db, user_id)
    rows = _run_rows(db, project_id, tier, run_number)

    decided = decide_run_charge(
        count_succeeded_runs_before(db, project_id, tier, run_number),
        cost_settings_service.get_image_regen_credits(db=db),
    )
    quoted = rows[0].quoted_credits
    credits = decided.credits if quoted is None else min(decided.credits, max(0, quoted))

    charged = False
    if credits > 0:
        wallet_service.spend(
            db,
            user_id,
            credits,
            IMAGE_REGEN_REASON,
            related_project_id=project_id,
            idempotency_key=image_regen_key(project_id, tier, run_number),
        )
        charged = True

    for i, row in enumerate(rows):
        row.is_free = decided.included
        row.charged_credits = credits if i == 0 else 0
        if row.finished_at is None:
            row.finished_at = now
    db.flush()

    if charged:
        logger.info(
            "image run charged",
            extra={
                "event": "image_gen.charged",
                "user_id": str(user_id),
                "project_id": str(project_id),
                "tier": tier,
                "run_number": run_number,
                "credits": credits,
            },
        )
    return SettleResult(charged=charged, included=decided.included, credits=credits, run_number=run_number)
