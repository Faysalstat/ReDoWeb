"""Credits for Phase 2 image batches (PRD FR-P2-39, FR-P2-35).

Rules:
- the first batch per role per draft is free, as long as the user has used
  fewer than `image_free_batches_per_day` free batches in the last 24 h;
- every other batch costs `image_regen_credits` (default 2);
- a batch is only charged once at least one candidate passed QC. A refused,
  failed or empty batch is never charged and never counts as a free batch;
- "free batches used today" is counted from `image_batches` rows
  (`is_free` and `status == "succeeded"` in the last 24 h), not a counter.

The decision is pure (`decide_batch_charge`). The rest is thin queries plus
one `wallet_service.spend()` call with key `image_regen:{draft}:{role}:{n}`.

Intended call order for T3.4 (route + queue task):

1. Request route: `quote_batch()` then `check_can_request()` (fast-fail,
   402 on `InsufficientCreditsError`, same style as `_create_project`).
   This is a UX check only; nothing is charged and nothing is locked.
2. Queue task, after the agent ran and the passed candidates are on disk:
   `settle_batch(db, batch_id=..., passed_count=..., now=...)` and then
   commit. It locks the draft row and the user's wallet row
   (`SELECT ... FOR UPDATE`, in that order), re-reads the batch, re-decides
   free/paid from committed rows, spends, and marks the batch `succeeded`
   with `is_free`/`charged_credits` in the same transaction. Two concurrent
   batches for the same draft (or two drafts of the same user) therefore
   settle one after the other, and the second one sees the first as a
   succeeded (free) batch, so they can't both be free.
   With `passed_count == 0` it changes nothing; the task marks the batch
   `failed`/`refused` itself. If `settle_batch` raises
   `InsufficientCreditsError` (balance spent elsewhere meanwhile), nothing
   was written; the task should mark the batch failed, uncharged.

The row locks are Postgres-only in effect: SQLite ignores FOR UPDATE, and
`image_batches`/`project_drafts` can't be created in the SQLite test DB
(JSONB), so the tests cover the decision, the charge and the settle flow
with the queries faked.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import CreditWallet, ImageBatch, ProjectDraft
from . import cost_settings_service, wallet_service
from .wallet_service import InsufficientCreditsError

logger = logging.getLogger(__name__)

IMAGE_REGEN_REASON = "image_regen"
_IMAGE_REGEN_KEY_PREFIX = "image_regen:"
FREE_WINDOW = timedelta(hours=24)
# A request needs at least this balance even when the batch would be free.
MIN_BALANCE_TO_REQUEST = 1

__all__ = [
    "BatchCharge",
    "InsufficientCreditsError",
    "SettleResult",
    "charge_batch",
    "check_can_request",
    "count_free_batches_today",
    "decide_batch_charge",
    "image_regen_key",
    "is_first_batch_for_role",
    "quote_batch",
    "settle_batch",
]


@dataclass(frozen=True)
class BatchCharge:
    is_free: bool
    credits: int


@dataclass(frozen=True)
class SettleResult:
    charged: bool
    is_free: bool
    credits: int
    batch_number: int
    already_settled: bool = False


def decide_batch_charge(
    *, is_first_for_role_in_draft: bool, free_used_today: int, daily_cap: int, regen_price: int
) -> BatchCharge:
    """Free when it's the first batch for this role in this draft and the
    user's daily free allowance isn't used up; otherwise paid at
    `regen_price`. With `regen_price == 0` a non-free batch comes out as
    `is_free=False, credits=0`: it costs nothing but doesn't use up a free
    batch, so the daily allowance only counts real free batches."""
    if is_first_for_role_in_draft and free_used_today < daily_cap:
        return BatchCharge(is_free=True, credits=0)
    return BatchCharge(is_free=False, credits=max(0, int(regen_price)))


def image_regen_key(draft_id: uuid.UUID, role: str, batch_number: int) -> str:
    """The one place the image-batch ledger key is built."""
    return f"{_IMAGE_REGEN_KEY_PREFIX}{draft_id}:{role}:{batch_number}"


# --- thin queries (statement builders are unit-tested by compiling them) ---


def _free_batches_since_stmt(user_id: uuid.UUID, since: datetime, exclude_batch_id: uuid.UUID | None = None):
    stmt = select(func.count(ImageBatch.id)).where(
        ImageBatch.user_id == user_id,
        ImageBatch.is_free.is_(True),
        ImageBatch.status == "succeeded",
        ImageBatch.created_at >= since,
    )
    if exclude_batch_id is not None:
        stmt = stmt.where(ImageBatch.id != exclude_batch_id)
    return stmt


def _succeeded_for_role_stmt(draft_id: uuid.UUID, role: str, exclude_batch_id: uuid.UUID | None = None):
    stmt = select(func.count(ImageBatch.id)).where(
        ImageBatch.draft_id == draft_id,
        ImageBatch.role == role,
        ImageBatch.status == "succeeded",
    )
    if exclude_batch_id is not None:
        stmt = stmt.where(ImageBatch.id != exclude_batch_id)
    return stmt


def count_free_batches_today(
    db: Session, user_id: uuid.UUID, now: datetime, *, exclude_batch_id: uuid.UUID | None = None
) -> int:
    """Free batches that actually succeeded for this user in the last 24 h,
    across all their drafts."""
    return int(db.execute(_free_batches_since_stmt(user_id, now - FREE_WINDOW, exclude_batch_id)).scalar_one())


def count_succeeded_batches_for_role(
    db: Session, draft_id: uuid.UUID, role: str, *, exclude_batch_id: uuid.UUID | None = None
) -> int:
    return int(db.execute(_succeeded_for_role_stmt(draft_id, role, exclude_batch_id)).scalar_one())


def is_first_batch_for_role(
    db: Session, draft_id: uuid.UUID, role: str, *, exclude_batch_id: uuid.UUID | None = None
) -> bool:
    """No succeeded batch for this role in this draft yet. Refused, failed
    and in-flight batches don't count (FR-P2-35)."""
    return count_succeeded_batches_for_role(db, draft_id, role, exclude_batch_id=exclude_batch_id) == 0


