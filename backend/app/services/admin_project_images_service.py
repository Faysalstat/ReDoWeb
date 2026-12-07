"""Admin view of one project's Phase 2 brief and image runs (PRD-phase2
FR-P2-43 as revised by R2; T8.4). Read-only: nothing here writes.

- the wizard brief (`kind == "new"` only): the project's wizard draft,
  found the same way the brief stage finds it (draft_service.load_project_draft).
  `ProjectDraft.created_at` is the start of the current draft lifecycle
  (reset when an expired draft is resumed), not the first creation time;
- every image_batches row of the project grouped by tier, in the order
  brand_images_service.tier_batches uses, and every selection row (rows
  with the legacy "hero" role, from before AI hero generation was removed
  in T11.1, stay in the run history; the selections list is logo only);
- image costs: TokenUsageLog `cost_estimate_usd` summed per image purpose.
  The run task records these rows with `job_id=None`, so they are never
  part of a generation job's cost. Since T3.14 the stored cost is
  OpenRouter's reported `usage.cost` (the token estimate when none was
  reported) and the rows carry the run's tier / run_number, so each run
  also gets its own cost (image_costs_by_run).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import BrandImageSelection, ImageBatch, ProjectDraft, TokenUsageLog
from .draft_service import load_project_draft

IMAGE_PURPOSES = ("image_generation", "image_qc", "image_moderation")


@dataclass(frozen=True)
class ImageCostLine:
    purpose: str
    cost_usd: float
    call_count: int


def project_brief(db: Session, project) -> ProjectDraft | None:
    """The wizard draft of a new site, or None (redesigns, or no draft)."""
    if getattr(project, "kind", None) != "new":
        return None
    try:
        return load_project_draft(db, project)
    except LookupError:
        return None


def batches_by_tier(db: Session, project_id: uuid.UUID) -> dict[str, list[ImageBatch]]:
    """tier -> that tier's rows, oldest run first. Pre-R2 rows without a
    tier are left out (they belong to no purchased tier)."""
    rows = db.query(ImageBatch).filter(ImageBatch.project_id == project_id, ImageBatch.tier.isnot(None)).all()
    grouped: dict[str, list[ImageBatch]] = {}
    for row in sorted(rows, key=lambda r: (r.run_number or 0, r.created_at or datetime.min, str(r.id))):
        grouped.setdefault(row.tier, []).append(row)
    return grouped


def selections_by_tier(db: Session, project_id: uuid.UUID) -> dict[str, dict[str, BrandImageSelection]]:
    rows = db.query(BrandImageSelection).filter(BrandImageSelection.project_id == project_id).all()
    grouped: dict[str, dict[str, BrandImageSelection]] = {}
    for row in rows:
        grouped.setdefault(row.tier, {})[row.role] = row
    return grouped


def image_costs(db: Session, project_id: uuid.UUID) -> list[ImageCostLine]:
    """One line per image purpose (zero when there were no calls)."""
    rows = db.execute(
        select(
            TokenUsageLog.purpose,
            func.coalesce(func.sum(TokenUsageLog.cost_estimate_usd), 0),
            func.count(),
        )
        .where(TokenUsageLog.project_id == project_id, TokenUsageLog.purpose.in_(IMAGE_PURPOSES))
        .group_by(TokenUsageLog.purpose)
    ).all()
    found = {purpose: (float(cost), int(count)) for purpose, cost, count in rows}
    return [ImageCostLine(purpose, *found.get(purpose, (0.0, 0))) for purpose in IMAGE_PURPOSES]


def image_costs_by_run(db: Session, project_id: uuid.UUID) -> dict[tuple[str, int], float]:
    """(tier, run_number) -> that run's image cost, all image purposes.
    Only rows the run task attributed (T3.14) are counted; older rows
    without a tier / run_number stay in the project-level lines only."""
    rows = db.execute(
        select(
            TokenUsageLog.tier,
            TokenUsageLog.run_number,
            func.coalesce(func.sum(TokenUsageLog.cost_estimate_usd), 0),
        )
        .where(
            TokenUsageLog.project_id == project_id,
            TokenUsageLog.purpose.in_(IMAGE_PURPOSES),
            TokenUsageLog.tier.isnot(None),
            TokenUsageLog.run_number.isnot(None),
        )
        .group_by(TokenUsageLog.tier, TokenUsageLog.run_number)
    ).all()
    return {(tier, int(run)): float(cost) for tier, run, cost in rows}
