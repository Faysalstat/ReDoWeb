"""Phase 2 wizard drafts (PRD §5.2): create/resume, answer merging, image
selection, and the on-disk layout under {storage_root}/drafts/{draft_id}/.

Layout (every path is built here from the draft UUID and a role enum, never
from client input):
- candidates/...            AI candidates, written by the T3.4 queue task.
                            image_batches.candidates holds
                            [{id, path, qc, passed}] with `path` relative to
                            the draft folder (e.g. "candidates/logo-<batch>-1.png").
- uploads/brand-{role}.{ext} the user's own upload, re-encoded by
                            brand_assets_service.process_image_bytes.
`selected_logo` / `selected_hero` hold one of those draft-relative paths.

Expiry: an unsubmitted draft past `expires_at` is dead. Every route except
POST /drafts answers 410 for it. POST /drafts (create-or-resume) can't make
a second active draft (partial unique index), so it **resets** the expired
one in place: answers and selections are cleared, its folder is deleted
(the T9.2 cleanup would delete it anyway), and `expires_at` restarts.
`created_at` is also moved to the reset time: on a draft it means **the
start of the current draft lifecycle**, not the row's first insert. The
draft response, select and image serving only consider batches created at
or after it (`draft_batches`), so pre-reset batches, whose files are gone,
are hidden. Those rows are kept for audit. Since R2, image runs are
post-purchase and per project/tier (image_credit_service); draft batches
are never charged or counted for credits.
`expires_at` is set at creation/reset only; saving answers does not extend it.
"""

import logging
import re
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..ai.brief_blueprint import build_brief_text
from ..config import get_settings
from ..models import ImageBatch, ProjectDraft
from ..schemas.draft import ANSWER_MODELS, NewSiteAnswers
from . import brand_assets_service, cost_settings_service

logger = logging.getLogger(__name__)

DRAFTS_DIR = "drafts"
CANDIDATES_DIR = "candidates"
UPLOADS_DIR = "uploads"
ROLES = ("logo", "hero")
IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_UPLOAD_ID_PREFIX = "upload-"


class DraftNotFoundError(LookupError):
    pass


class DraftExpiredError(Exception):
    pass


class DraftReadOnlyError(Exception):
    pass


class DraftAnswersError(ValueError):
    def __init__(self, errors: list):
        super().__init__("invalid answers")
        self.errors = errors


class CandidateNotFoundError(LookupError):
    pass


# --- time / state ---------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    # SQLite hands back naive datetimes for DateTime(timezone=True).
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def is_expired(draft: ProjectDraft, now: datetime) -> bool:
    return draft.submitted_project_id is None and _aware(draft.expires_at) <= now


def _new_expiry(db: Session, now: datetime) -> datetime:
    return now + timedelta(days=cost_settings_service.get_draft_expiry_days(db=db))


# --- paths -----------------------------------------------------------------


def draft_root(draft_id: uuid.UUID) -> Path:
    return Path(get_settings().storage_root) / DRAFTS_DIR / str(uuid.UUID(str(draft_id)))


def resolve_in_draft(draft_id: uuid.UUID, relative: str, *, subdir: str | None = None) -> Path:
    """Resolves a draft-relative path and checks it stays inside the draft
    folder (and inside `subdir` when given). Raises CandidateNotFoundError."""
    if not relative or "\\" in relative or relative.startswith("/") or ":" in relative:
        raise CandidateNotFoundError("bad path")
    root = draft_root(draft_id).resolve()
    base = (root / subdir).resolve() if subdir else root
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(base) or candidate == base:
        raise CandidateNotFoundError("path escapes the draft folder")
    if candidate.suffix.lower() not in IMAGE_SUFFIXES:
        raise CandidateNotFoundError("not an image path")
    return candidate


def valid_candidate_id(candidate_id: str) -> bool:
    return bool(_CANDIDATE_ID_RE.match(candidate_id or ""))


def upload_id(role: str) -> str:
    return f"{_UPLOAD_ID_PREFIX}{role}"


def find_upload(draft_id: uuid.UUID, role: str) -> str | None:
    """Draft-relative path of the user's upload for `role`, or None."""
    folder = draft_root(draft_id) / UPLOADS_DIR
    for ext in ("png", "jpg", "webp"):
        if (folder / f"brand-{role}.{ext}").is_file():
            return f"{UPLOADS_DIR}/brand-{role}.{ext}"
    return None


