"""Per-user image run counts for the admin Users pages (PRD-phase2 FR-P2-43
as revised by R2; T8.5). Read-only: nothing here writes.

A run is the set of image_batches rows sharing (project_id, tier,
run_number), as in image_credit_service. Per run:

- **succeeded** when a logo or hero row (`CHARGEABLE_ROLES`) succeeded; a
  run where only section images passed counts as failed, the same rule
  that decides whether the included run is used up (T3.12);
- a succeeded run is **included** when any of its rows has `is_free`,
  otherwise **paid** (a later run, even at a regen price of 0);
- its charge is `sum(charged_credits)` over its rows;
- a run that didn't succeed is **running** while it still has a queued or
  running row that isn't stale (image_credit_service's staleness rule),
  otherwise **failed** (failed, refused, empty or stale; never charged).

Rows with `tier IS NULL` (pre-R2) belong to no purchased tier and are left
out. All users are counted in one grouped query (one row per run), so the
users list adds a single query per page, not one per user.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from ..models import ImageBatch
from .image_credit_service import ACTIVE_STATUSES, CHARGEABLE_ROLES, active_since_is_stale


@dataclass
class UserImageRunStats:
    included_runs: int = 0
    paid_runs: int = 0
    failed_runs: int = 0
    running_runs: int = 0
    credits_charged: int = 0


def image_run_stats(
    db: Session, user_ids: Iterable[uuid.UUID], now: datetime | None = None
) -> dict[uuid.UUID, UserImageRunStats]:
    """user_id -> stats for every id asked for (zeros when it has no runs)."""
    ids = list(dict.fromkeys(user_ids))
    stats = {user_id: UserImageRunStats() for user_id in ids}
    if not ids:
        return stats

    succeeded = func.max(
        case((and_(ImageBatch.role.in_(CHARGEABLE_ROLES), ImageBatch.status == "succeeded"), 1), else_=0)
    )
    # max() over booleans isn't valid in Postgres, so count via a case.
    included = func.max(case((ImageBatch.is_free.is_(True), 1), else_=0))
    charged = func.coalesce(func.sum(ImageBatch.charged_credits), 0)
    newest_active = func.max(case((ImageBatch.status.in_(ACTIVE_STATUSES), ImageBatch.created_at), else_=None))

    rows = db.execute(
        select(ImageBatch.user_id, succeeded, included, charged, newest_active)
        .where(ImageBatch.user_id.in_(ids), ImageBatch.tier.isnot(None))
        .group_by(ImageBatch.user_id, ImageBatch.project_id, ImageBatch.tier, ImageBatch.run_number)
    ).all()

    for user_id, run_succeeded, run_included, run_charged, active_at in rows:
        entry = stats.get(user_id)
        if entry is None:
            continue
        entry.credits_charged += int(run_charged or 0)
        if run_succeeded:
            if run_included:
                entry.included_runs += 1
            else:
                entry.paid_runs += 1
        elif active_at is not None and not active_since_is_stale(active_at, now):
            entry.running_runs += 1
        else:
            entry.failed_runs += 1
    return stats
