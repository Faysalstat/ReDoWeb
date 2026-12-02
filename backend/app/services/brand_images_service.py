"""DB side of switching a purchased tier's logo / hero (PRD-phase2 R2
FR-P2-49/50/55; routers/brand_images.py). File edits are
brand_swap_service's; this module finds candidates from image_batches rows
(never from a client path), keeps the brand_image_selections row and takes
the locks in the documented order: brand_swap_service.tier_lock first, then
the selection row. The caller commits (or rolls back) right after select(),
which releases both.

Candidate ids are looked up within one (project, tier): a passed candidate
of a succeeded row. If an id repeats across runs the newest run wins.
"""

import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from ..ai.site_generator import NEW_SITE_SECTION_SLOTS
from ..models import BrandImageSelection, ImageBatch, Project
from ..models.brand_image_selection import LOGO_THEME_AUTO, LOGO_THEMES
from . import brand_swap_service, cost_settings_service, tier_actions_service
from .brand_swap_service import CANDIDATES_DIR, SWAP_ROLES, BrandSwapError
from .draft_service import valid_candidate_id
from .project_deletion_service import is_project_busy
from .storage_cleanup_service import has_recent_running_job


class CandidateNotFoundError(LookupError):
    """No servable / applicable candidate with that id for this tier."""


class SwitchBlockedError(Exception):
    """A build may still be writing this tier's output (409)."""


def section_count(db: Session, kind: str | None) -> int:
    """Section images per run: new sites only, `section_image_count`
    capped at the generator's slot count (there is nowhere to put more)."""
    if kind != "new":
        return 0
    return min(cost_settings_service.get_section_image_count(db=db), NEW_SITE_SECTION_SLOTS)


def run_roles(db: Session, kind: str | None) -> list[str]:
    """The image_batches roles of one run (FR-P2-47). No hero row while
    `hero_generation_enabled` is off (FR-P2-59, the default): logo only,
    plus sections for new sites."""
    hero = ["hero"] if cost_settings_service.get_hero_generation_enabled(db=db) else []
    return ["logo", *hero] + (["section"] if section_count(db, kind) > 0 else [])


def tier_batches(db: Session, project_id: uuid.UUID, tier: str) -> list[ImageBatch]:
    """Every image_batches row of (project, tier), oldest run first."""
    rows = db.query(ImageBatch).filter(ImageBatch.project_id == project_id, ImageBatch.tier == tier).all()
    return sorted(rows, key=lambda r: (r.run_number or 0, r.created_at or datetime.min, str(r.id)))


def tier_selections(db: Session, project_id: uuid.UUID, tier: str) -> dict[str, BrandImageSelection]:
    rows = (
        db.query(BrandImageSelection)
        .filter(BrandImageSelection.project_id == project_id, BrandImageSelection.tier == tier)
        .all()
    )
    return {row.role: row for row in rows}


def preview_version(selections) -> int:
    """The preview's ?v= token: every switch bumps one row's version and
    versions never go down, so the sum grows on every switch of the tier."""
    return sum(row.version or 0 for row in selections)


def servable(batch: ImageBatch, candidate: dict) -> bool:
    return (
        batch.status == "succeeded"
        and isinstance(candidate, dict)
        and candidate.get("passed") is True
        and isinstance(candidate.get("id"), str)
        and valid_candidate_id(candidate["id"])
        and isinstance(candidate.get("path"), str)
    )


def candidate_file(
    project_root: Path, batches: list[ImageBatch], candidate_id: str, *, tier: str, role: str | None = None
) -> tuple[ImageBatch, Path]:
    """(row, file) of a passed candidate; the path comes from the row and
    brand_swap_service.resolve_candidate_path keeps it inside
    brand_candidates/{tier}/. Raises CandidateNotFoundError."""
    if not valid_candidate_id(candidate_id):
        raise CandidateNotFoundError(candidate_id)
    for batch in reversed(batches):
        if batch.tier != tier or (role is not None and batch.role != role):
            continue
        for candidate in batch.candidates or []:
            if servable(batch, candidate) and candidate["id"] == candidate_id:
                try:
                    path = brand_swap_service.resolve_candidate_path(
                        project_root, batch, candidate_id, tier=tier, role=batch.role
                    )
                except BrandSwapError:
                    raise CandidateNotFoundError(candidate_id) from None
                return batch, path
    raise CandidateNotFoundError(candidate_id)


def switch_blocked(db: Session, project: Project, tier: str, now: datetime) -> bool:
    """FR-P2-50: no switch while a full-site or SEO job of the tier is
    running, or while the project is busy (the admin-delete rule)."""
    for scope in ("full_site", "seo"):
        job = tier_actions_service.latest_job(db, project.id, tier, scope)
        if tier_actions_service.action_status(job) == "running":
            return True
    updated_at = project.updated_at or now
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return is_project_busy(project.status, updated_at, has_recent_running_job(db, project.id, now), now)


