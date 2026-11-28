"""Generate logo & hero on a purchased tier: the run list, candidate images
and switching (PRD-phase2 R2 FR-P2-46/48/49/50/55;
docs/phase2-implementation-plan.md "M3 (R2)" -> Routes). The start route
(POST .../brand-images) is T3.12.

Every route needs the owner (another user's or an admin-deleted project is
a 404, as on GET /projects/{id}), an active tier, and a purchase of that
tier (403, as Download / Generate all pages / Run SEO). Expired previews
don't matter: purchased tiers are never cleaned up. Candidate files are
served here only, never by the preview route; the client never sends a
path, only a candidate id that is looked up in image_batches rows.
"""

import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..auth.dependencies import get_current_user
from ..config import get_settings
from ..db.session import get_db
from ..models import Project, User
from ..schemas.brand_images import (
    BrandImageCandidate,
    BrandImageRun,
    BrandImageSelectionState,
    BrandImageSelectRequest,
    BrandImagesResponse,
)
from ..services import brand_images_service, image_credit_service, tier_actions_service
from ..services.brand_swap_service import SWAP_ROLES, BrandSwapError
from ..services.draft_service import IMAGE_SUFFIXES
from .downloads import NOT_PURCHASED_DETAIL, _require_active_tier, _require_purchased

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["brand-images"])

BUSY_DETAIL = "This design is still being built -- switch images when it has finished"
NOT_FOUND_DETAIL = "No such image for this design"


def _fetch_project(db: Session, project_id: uuid.UUID) -> Project | None:
    return db.get(Project, project_id)


def _owned_purchased_project(db: Session, project_id: str, tier: str, user: User) -> Project:
    try:
        project = _fetch_project(db, uuid.UUID(project_id))
    except ValueError:
        project = None
    if project is None or project.user_id != user.id or project.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"No project found for id {project_id}")
    _require_active_tier(tier)
    _require_purchased(db, project, tier)
    return project


def _project_root(project: Project) -> Path:
    return Path(get_settings().storage_root) / "projects" / str(project.id)


def _image_url(project_id, tier: str, candidate_id: str) -> str:
    return f"/api/v1/projects/{project_id}/tiers/{tier}/brand-images/{candidate_id}"


def _runs(project: Project, tier: str, batches) -> list[BrandImageRun]:
    by_run: dict[int, list] = {}
    for batch in batches:
        by_run.setdefault(batch.run_number or 0, []).append(batch)
    runs = []
    for number in sorted(by_run, reverse=True):
        rows = by_run[number]
        candidates = [
            BrandImageCandidate(
                candidate_id=str(c.get("id")),
                batch_id=str(batch.id),
                role=batch.role,
                passed=c.get("passed") is True,
                qc=c.get("qc") if isinstance(c.get("qc"), dict) else None,
                image_url=_image_url(project.id, tier, c["id"]) if brand_images_service.servable(batch, c) else None,
            )
            for batch in rows
            for c in batch.candidates or []
            if isinstance(c, dict) and c.get("id")
        ]
        finished = [r.finished_at for r in rows if r.finished_at is not None]
        runs.append(
            BrandImageRun(
                run_number=number,
                status=tier_actions_service.brand_images_status(rows),
                roles={r.role: r.status for r in rows},
                included=any(r.is_free for r in rows),
                quoted_credits=rows[0].quoted_credits,
                charged_credits=sum(r.charged_credits or 0 for r in rows),
                created_at=min((r.created_at for r in rows if r.created_at is not None), default=None),
                finished_at=max(finished) if len(finished) == len(rows) else None,
                candidates=candidates,
            )
        )
    return runs


def _response(db: Session, project: Project, tier: str) -> BrandImagesResponse:
    try:
        quote = image_credit_service.quote_run(db, project, tier)
    except image_credit_service.TierNotPurchasedError:
        raise HTTPException(status_code=403, detail=NOT_PURCHASED_DETAIL) from None
    batches = brand_images_service.tier_batches(db, project.id, tier)
    selections = brand_images_service.tier_selections(db, project.id, tier)
    newest = max((b.run_number or 0 for b in batches), default=0)
    return BrandImagesResponse(
        project_id=str(project.id),
        tier=tier,
        status=tier_actions_service.brand_images_status([b for b in batches if (b.run_number or 0) == newest]),
        run_active=any(b.status in image_credit_service.ACTIVE_STATUSES for b in batches),
        next_run_credits=quote.credits,
        next_run_included=quote.included,
        v=brand_images_service.preview_version(selections.values()),
        selections=[
            BrandImageSelectionState(
                role=role,
                candidate_id=row.candidate_id if row else None,
                batch_id=str(row.batch_id) if row and row.batch_id else None,
                version=(row.version or 0) if row else 0,
                applied_at=row.applied_at if row else None,
                dirs=((row.details or {}).get("dirs") or {}) if row else {},
            )
            for role in SWAP_ROLES
            for row in [selections.get(role)]
        ],
        runs=_runs(project, tier, batches),
    )


@router.get("/projects/{project_id}/tiers/{tier}/brand-images", response_model=BrandImagesResponse)
def get_brand_images(
    project_id: str,
    tier: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BrandImagesResponse:
    """Runs (newest first) with their candidates and QC result, the current
    logo / hero selection, what the next run would cost, and the preview's
    ?v= token."""
    project = _owned_purchased_project(db, project_id, tier, current_user)
    return _response(db, project, tier)


@router.post("/projects/{project_id}/tiers/{tier}/brand-images/select", response_model=BrandImagesResponse)
def select_brand_image(
    project_id: str,
    tier: str,
    payload: BrandImageSelectRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BrandImagesResponse:
    """Apply a candidate to the tier's preview, full/ and seo/ copies (and
    so its ZIP), or go back to Original with `candidate_id: null`. Free and
    repeatable; 409 while a build of the project may still be writing."""
    project = _owned_purchased_project(db, project_id, tier, current_user)
    try:
        brand_images_service.select(
            db, project, tier, payload.role, payload.candidate_id, _project_root(project)
        )
    except brand_images_service.SwitchBlockedError:
        db.rollback()
        raise HTTPException(status_code=409, detail=BUSY_DETAIL) from None
    except (brand_images_service.CandidateNotFoundError, BrandSwapError):
        db.rollback()
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL) from None
    except Exception:
        db.rollback()
        logger.exception(
            "Brand image switch failed",
            extra={"event": "brand_swap.select_failed", "project_id": str(project.id), "tier": tier},
        )
        raise
    db.commit()
    return _response(db, project, tier)


@router.get("/projects/{project_id}/tiers/{tier}/brand-images/{candidate_id}")
def serve_brand_image(
    project_id: str,
    tier: str,
    candidate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    """One passed candidate image, owner only (never through /preview)."""
    project = _owned_purchased_project(db, project_id, tier, current_user)
    try:
        _, path = brand_images_service.candidate_file(
            _project_root(project), brand_images_service.tier_batches(db, project.id, tier), candidate_id, tier=tier
        )
    except brand_images_service.CandidateNotFoundError:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL) from None
    media_type = IMAGE_SUFFIXES.get(path.suffix.lower())
    if media_type is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"},
    )