# --- loading ---------------------------------------------------------------


def get_owned_draft(db: Session, draft_id: uuid.UUID, user_id: uuid.UUID, *, now: datetime | None = None,
                    for_write: bool = False) -> ProjectDraft:
    """The user's draft or DraftNotFoundError (same for "missing" and "not
    yours"). Raises DraftExpiredError for an expired one and, with
    `for_write`, DraftReadOnlyError for a submitted one."""
    draft = db.get(ProjectDraft, draft_id)
    if draft is None or draft.user_id != user_id:
        raise DraftNotFoundError(str(draft_id))
    if for_write and draft.submitted_project_id is not None:
        raise DraftReadOnlyError(str(draft_id))
    if is_expired(draft, now or utcnow()):
        raise DraftExpiredError(str(draft_id))
    return draft


def in_current_lifecycle(draft: ProjectDraft, batch: ImageBatch) -> bool:
    """Batch created at/after the draft's lifecycle start (module docstring).
    Compared in Python so naive (SQLite) and aware timestamps both work."""
    if draft.created_at is None or batch.created_at is None:
        return True
    return _aware(batch.created_at) >= _aware(draft.created_at)


def draft_batches(db: Session, draft: ProjectDraft) -> list[ImageBatch]:
    """This draft's batches from the current lifecycle only."""
    rows = (
        db.query(ImageBatch)
        .filter(ImageBatch.draft_id == draft.id)
        .order_by(ImageBatch.created_at, ImageBatch.id)
        .all()
    )
    return [batch for batch in rows if in_current_lifecycle(draft, batch)]


def passed_candidates(batch: ImageBatch) -> list[dict]:
    return [c for c in (batch.candidates or []) if isinstance(c, dict) and c.get("passed") is True]


def find_candidate(batches: list[ImageBatch], candidate_id: str, *, role: str | None = None) -> dict:
    """The passed candidate `candidate_id` from a succeeded batch in
    `batches` (all of one draft), optionally of one role. Raises
    CandidateNotFoundError, also for ids from other drafts, wrong roles,
    unfinished batches and candidates that failed QC."""
    if not valid_candidate_id(candidate_id):
        raise CandidateNotFoundError(candidate_id)
    for batch in batches:
        if batch.status != "succeeded" or (role is not None and batch.role != role):
            continue
        for candidate in passed_candidates(batch):
            if candidate.get("id") == candidate_id and isinstance(candidate.get("path"), str):
                return {**candidate, "role": batch.role}
    raise CandidateNotFoundError(candidate_id)


# --- create / resume -------------------------------------------------------


def _active_draft(db: Session, user_id: uuid.UUID, kind: str) -> ProjectDraft | None:
    return (
        db.query(ProjectDraft)
        .filter(
            ProjectDraft.user_id == user_id,
            ProjectDraft.kind == kind,
            ProjectDraft.submitted_project_id.is_(None),
        )
        .first()
    )


def _log(event: str, draft: ProjectDraft, **fields) -> None:
    logger.info(
        event.replace("brief.", "").replace("_", " "),
        extra={"event": event, "user_id": str(draft.user_id), "draft_id": str(draft.id), "kind": draft.kind, **fields},
    )


def create_or_resume(db: Session, user_id: uuid.UUID, kind: str, *, now: datetime | None = None) -> ProjectDraft:
    """Returns the user's active draft of `kind`, creating it if needed and
    resetting it if expired (module docstring). Commits."""
    now = now or utcnow()
    draft = _active_draft(db, user_id, kind)
    if draft is None:
        draft = ProjectDraft(id=uuid.uuid4(), user_id=user_id, kind=kind, answers={}, expires_at=_new_expiry(db, now))
        db.add(draft)
        try:
            db.commit()
        except IntegrityError:
            # A concurrent request created it first (partial unique index).
            db.rollback()
            draft = _active_draft(db, user_id, kind)
            if draft is None:
                raise
            _log("brief.draft_resumed", draft)
            return draft
        _log("brief.draft_created", draft)
        return draft

    if is_expired(draft, now):
        shutil.rmtree(draft_root(draft.id), ignore_errors=True)
        draft.answers = {}
        draft.selected_logo = None
        draft.selected_hero = None
        draft.expires_at = _new_expiry(db, now)
        # Start of the new lifecycle. Floored to the second because some
        # backends stamp server-default created_at at second precision; a
        # new batch in the same second must not be hidden.
        draft.created_at = now.replace(microsecond=0)
        db.commit()
        _log("brief.draft_reset", draft)
        return draft

    _log("brief.draft_resumed", draft)
    return draft