def select(
    db: Session,
    project: Project,
    tier: str,
    role: str,
    candidate_id: str | None,
    project_root: Path,
    *,
    now: datetime | None = None,
) -> BrandImageSelection | None:
    """Applies a candidate (or Original when `candidate_id` is None) to the
    tier's output. Takes tier_lock before anything else, then the selection
    row lock. Raises SwitchBlockedError, CandidateNotFoundError or
    BrandSwapError. Returns the changed selection row. Going back to
    Original when nothing is applied is a no-op (returns None, writes
    nothing). Caller commits."""
    if role not in SWAP_ROLES:
        raise BrandSwapError("Invalid role.")
    now = now or datetime.now(timezone.utc)
    brand_swap_service.tier_lock(db, project.id, tier)
    if switch_blocked(db, project, tier, now):
        raise SwitchBlockedError(f"Tier {tier!r} of project {project.id} is being built")

    batch = path = None
    if candidate_id is not None:
        batch, path = candidate_file(project_root, tier_batches(db, project.id, tier), candidate_id, tier=tier, role=role)

    row = (
        db.query(BrandImageSelection)
        .filter(
            BrandImageSelection.project_id == project.id,
            BrandImageSelection.tier == tier,
            BrandImageSelection.role == role,
        )
        .with_for_update()
        .populate_existing()
        .one_or_none()
    )
    if candidate_id is None and (row is None or row.candidate_id is None):
        return None
    if row is None:
        row = BrandImageSelection(project_id=project.id, tier=tier, role=role, version=0)
        db.add(row)

    if candidate_id is None:
        brand_swap_service.restore_original(project_root, row)
    else:
        brand_swap_service.apply_selection(
            project_root, row, path, brand_swap_service.candidate_variants(batch, candidate_id)
        )
        row.batch_id = batch.id
        row.candidate_id = candidate_id
    db.flush()
    return row


def set_logo_display(
    db: Session,
    project: Project,
    tier: str,
    show_name: bool | None,
    theme: str,
    project_root: Path,
    *,
    now: datetime | None = None,
) -> BrandImageSelection:
    """Saves the logo display prefs (T10.7, FR-P2-67) and re-applies the
    current logo with them (free). Same locks and 409 rule as select();
    creates the logo selection row when there is none yet. Bumps the row's
    version (the preview's ?v=) even when no logo is applied. Raises
    ValueError (bad theme), SwitchBlockedError, CandidateNotFoundError or
    BrandSwapError. Caller commits."""
    if theme not in LOGO_THEMES or not (show_name is None or isinstance(show_name, bool)):
        raise ValueError("Invalid logo display.")
    now = now or datetime.now(timezone.utc)
    brand_swap_service.tier_lock(db, project.id, tier)
    if switch_blocked(db, project, tier, now):
        raise SwitchBlockedError(f"Tier {tier!r} of project {project.id} is being built")
    row = (
        db.query(BrandImageSelection)
        .filter(
            BrandImageSelection.project_id == project.id,
            BrandImageSelection.tier == tier,
            BrandImageSelection.role == "logo",
        )
        .with_for_update()
        .populate_existing()
        .one_or_none()
    )
    if row is None:
        row = BrandImageSelection(project_id=project.id, tier=tier, role="logo", version=0)
        db.add(row)
    row.logo_show_name, row.logo_theme = show_name, theme
    if row.candidate_id is not None:
        batch, path = candidate_file(
            project_root, tier_batches(db, project.id, tier), row.candidate_id, tier=tier, role="logo"
        )
        brand_swap_service.apply_selection(
            project_root, row, path, brand_swap_service.candidate_variants(batch, row.candidate_id)
        )
    else:
        row.version = (row.version or 0) + 1
    db.flush()
    return row


def logo_display_state(project_root: Path, tier: str, row: BrandImageSelection | None) -> dict:
    """GET brand-images' additive `logo_display`: the saved prefs plus what
    null / auto resolve to now (brand_swap_service.logo_context)."""
    try:
        context = brand_swap_service.logo_context(project_root, tier, row)
    except (BrandSwapError, OSError, ValueError):
        context = None
    show = row.logo_show_name if row is not None else None
    theme = (row.logo_theme if row is not None else None) or LOGO_THEME_AUTO
    default = context.show_name_default if context else False
    resolved = theme if theme != LOGO_THEME_AUTO else (context.theme if context else "light")
    return {"show_name": show, "show_name_default": default, "theme": theme, "theme_resolved": resolved}


def applied_logo_file(db: Session, project_root: Path, project_id: uuid.UUID, tier: str) -> Path | None:
    """The tier's applied logo candidate file, for the new-site ZIP's brand/
    folder (FR-P2-49: the ZIP follows the choice). Without a
    brand_candidates/{tier}/ folder nothing can be applied, so it returns
    None before any DB call (every redesign without an image run)."""
    if not (Path(project_root) / CANDIDATES_DIR / tier).is_dir():
        return None
    row = tier_selections(db, project_id, tier).get("logo")
    if row is None or row.candidate_id is None or row.batch_id is None:
        return None
    try:
        return brand_swap_service.resolve_candidate_path(
            Path(project_root), db.get(ImageBatch, row.batch_id), row.candidate_id, tier=tier, role="logo"
        )
    except BrandSwapError:
        return None