def _decide(
    db: Session, *, user_id: uuid.UUID, draft_id: uuid.UUID, role: str, now: datetime,
    exclude_batch_id: uuid.UUID | None = None,
) -> BatchCharge:
    return decide_batch_charge(
        is_first_for_role_in_draft=is_first_batch_for_role(db, draft_id, role, exclude_batch_id=exclude_batch_id),
        free_used_today=count_free_batches_today(db, user_id, now, exclude_batch_id=exclude_batch_id),
        daily_cap=cost_settings_service.get_image_free_batches_per_day(db=db),
        regen_price=cost_settings_service.get_image_regen_credits(db=db),
    )


def quote_batch(db: Session, user_id: uuid.UUID, draft_id: uuid.UUID, role: str, now: datetime) -> BatchCharge:
    """What a batch requested now would cost (for the request route's
    `will_charge`). Not binding: `settle_batch` re-decides under a lock."""
    return _decide(db, user_id=user_id, draft_id=draft_id, role=role, now=now)


def check_can_request(db: Session, user_id: uuid.UUID, quote: BatchCharge) -> None:
    """Request-time fast-fail: balance must be >= 1, and >= the price when
    the batch would be paid. Raises InsufficientCreditsError; the route maps
    it to 402."""
    balance = wallet_service.get_or_create_wallet(db, user_id).balance
    needed = max(MIN_BALANCE_TO_REQUEST, quote.credits)
    if balance < needed:
        raise InsufficientCreditsError(
            f"You need at least {needed} credit(s) to generate images (balance {balance})."
        )


def charge_batch(
    db: Session,
    *,
    user_id: uuid.UUID,
    draft_id: uuid.UUID,
    role: str,
    batch_number: int,
    credits: int,
    passed_count: int,
) -> bool:
    """Spends `credits` for a batch, only if at least one candidate passed
    and the batch isn't free. Idempotent per (draft, role, batch_number)
    through spend()'s lock-then-check key. Returns True when a charge was
    made or already existed under the key. Raises InsufficientCreditsError
    (nothing written) when the balance can't cover it. Caller commits."""
    if passed_count <= 0 or credits <= 0:
        return False
    key = image_regen_key(draft_id, role, batch_number)
    wallet_service.spend(db, user_id, credits, IMAGE_REGEN_REASON, idempotency_key=key)
    logger.info(
        "image batch charged",
        extra={
            "event": "image_gen.charged",
            "user_id": str(user_id),
            "draft_id": str(draft_id),
            "role": role,
            "credits": credits,
            "batch_number": batch_number,
        },
    )
    return True


# --- locked settle (used by the T3.4 queue task) ---


def _lock_draft(db: Session, draft_id: uuid.UUID) -> ProjectDraft:
    return db.query(ProjectDraft).filter(ProjectDraft.id == draft_id).with_for_update().populate_existing().one()


def _lock_wallet(db: Session, user_id: uuid.UUID) -> None:
    # Serializes settles across the user's drafts too, so the daily free cap
    # holds when two drafts (one per kind) settle at the same moment.
    wallet_service.get_or_create_wallet(db, user_id)
    db.query(CreditWallet).filter(CreditWallet.user_id == user_id).with_for_update().one()


def _reload_batch(db: Session, batch_id: uuid.UUID) -> ImageBatch:
    return db.query(ImageBatch).filter(ImageBatch.id == batch_id).populate_existing().one()


def settle_batch(db: Session, *, batch_id: uuid.UUID, passed_count: int, now: datetime) -> SettleResult | None:
    """Decides and applies the charge for a finished draft batch, under a
    row lock on the draft (then the wallet). See the module docstring for
    the call order. Returns None when nothing passed (no charge, no free
    batch used, batch untouched). A batch already `succeeded` is returned
    as `already_settled` without a second charge. Caller commits."""
    if passed_count <= 0:
        return None

    batch = _reload_batch(db, batch_id)
    if batch.draft_id is None:
        raise ValueError(f"image batch {batch_id} has no draft; section images are not charged here")
    draft = _lock_draft(db, batch.draft_id)
    _lock_wallet(db, batch.user_id)
    batch = _reload_batch(db, batch_id)

    prior = count_succeeded_batches_for_role(db, draft.id, batch.role, exclude_batch_id=batch.id)
    batch_number = prior + 1
    if batch.status == "succeeded":
        return SettleResult(
            charged=batch.charged_credits > 0,
            is_free=batch.is_free,
            credits=batch.charged_credits,
            batch_number=batch_number,
            already_settled=True,
        )

    charge = _decide(db, user_id=batch.user_id, draft_id=draft.id, role=batch.role, now=now, exclude_batch_id=batch.id)
    charged = charge_batch(
        db,
        user_id=batch.user_id,
        draft_id=draft.id,
        role=batch.role,
        batch_number=batch_number,
        credits=charge.credits,
        passed_count=passed_count,
    )

    batch.status = "succeeded"
    batch.is_free = charge.is_free
    batch.charged_credits = charge.credits if charged else 0
    batch.finished_at = now
    if charge.is_free:
        draft.free_batches_used = (draft.free_batches_used or 0) + 1
    else:
        draft.paid_batches_used = (draft.paid_batches_used or 0) + 1
    db.flush()
    return SettleResult(charged=charged, is_free=charge.is_free, credits=batch.charged_credits, batch_number=batch_number)