# --- answers ---------------------------------------------------------------


def merge_answers(kind: str, current: dict, partial: dict) -> dict:
    """Shallow merge per top-level key. Only the keys in `partial` are
    validated (one wizard step at a time); a key set to null is removed.
    Raises DraftAnswersError with pydantic's error list."""
    model = ANSWER_MODELS[kind]
    try:
        validated = model.model_validate(partial)
    except ValidationError as exc:
        raise DraftAnswersError(exc.errors(include_url=False, include_context=False)) from exc
    cleaned = validated.model_dump(mode="json", include=set(partial.keys()))
    merged = dict(current or {})
    for key, value in cleaned.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def update_answers(db: Session, draft: ProjectDraft, partial: dict) -> ProjectDraft:
    # A new dict (not in-place) so the JSON column is flagged dirty.
    draft.answers = merge_answers(draft.kind, draft.answers or {}, partial)
    db.commit()
    _log("brief.draft_updated", draft, keys=sorted(partial.keys()))
    return draft


def missing_fields(draft: ProjectDraft) -> list[str]:
    if draft.kind != "new":
        return []
    model = ANSWER_MODELS["new"]
    try:
        answers = model.model_validate(draft.answers or {})
    except ValidationError:
        return ["answers"]
    return answers.missing_fields()


# --- selection -------------------------------------------------------------


def _set_selected(draft: ProjectDraft, role: str, path: str | None) -> None:
    if role == "logo":
        draft.selected_logo = path
    else:
        draft.selected_hero = path


def select_candidate(db: Session, draft: ProjectDraft, role: str, candidate_id: str) -> ProjectDraft:
    """Selects a passed candidate of this draft and role, or the user's own
    upload for the role (`upload-{role}`). Raises CandidateNotFoundError."""
    if candidate_id == upload_id(role):
        path = find_upload(draft.id, role)
        if path is None:
            raise CandidateNotFoundError(candidate_id)
    else:
        candidate = find_candidate(draft_batches(db, draft), candidate_id, role=role)
        path = candidate["path"]
        if not resolve_in_draft(draft.id, path, subdir=CANDIDATES_DIR).is_file():
            raise CandidateNotFoundError(candidate_id)
    _set_selected(draft, role, path)
    db.commit()
    _log("brief.draft_image_selected", draft, role=role, candidate_id=candidate_id)
    return draft


def save_upload(db: Session, draft: ProjectDraft, image: brand_assets_service.ProcessedImage) -> ProjectDraft:
    """Writes an already re-encoded upload to uploads/brand-{role}.{ext}
    (server-built name) and selects it."""
    if image.role not in ROLES:
        raise ValueError(f"Unknown role {image.role!r}")
    folder = draft_root(draft.id) / UPLOADS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob(f"brand-{image.role}.*"):
        old.unlink()
    relative = f"{UPLOADS_DIR}/brand-{image.role}.{image.ext}"
    resolve_in_draft(draft.id, relative, subdir=UPLOADS_DIR).write_bytes(image.data)
    _set_selected(draft, image.role, relative)
    db.commit()
    _log("brief.draft_image_uploaded", draft, role=image.role, bytes=len(image.data))
    return draft


def clear_selection(db: Session, draft: ProjectDraft, role: str) -> ProjectDraft:
    """Clears the selection for `role` ("Create with AI after I buy") and
    deletes the user's own upload for the role, so `upload-{role}` can't be
    re-selected or served afterwards and the removed image is not kept.
    AI candidates stay on disk (the expiry cleanup removes them). Idempotent:
    an empty selection with no upload changes nothing."""
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}")
    current = draft.selected_logo if role == "logo" else draft.selected_hero
    folder = draft_root(draft.id) / UPLOADS_DIR
    removed_files = 0
    if folder.is_dir():
        for old in folder.glob(f"brand-{role}.*"):
            old.unlink(missing_ok=True)
            removed_files += 1
    if current is None and removed_files == 0:
        return draft
    _set_selected(draft, role, None)
    db.commit()
    _log("brief.draft_image_cleared", draft, role=role, removed_upload=removed_files > 0)
    return draft


