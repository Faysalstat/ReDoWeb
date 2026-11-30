"""Admin view of a project's wizard brief and post-purchase image runs
(PRD-phase2 FR-P2-43, R2; T8.4). Kept apart from GET /projects/{id} so that
response stays exactly as it was. Gated by require_admin through the admin
router. Admins also see admin-deleted projects (their history is kept); a
deleted project's files are gone, so its candidate images 404.

Candidate images are served only through the id lookup the owner route uses
(brand_images_service.candidate_file -> resolve_candidate_path, which keeps
the file inside brand_candidates/{tier}/); the client never sends a path.
"""

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ...config import get_settings
from ...db.session import get_db
from ...models import Project
from ...schemas.admin.project_images import (
    AdminImageCandidate,
    AdminImageCost,
    AdminImageRun,
    AdminImageSelection,
    AdminProjectBrief,
    AdminProjectImagesResponse,
    AdminTierImages,
)
from ...services import admin_project_images_service, brand_images_service, image_credit_service, tier_actions_service
from ...services.brand_swap_service import SWAP_ROLES
from ...services.draft_service import IMAGE_SUFFIXES

router = APIRouter()

NOT_FOUND_DETAIL = "No such image for this project"


def _load_project(db: Session, project_id: uuid.UUID) -> Project | None:
    return db.get(Project, project_id)


def _fetch_project(db: Session, project_id: str) -> Project:
    try:
        project = _load_project(db, uuid.UUID(project_id))
    except ValueError:
        project = None
    if project is None:
        raise HTTPException(status_code=404, detail=f"No project found for id {project_id}")
    return project


def _image_url(project_id, tier: str, candidate_id: str) -> str:
    return f"/api/v1/admin/projects/{project_id}/tiers/{tier}/brand-images/{candidate_id}"


def _runs(project_id, tier: str, batches, selections: dict, run_costs: dict | None = None) -> list[AdminImageRun]:
    run_costs = run_costs or {}
    applied = {(str(row.batch_id), row.candidate_id) for row in selections.values() if row.candidate_id and row.batch_id}
    by_run: dict[int, list] = {}
    for batch in batches:
        by_run.setdefault(batch.run_number or 0, []).append(batch)
    runs = []
    for number in sorted(by_run, reverse=True):
        rows = by_run[number]
        candidates = [
            AdminImageCandidate(
                candidate_id=str(c["id"]),
                batch_id=str(batch.id),
                role=batch.role,
                passed=c.get("passed") is True,
                qc=c.get("qc") if isinstance(c.get("qc"), dict) else None,
                image_url=_image_url(project_id, tier, c["id"]) if brand_images_service.servable(batch, c) else None,
                applied=(str(batch.id), c["id"]) in applied,
                applied_slot=c["applied_slot"] if batch.role == "section" and isinstance(c.get("applied_slot"), int) else None,
            )
            for batch in rows
            for c in batch.candidates or []
            if isinstance(c, dict) and c.get("id")
        ]
        finished = [r.finished_at for r in rows if r.finished_at is not None]
        runs.append(
            AdminImageRun(
                run_number=number,
                status=tier_actions_service.brand_images_status(rows),
                roles={r.role: image_credit_service.display_status(r) for r in rows},
                errors={r.role: r.error for r in rows if r.error},
                included=any(r.is_free for r in rows),
                quoted_credits=rows[0].quoted_credits,
                charged_credits=sum(r.charged_credits or 0 for r in rows),
                created_at=min((r.created_at for r in rows if r.created_at is not None), default=None),
                finished_at=max(finished) if len(finished) == len(rows) else None,
                candidates=candidates,
                image_cost_usd=run_costs.get((tier, number)),
            )
        )
    return runs


def _selections(selections: dict) -> list[AdminImageSelection]:
    return [
        AdminImageSelection(
            role=role,
            candidate_id=row.candidate_id if row else None,
            batch_id=str(row.batch_id) if row and row.batch_id else None,
            version=(row.version or 0) if row else 0,
            applied_at=row.applied_at if row else None,
            dirs=((row.details or {}).get("dirs") or {}) if row else {},
        )
        for role in SWAP_ROLES
        for row in [selections.get(role)]
    ]


@router.get("/projects/{project_id}/brand-images", response_model=AdminProjectImagesResponse)
def get_project_images(project_id: str, db: Session = Depends(get_db)) -> AdminProjectImagesResponse:
    """The brief (new sites) and every image run per tier, newest run first,
    with each candidate's stored QC result, the charge and the applied
    choice; plus the image cost per usage purpose."""
    project = _fetch_project(db, project_id)
    draft = admin_project_images_service.project_brief(db, project)
    batches = admin_project_images_service.batches_by_tier(db, project.id)
    selections = admin_project_images_service.selections_by_tier(db, project.id)
    run_costs = admin_project_images_service.image_costs_by_run(db, project.id)

    tiers = []
    for tier in sorted(set(batches) | set(selections)):
        tier_rows = batches.get(tier, [])
        tier_selections = selections.get(tier, {})
        newest = max((b.run_number or 0 for b in tier_rows), default=0)
        tiers.append(
            AdminTierImages(
                tier=tier,
                status=tier_actions_service.brand_images_status(
                    [b for b in tier_rows if (b.run_number or 0) == newest]
                ),
                runs=_runs(project.id, tier, tier_rows, tier_selections, run_costs),
                selections=_selections(tier_selections),
            )
        )

    costs = admin_project_images_service.image_costs(db, project.id)
    return AdminProjectImagesResponse(
        project_id=str(project.id),
        kind=getattr(project, "kind", None) or "redesign",
        brief=(
            AdminProjectBrief(
                draft_id=str(draft.id),
                answers=dict(draft.answers or {}),
                created_at=draft.created_at,
                updated_at=draft.updated_at,
            )
            if draft is not None
            else None
        ),
        tiers=tiers,
        image_costs=[AdminImageCost(purpose=c.purpose, cost_usd=c.cost_usd, call_count=c.call_count) for c in costs],
        image_cost_total_usd=sum(c.cost_usd for c in costs),
    )


@router.get("/projects/{project_id}/tiers/{tier}/brand-images/{candidate_id}")
def serve_project_image(project_id: str, tier: str, candidate_id: str, db: Session = Depends(get_db)) -> FileResponse:
    """One passed candidate image of any tier of the project, for the admin
    page (fetched as a blob). Same lookup and path checks as the owner
    route; no purchase check (admins review every run)."""
    project = _fetch_project(db, project_id)
    root = Path(get_settings().storage_root) / "projects" / str(project.id)
    try:
        _, path = brand_images_service.candidate_file(
            root, brand_images_service.tier_batches(db, project.id, tier), candidate_id, tier=tier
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
