"""DB side of switching a purchased tier's logo (PRD-phase2 R2
FR-P2-49/50/55; routers/brand_images.py). File edits are
brand_swap_service's; this module finds candidates from image_batches rows
(never from a client path), keeps the brand_image_selections row and takes
the locks in the documented order: brand_swap_service.tier_lock first, then
the selection row. The caller commits (or rolls back) right after select(),
which releases both.

Candidate ids are looked up within one (project, tier): a passed candidate
of a succeeded row. If an id repeats across runs the newest run wins.

AI hero generation was removed (T11.1, 2026-12-06): runs make the logo (+
section images for new sites) only. Older `image_batches` /
`brand_image_selections` rows with role "hero" stay in the DB and are
ignored by the owner routes (run_batches) and the re-apply hook.
"""

import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from ..ai.site_generator import NEW_SITE_SECTION_SLOTS
from ..models import BrandImageSelection, ImageBatch, Project
from ..models.brand_image_selection import LOGO_THEME_AUTO, LOGO_THEMES
from . import brand_swap_service, cost_settings_service, tier_actions_service
from .brand_swap_service import CANDIDATES_DIR, SWAP_ROLES, BrandSwapError
from .draft_service import valid_candidate_id
from .new_site_zip import is_new_site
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


# The roles a run can have. A legacy "hero" row (before T11.1) is not one.
RUN_ROLES = ("logo", "section")


def run_roles(db: Session, kind: str | None) -> list[str]:
    """The image_batches roles of one run (FR-P2-47): the logo, plus
    sections for new sites."""
    return ["logo"] + (["section"] if section_count(db, kind) > 0 else [])


def tier_batches(db: Session, project_id: uuid.UUID, tier: str) -> list[ImageBatch]:
    """Every image_batches row of (project, tier), oldest run first (the
    admin view keeps legacy hero rows as history)."""
    rows = db.query(ImageBatch).filter(ImageBatch.project_id == project_id, ImageBatch.tier == tier).all()
    return sorted(rows, key=lambda r: (r.run_number or 0, r.created_at or datetime.min, str(r.id)))


def run_batches(db: Session, project_id: uuid.UUID, tier: str) -> list[ImageBatch]:
    """tier_batches without legacy hero rows: what the owner routes show,
    serve and apply."""
    return [row for row in tier_batches(db, project_id, tier) if row.role in RUN_ROLES]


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
        batch, path = candidate_file(project_root, run_batches(db, project.id, tier), candidate_id, tier=tier, role=role)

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


# GET brand-images' logo_display context, per (project root, tier):
# (stats signature, (show_name_default, auto theme)). In-process, bounded.
_DISPLAY_CACHE: "OrderedDict[tuple[str, str], tuple[tuple, tuple[bool, str]]]" = OrderedDict()
_DISPLAY_CACHE_LOCK = threading.Lock()
_DISPLAY_CACHE_MAX = 256


def _display_signature(project_root: Path, tier: str, row: BrandImageSelection | None) -> tuple:
    """What logo_context reads, as stats only (no file contents): the tier's
    html/css, metadata.json, blueprint.json, brand_assets/, and the row's
    stored originals and version (bumped by every apply)."""
    root = Path(project_root)
    files: list[Path] = [root / "metadata.json", root / "blueprint" / "blueprint.json"]
    site = root / "generated" / tier
    if site.is_dir():
        files += [p for p in site.rglob("*") if p.suffix.lower() in (".html", ".css")]
    if (root / "brand_assets").is_dir():
        files += list((root / "brand_assets").iterdir())
    stats = []
    for p in sorted(files):
        try:
            st = p.stat()
        except OSError:
            continue
        stats.append((str(p), st.st_mtime_ns, st.st_size))
    row_state = (row.original_ref, repr(row.details), row.version) if row is not None else None
    return tuple(stats), row_state


def _display_context(project_root: Path, tier: str, row: BrandImageSelection | None) -> tuple[bool, str]:
    """(show_name_default, auto theme) from the pages (logo_context)."""
    try:
        context = brand_swap_service.logo_context(project_root, tier, row)
    except (BrandSwapError, OSError, ValueError):
        return False, "light"
    return context.show_name_default, context.theme


def logo_display_state(
    project_root: Path, tier: str, row: BrandImageSelection | None, *, run_active: bool = False
) -> dict:
    """GET brand-images' additive `logo_display`: the saved prefs plus what
    null / auto resolve to now (brand_swap_service.logo_context).

    The poll runs every few seconds, so (T10.7b) the parsed context is
    cached in-process by file stats + the row's stored originals, and while
    an image run is active (`run_active`) no page is read at all: the
    tier's last known context, or the no-page defaults (a new site's name
    on, light) when there is none."""
    key = (str(Path(project_root)), tier)
    if run_active:
        with _DISPLAY_CACHE_LOCK:
            cached = _DISPLAY_CACHE.get(key)
        context = cached[1] if cached is not None else (is_new_site(Path(project_root)), "light")
    else:
        signature = _display_signature(project_root, tier, row)
        with _DISPLAY_CACHE_LOCK:
            cached = _DISPLAY_CACHE.get(key)
        if cached is not None and cached[0] == signature:
            context = cached[1]
        else:
            context = _display_context(project_root, tier, row)
            with _DISPLAY_CACHE_LOCK:
                _DISPLAY_CACHE[key] = (signature, context)
                _DISPLAY_CACHE.move_to_end(key)
                while len(_DISPLAY_CACHE) > _DISPLAY_CACHE_MAX:
                    _DISPLAY_CACHE.popitem(last=False)
    show = row.logo_show_name if row is not None else None
    theme = (row.logo_theme if row is not None else None) or LOGO_THEME_AUTO
    default, auto = context
    resolved = theme if theme != LOGO_THEME_AUTO else auto
    return {"show_name": show, "show_name_default": default, "theme": theme, "theme_resolved": resolved}


@dataclass(frozen=True)
class AppliedLogo:
    """The tier's applied logo candidate: its file (the symbol PNG or the
    image engine's logo) and its kit files by `variants` key, each resolved
    inside brand_candidates/{tier}/ (brand_swap_service.candidate_kit_files)."""

    path: Path
    variants: dict[str, Path] = field(default_factory=dict)


def applied_logo(db: Session, project_root: Path, project_id: uuid.UUID, tier: str) -> AppliedLogo | None:
    """The tier's applied logo candidate with its kit, for the ZIP's brand/
    folder (FR-P2-49: the ZIP follows the choice; T10.7b: the kit). Without
    a brand_candidates/{tier}/ folder nothing can be applied, so it returns
    None before any DB call (every project without an image run)."""
    if not (Path(project_root) / CANDIDATES_DIR / tier).is_dir():
        return None
    row = tier_selections(db, project_id, tier).get("logo")
    if row is None or row.candidate_id is None or row.batch_id is None:
        return None
    batch = db.get(ImageBatch, row.batch_id)
    try:
        path = brand_swap_service.resolve_candidate_path(
            Path(project_root), batch, row.candidate_id, tier=tier, role="logo"
        )
    except BrandSwapError:
        return None
    variants = brand_swap_service.candidate_kit_files(
        Path(project_root), tier, brand_swap_service.candidate_variants(batch, row.candidate_id)
    )
    return AppliedLogo(path=path, variants=variants)


def applied_logo_file(db: Session, project_root: Path, project_id: uuid.UUID, tier: str) -> Path | None:
    """The applied logo candidate's file only (see applied_logo)."""
    logo = applied_logo(db, project_root, project_id, tier)
    return logo.path if logo is not None else None