def resolve_image(db: Session, draft: ProjectDraft, candidate_id: str) -> Path:
    """File for GET /drafts/{id}/images/{candidate_id}: an upload
    (`upload-logo` / `upload-hero`) or a passed candidate of this draft.
    Raises CandidateNotFoundError."""
    for role in ROLES:
        if candidate_id == upload_id(role):
            relative = find_upload(draft.id, role)
            if relative is None:
                raise CandidateNotFoundError(candidate_id)
            return resolve_in_draft(draft.id, relative, subdir=UPLOADS_DIR)
    candidate = find_candidate(draft_batches(db, draft), candidate_id)
    path = resolve_in_draft(draft.id, candidate["path"], subdir=CANDIDATES_DIR)
    if not path.is_file():
        raise CandidateNotFoundError(candidate_id)
    return path


# --- hand-off to the project ---------------------------------------------------


def load_project_draft(db: Session, project) -> ProjectDraft:
    """The project's wizard draft, checked to be a "new" draft of the same
    user. Raises LookupError when there isn't one. Shared by the brief
    stage, the full-site build, image runs and the admin project page."""
    draft = db.get(ProjectDraft, project.brand_draft_id) if project.brand_draft_id else None
    if draft is None:
        draft = db.query(ProjectDraft).filter(ProjectDraft.submitted_project_id == project.id).first()
    if draft is None or draft.user_id != project.user_id or draft.kind != "new":
        raise LookupError(f"no new-site draft for project {project.id}")
    return draft


def draft_answers(draft) -> NewSiteAnswers:
    """The draft's wizard answers, validated. Raises ValueError (pydantic
    ValidationError) on answers that don't validate."""
    return NewSiteAnswers.model_validate(draft.answers or {})


def project_brief_text(db: Session, project) -> str:
    """The brief text built from the project's wizard answers (the same text
    the brief stage reviews with). Raises LookupError (no draft) or
    ValueError (answers don't validate)."""
    return build_brief_text(draft_answers(load_project_draft(db, project)))


def copy_selection_to_project(draft: ProjectDraft, project_root: Path) -> dict[str, str | None]:
    """Copies the draft's selected logo/hero into the project's
    brand_assets/brand-{role}.{ext} (server-built names, through
    brand_assets_service.process_image_bytes + save) and returns
    {role: project-root-relative path or None}.

    Idempotent and never raises for a missing image: no selection ("create
    with AI after I buy", R2) or a file that's gone keeps whatever
    brand_assets/ already holds for the role (the submit route may have
    copied it first) and otherwise leaves the role empty, so the generator
    falls back to the wordmark / gradient. A selected path is resolved and
    must stay inside the draft's uploads/ or candidates/ folder."""
    settings = get_settings()
    result: dict[str, str | None] = {}
    for role in ROLES:
        relative = draft.selected_logo if role == "logo" else draft.selected_hero
        if relative:
            subdir = UPLOADS_DIR if relative.startswith(f"{UPLOADS_DIR}/") else CANDIDATES_DIR
            try:
                source = resolve_in_draft(draft.id, relative, subdir=subdir)
                data = source.read_bytes()
                max_side = settings.brand_logo_max_side_px if role == "logo" else settings.brand_hero_max_side_px
                image = brand_assets_service.process_image_bytes(
                    data, role, max_bytes=settings.brand_asset_max_bytes, max_side=max_side
                )
                brand_assets_service.save(project_root, image)
            except (CandidateNotFoundError, OSError, brand_assets_service.BrandAssetError) as exc:
                logger.warning(
                    "draft %s: selected %s could not be copied (%s); continuing without it",
                    draft.id,
                    role,
                    type(exc).__name__,
                    extra={
                        "event": "brief.brand_asset_missing",
                        "draft_id": str(draft.id),
                        "role": role,
                        "reason": type(exc).__name__,
                    },
                )
        result[role] = brand_assets_service.find(project_root, role)
    return result


def selected_id(draft: ProjectDraft, batches: list[ImageBatch], role: str) -> str | None:
    """candidate_id of the current selection for `role` (for the image URL)."""
    path = draft.selected_logo if role == "logo" else draft.selected_hero
    if not path:
        return None
    if path.startswith(f"{UPLOADS_DIR}/"):
        return upload_id(role)
    for batch in batches:
        for candidate in passed_candidates(batch):
            if candidate.get("path") == path:
                return candidate.get("id")
    return None
