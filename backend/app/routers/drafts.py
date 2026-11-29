"""Phase 2 wizard drafts API (docs/phase2-implementation-plan.md M3).

Every route needs a login and is user-scoped: another user's draft is a 404,
the same no-leak convention as /projects/{id}. A submitted draft is
read-only (409 on writes). An expired unsubmitted draft answers 410; the
client calls POST /drafts again, which resets it (services/draft_service.py
has the full expiry rule).

Image-batch request/poll routes are T3.4, submit is T4.7.
"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as StarletteUploadFile

from ..ai import brief_industries
from ..auth.dependencies import get_current_user
from ..config import get_settings
from ..db.session import get_db
from ..models import ProjectDraft, User
from ..rate_limit import limiter, user_or_ip
from ..schemas.draft import (
    DraftBatchSummary,
    DraftCreateRequest,
    DraftPatchRequest,
    DraftResponse,
    DraftSelectRequest,
    IndustriesResponse,
    IndustryItem,
)
from ..services import brand_assets_service, draft_service

router = APIRouter(prefix="/api/v1", tags=["drafts"])


def _load(db: Session, draft_id: uuid.UUID, user: User, *, for_write: bool = False) -> ProjectDraft:
    try:
        return draft_service.get_owned_draft(db, draft_id, user.id, for_write=for_write)
    except draft_service.DraftNotFoundError:
        raise HTTPException(status_code=404, detail=f"No draft found for id {draft_id}")
    except draft_service.DraftReadOnlyError:
        raise HTTPException(status_code=409, detail="This draft was already submitted and can't be changed")
    except draft_service.DraftExpiredError:
        raise HTTPException(status_code=410, detail="This draft has expired -- start the wizard again")


def _response(db: Session, draft: ProjectDraft) -> DraftResponse:
    batches = draft_service.draft_batches(db, draft)
    return DraftResponse(
        draft_id=str(draft.id),
        kind=draft.kind,
        answers=draft.answers or {},
        selected_logo=draft.selected_logo,
        selected_hero=draft.selected_hero,
        selected_logo_id=draft_service.selected_id(draft, batches, "logo"),
        selected_hero_id=draft_service.selected_id(draft, batches, "hero"),
        batches=[
            DraftBatchSummary(
                batch_id=str(batch.id),
                role=batch.role,
                status=batch.status,
                is_free=bool(batch.is_free),
                charged_credits=batch.charged_credits or 0,
                passed_count=len(draft_service.passed_candidates(batch)),
                created_at=batch.created_at,
            )
            for batch in batches
        ],
        expires_at=draft.expires_at,
        submitted_project_id=str(draft.submitted_project_id) if draft.submitted_project_id else None,
        missing_fields=draft_service.missing_fields(draft),
    )


@router.get("/drafts/industries", response_model=IndustriesResponse)
def list_industries(current_user: User = Depends(get_current_user)) -> IndustriesResponse:
    return IndustriesResponse(
        industries=[
            IndustryItem(key=i.key, label=i.label, category=i.category) for i in brief_industries.INDUSTRIES
        ]
    )


@router.post("/drafts", response_model=DraftResponse)
def create_or_resume_draft(
    payload: DraftCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    draft = draft_service.create_or_resume(db, current_user.id, payload.kind)
    return _response(db, draft)


@router.get("/drafts/{draft_id}", response_model=DraftResponse)
def get_draft(
    draft_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    return _response(db, _load(db, draft_id, current_user))


@router.patch("/drafts/{draft_id}", response_model=DraftResponse)
@limiter.limit(get_settings().rate_limit_draft_save, key_func=user_or_ip)
def patch_draft(
    draft_id: uuid.UUID,
    payload: DraftPatchRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    draft = _load(db, draft_id, current_user, for_write=True)
    try:
        draft_service.update_answers(db, draft, payload.answers)
    except draft_service.DraftAnswersError as exc:
        raise HTTPException(status_code=422, detail=exc.errors)
    return _response(db, draft)


@router.post("/drafts/{draft_id}/select", response_model=DraftResponse)
def select_image(
    draft_id: uuid.UUID,
    payload: DraftSelectRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    """Pick a passed AI candidate of this draft (or `upload-{role}` to go
    back to the user's own upload)."""
    draft = _load(db, draft_id, current_user, for_write=True)
    try:
        draft_service.select_candidate(db, draft, payload.role, payload.candidate_id)
    except draft_service.CandidateNotFoundError:
        raise HTTPException(status_code=404, detail="No such image for this draft")
    return _response(db, draft)


@router.post("/drafts/{draft_id}/upload", response_model=DraftResponse)
@limiter.limit(get_settings().rate_limit_draft_upload)
async def upload_image(
    draft_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    """Upload a logo or hero instead of generating one (multipart: role,
    file) and select it. Same limits and re-encode as
    POST /projects/with-brand-assets; the form is parsed here so the size
    check runs before the body is read."""
    draft = await run_in_threadpool(_load, db, draft_id, current_user, for_write=True)
    settings = get_settings()
    max_bytes = settings.brand_asset_max_bytes
    content_length = request.headers.get("content-length")
    if content_length is None or not content_length.isdigit():
        raise HTTPException(status_code=411, detail="Content-Length is required")
    if int(content_length) > max_bytes + 1024 * 1024:
        raise HTTPException(status_code=413, detail="The uploaded file is too large")

    form = await request.form(max_files=1, max_fields=2)
    try:
        role = form.get("role")
        if role not in draft_service.ROLES:
            raise HTTPException(status_code=422, detail="role must be 'logo' or 'hero'")
        upload = form.get("file")
        if not isinstance(upload, StarletteUploadFile) or not upload.filename:
            raise HTTPException(status_code=422, detail="Please choose an image to upload")
        data = await upload.read(max_bytes + 1)
    finally:
        await form.close()

    max_side = settings.brand_logo_max_side_px if role == "logo" else settings.brand_hero_max_side_px
    try:
        image = await run_in_threadpool(
            brand_assets_service.process_image_bytes, data, role, max_bytes=max_bytes, max_side=max_side
        )
    except brand_assets_service.BrandAssetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await run_in_threadpool(draft_service.save_upload, db, draft, image)
    return await run_in_threadpool(_response, db, draft)


@router.delete("/drafts/{draft_id}/selection/{role}", response_model=DraftResponse)
@limiter.limit(get_settings().rate_limit_draft_upload)
def clear_image(
    draft_id: uuid.UUID,
    role: Literal["logo", "hero"],
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DraftResponse:
    """Removes the logo/hero choice ("Create with AI after I buy") and
    deletes the user's upload for the role. Idempotent (200 when already
    empty)."""
    draft = _load(db, draft_id, current_user, for_write=True)
    draft_service.clear_selection(db, draft, role)
    return _response(db, draft)


@router.get("/drafts/{draft_id}/images/{candidate_id}")
@limiter.limit(get_settings().rate_limit_image_serve, key_func=user_or_ip)
def serve_draft_image(
    draft_id: uuid.UUID,
    candidate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    """Owner-only candidate/upload image. Deliberately not under the public
    /preview mount (drafts/ is outside projects/)."""
    draft = _load(db, draft_id, current_user)
    try:
        path = draft_service.resolve_image(db, draft, candidate_id)
    except draft_service.CandidateNotFoundError:
        raise HTTPException(status_code=404, detail="No such image for this draft")
    return FileResponse(
        path,
        media_type=draft_service.IMAGE_SUFFIXES[path.suffix.lower()],
        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"},
    )
