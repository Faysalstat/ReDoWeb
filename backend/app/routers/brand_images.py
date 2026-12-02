"""Generate logo & hero on a purchased tier: the run list, candidate images
and switching (PRD-phase2 R2 FR-P2-46/48/49/50/55;
docs/phase2-implementation-plan.md "M3 (R2)" -> Routes). The start route
(POST .../brand-images) quotes and starts a run (run task:
workers/tasks_images.run_brand_images_task).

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

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..auth.dependencies import get_current_user
from ..config import get_settings
from ..db.session import get_db
from ..models import Project, User
from ..rate_limit import limiter, user_or_ip
from ..schemas.brand_images import (
    BrandImageCandidate,
    BrandImageRun,
    BrandImageRunStartResponse,
    BrandImageSelectionState,
    BrandImageSelectRequest,
    BrandImagesResponse,
    LogoBriefRequest,
    LogoBriefResponse,
    LogoDisplayRequest,
    LogoDisplayState,
)
from ..services import (
    brand_brief_service,
    brand_images_service,
    brand_swap_service,
    cost_settings_service,
    image_credit_service,
    tier_actions_service,
)
from ..services.brand_swap_service import SWAP_ROLES, BrandSwapError
from ..services.draft_service import IMAGE_SUFFIXES
from ..services.wallet_service import InsufficientCreditsError, get_or_create_wallet
from ..workers.queue import enqueue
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


def _owned_project_with_a_purchase(db: Session, project_id: str, user: User) -> Project:
    """The logo brief is per project: owner + not deleted (404), and any
    tier of it bought (403, same detail as the per-tier actions)."""
    try:
        project = _fetch_project(db, uuid.UUID(project_id))
    except ValueError:
        project = None
    if project is None or project.user_id != user.id or project.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"No project found for id {project_id}")
    if not tier_actions_service.is_any_tier_purchased(db, project):
        raise HTTPException(status_code=403, detail=NOT_PURCHASED_DETAIL)
    return project


def _project_root(project: Project) -> Path:
    return Path(get_settings().storage_root) / "projects" / str(project.id)


def _image_url(project_id, tier: str, candidate_id: str) -> str:
    return f"/api/v1/projects/{project_id}/tiers/{tier}/brand-images/{candidate_id}"


def _original_file(project: Project, tier: str, role: str, selection) -> Path | None:
    try:
        return brand_swap_service.original_image_file(_project_root(project), tier, role, selection)
    except BrandSwapError:
        return None


def _original_url(project: Project, tier: str, role: str, selection) -> str | None:
    if _original_file(project, tier, role, selection) is None:
        return None
    return f"/api/v1/projects/{project.id}/tiers/{tier}/brand-images/original/{role}"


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
                roles={r.role: image_credit_service.display_status(r) for r in rows},
                included=any(r.is_free for r in rows),
                quoted_credits=rows[0].quoted_credits,
                charged_credits=sum(r.charged_credits or 0 for r in rows),
                created_at=min((r.created_at for r in rows if r.created_at is not None), default=None),
                finished_at=max(finished) if len(finished) == len(rows) else None,
                candidates=candidates,
                sections_applied=any(
                    isinstance(c, dict) and c.get("applied_slot")
                    for r in rows
                    if r.role == "section"
                    for c in r.candidates or []
                ),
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
    # A crashed worker's stale row is not active (display only; start_run
    # marks it failed), so the user can start a new run.
    run_active = any(image_credit_service.is_active(b) for b in batches)
    return BrandImagesResponse(
        project_id=str(project.id),
        tier=tier,
        status=tier_actions_service.brand_images_status([b for b in batches if (b.run_number or 0) == newest]),
        run_active=run_active,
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
                original_image_url=_original_url(project, tier, role, row),
            )
            for role in SWAP_ROLES
            for row in [selections.get(role)]
        ],
        runs=_runs(project, tier, batches),
        logo_display=LogoDisplayState(
            **brand_images_service.logo_display_state(
                _project_root(project), tier, selections.get("logo"), run_active=run_active
            )
        ),
        hero_enabled=cost_settings_service.get_hero_generation_enabled(db=db),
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


ACTIVE_RUN_DETAIL = "Images for this design are already being generated"


@router.post("/projects/{project_id}/tiers/{tier}/brand-images", response_model=BrandImageRunStartResponse)
@limiter.limit(get_settings().rate_limit_image_run, key_func=user_or_ip)
def start_brand_image_run(
    project_id: str,
    tier: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BrandImageRunStartResponse:
    """Generate logo & hero (+ section images for a new site): quotes the
    run (the first per purchased tier is included, later ones cost
    `image_regen_credits`), inserts its queued rows under the project lock
    and enqueues the run task in the same transaction. 402 when a paid
    quote is above the balance, 409 while a run for the tier is active."""
    project = _owned_purchased_project(db, project_id, tier, current_user)
    try:
        quote = image_credit_service.start_run(
            db,
            project=project,
            tier=tier,
            user_id=project.user_id,
            roles=brand_images_service.run_roles(db, getattr(project, "kind", None)),
        )
    except image_credit_service.TierNotPurchasedError:
        db.rollback()
        raise HTTPException(status_code=403, detail=NOT_PURCHASED_DETAIL) from None
    except image_credit_service.ImageRunActiveError:
        db.rollback()
        raise HTTPException(status_code=409, detail=ACTIVE_RUN_DETAIL) from None
    except InsufficientCreditsError as exc:
        db.rollback()
        required = image_credit_service.quote_run(db, project, tier).credits
        balance = get_or_create_wallet(db, project.user_id).balance
        db.commit()
        # Same structure as POST /purchase's 402, so the client can offer an
        # exact top-up.
        raise HTTPException(
            status_code=402,
            detail={
                "message": "Insufficient credits to generate more images",
                "required": required,
                "balance": balance,
                "shortfall": max(required - balance, 0),
            },
        ) from exc
    enqueue(
        db,
        "run_brand_images",
        {"project_id": str(project.id), "tier": tier, "run_number": quote.run_number},
    )
    db.commit()
    return BrandImageRunStartResponse(run_number=quote.run_number, quoted_credits=quote.credits)


@router.post("/projects/{project_id}/tiers/{tier}/brand-images/select", response_model=BrandImagesResponse)
@limiter.limit(get_settings().rate_limit_image_select, key_func=user_or_ip)
def select_brand_image(
    project_id: str,
    tier: str,
    payload: BrandImageSelectRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BrandImagesResponse:
    """Apply a candidate to the tier's preview, full/ and seo/ copies (and
    so its ZIP), or go back to Original with `candidate_id: null`. Free and
    repeatable; 409 while a build of the project may still be writing."""
    project = _owned_purchased_project(db, project_id, tier, current_user)
    try:
        changed = brand_images_service.select(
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
            extra={"event": "brand_swap.select_failed", "project_id": str(project.id), "tier": tier,
                   "role": payload.role},
        )
        raise
    applied = None
    if changed is not None:
        applied = {"candidate_id": changed.candidate_id or "original", "version": changed.version}
    db.commit()
    if applied is not None:
        # One line per user switch, after the commit (the lower-level
        # brand_swap.applied also fires when a full-site / SEO build
        # re-applies the choice, so it can't count switches).
        logger.info(
            "Brand image selected",
            extra={"event": "image_gen.applied", "user_id": str(current_user.id), "project_id": str(project.id),
                   "tier": tier, "role": payload.role, **applied},
        )
    return _response(db, project, tier)


@router.put("/projects/{project_id}/tiers/{tier}/brand-images/logo-display", response_model=BrandImagesResponse)
@limiter.limit(get_settings().rate_limit_image_select, key_func=user_or_ip)
def put_logo_display(
    project_id: str,
    tier: str,
    payload: LogoDisplayRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BrandImagesResponse:
    """"Show name in logo" (null = smart default) and Auto / Light / Dark
    (T10.7, FR-P2-67): saved on the tier's logo selection (created if
    missing) and the current logo re-applied with them. Free; 409 while a
    build of the project may still be writing, like select."""
    project = _owned_purchased_project(db, project_id, tier, current_user)
    try:
        row = brand_images_service.set_logo_display(
            db, project, tier, payload.show_name, payload.theme, _project_root(project)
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
            "Logo display change failed",
            extra={"event": "brand_swap.logo_display_failed", "project_id": str(project.id), "tier": tier},
        )
        raise
    version = row.version
    db.commit()
    logger.info(
        "Logo display changed",
        extra={"event": "image_gen.logo_display", "user_id": str(current_user.id), "project_id": str(project.id),
               "tier": tier, "show_name": payload.show_name, "theme": payload.theme, "version": version},
    )
    return _response(db, project, tier)


def _logo_brief_response(state: brand_brief_service.LogoBriefState) -> LogoBriefResponse:
    return LogoBriefResponse(
        brand_name=state.brand_name,
        logo_idea=state.logo_idea,
        saved=state.saved,
        suggested_brand_name=state.suggested_brand_name,
        suggested_logo_idea=state.suggested_logo_idea,
    )


# Both logo-brief routes use the select limit (60/minute): the panel reads
# the brief once when it opens and saves it before a run, so the serve
# limit (sized for many thumbnails per page) would be needlessly loose.
@router.get("/projects/{project_id}/logo-brief", response_model=LogoBriefResponse)
@limiter.limit(get_settings().rate_limit_image_select, key_func=user_or_ip)
def get_logo_brief(
    project_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LogoBriefResponse:
    """The project's logo brief (PRD-phase2 R3 FR-P2-56): the saved brand
    name and logo idea, or the blueprint pre-fill when nothing is saved
    (`saved: false`), plus the suggestions. Needs any purchased tier."""
    project = _owned_project_with_a_purchase(db, project_id, current_user)
    return _logo_brief_response(brand_brief_service.get_brief(db, project))


@router.put("/projects/{project_id}/logo-brief", response_model=LogoBriefResponse)
@limiter.limit(get_settings().rate_limit_image_select, key_func=user_or_ip)
def put_logo_brief(
    project_id: str,
    payload: LogoBriefRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LogoBriefResponse:
    """Saves the logo brief (free, repeatable). The body is cleaned and
    length-checked by LogoBriefRequest (422); moderation runs at generation
    time, not here."""
    project = _owned_project_with_a_purchase(db, project_id, current_user)
    brand_brief_service.save_brief(db, project, current_user, payload.brand_name, payload.logo_idea)
    return _logo_brief_response(brand_brief_service.get_brief(db, project))


@router.get("/projects/{project_id}/tiers/{tier}/brand-images/original/{role}")
@limiter.limit(get_settings().rate_limit_image_serve, key_func=user_or_ip)
def serve_original_brand_image(
    project_id: str,
    tier: str,
    role: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    """The tier's Original logo / hero (the image the design had before any
    switch), owner only, for the "Original" thumbnail. 404 when there is
    none. The file is found from the selection row / blueprint on the
    server, never from a client path."""
    project = _owned_purchased_project(db, project_id, tier, current_user)
    if role not in SWAP_ROLES:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    path = _original_file(project, tier, role, brand_images_service.tier_selections(db, project.id, tier).get(role))
    media_type = IMAGE_SUFFIXES.get(path.suffix.lower()) if path is not None else None
    if media_type is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    return FileResponse(
        path,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            # A redesign's original may be a crawled file: never let it run.
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.get("/projects/{project_id}/tiers/{tier}/brand-images/{candidate_id}")
@limiter.limit(get_settings().rate_limit_image_serve, key_func=user_or_ip)
def serve_brand_image(
    project_id: str,
    tier: str,
    candidate_id: str,
    request: Request,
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
