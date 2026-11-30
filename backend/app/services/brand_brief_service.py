"""The per-project logo brief (PRD-phase2 R3 FR-P2-56, T10.2): the exact
brand name the code adds to the logo lockup, and the user's logo idea.

Nothing saved yet -> the brief is pre-filled from the project's reviewed
blueprint (`meta.site_name`; for a new site the wizard's business name wins)
and a short logo-idea suggestion built deterministically from the wizard's
industry and the top services. No AI call, and nothing is invented: the
suggestion only reuses words that are already in the blueprint / answers.

Text goes through `image_agent.sanitize_text` (control characters and
newlines -> spaces, double quotes/backticks -> single quotes, whitespace
collapsed). Moderation runs later, at generation time (T10.4), not here.
"""

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..ai import brief_industries
from ..ai.image_agent import sanitize_text
from ..config import get_settings
from ..models import BrandBrief, Project
from ..models.brand_brief import BRAND_NAME_MAX_LENGTH
from . import draft_service

logger = logging.getLogger(__name__)

LOGO_IDEA_MAX_LENGTH = 300
# Generous ceiling for the cleaning step only; the real caps are checked on
# the cleaned text so a too-long value is refused, never silently cut.
_CLEAN_CEILING = 10_000
_SUGGESTED_SERVICES = 2
_SERVICE_CHARS = 60


@dataclass(frozen=True)
class LogoBriefState:
    brand_name: str
    logo_idea: str | None
    saved: bool
    suggested_brand_name: str
    suggested_logo_idea: str | None


def clean_text(value: Any) -> str:
    """The sanitising rules of the image prompts, without the length cut."""
    return sanitize_text(value, _CLEAN_CEILING)


def clean_brand_name(value: Any) -> str:
    """Cleaned brand name; ValueError when empty or over 80 characters."""
    text = clean_text(value)
    if not text:
        raise ValueError("Brand name can't be empty")
    if len(text) > BRAND_NAME_MAX_LENGTH:
        raise ValueError(f"Brand name must be at most {BRAND_NAME_MAX_LENGTH} characters")
    return text


def clean_logo_idea(value: Any) -> str | None:
    """Cleaned logo idea (empty -> None); ValueError over 300 characters."""
    text = clean_text(value)
    if len(text) > LOGO_IDEA_MAX_LENGTH:
        raise ValueError(f"Logo idea must be at most {LOGO_IDEA_MAX_LENGTH} characters")
    return text or None


# --- pre-fill --------------------------------------------------------------------


def _blueprint(project: Project) -> dict:
    """The reviewed blueprint.json as a plain dict; {} when missing or
    unreadable (the suggestion is then just emptier)."""
    path = Path(get_settings().storage_root) / "projects" / str(project.id) / "blueprint" / "blueprint.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _answers(db: Session, project: Project):
    if getattr(project, "kind", None) != "new":
        return None
    try:
        return draft_service.draft_answers(draft_service.load_project_draft(db, project))
    except (LookupError, ValueError):
        return None


def _blueprint_services(blueprint: dict) -> list[Any]:
    titles: list[Any] = []
    pages = blueprint.get("pages")
    for page in pages if isinstance(pages, list) else []:
        sections = page.get("sections") if isinstance(page, dict) else None
        items = sections.get("services_features") if isinstance(sections, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict):
                titles.append(item.get("title"))
    return titles


def suggest(blueprint: dict, answers: Any = None) -> tuple[str, str | None]:
    """(suggested brand name, suggested logo idea) -- pure, deterministic.
    The wizard's business name / industry / services win where present;
    the blueprint fills the rest."""
    meta = blueprint.get("meta") if isinstance(blueprint.get("meta"), dict) else {}
    name = clean_text(getattr(answers, "business_name", None) or meta.get("site_name"))[:BRAND_NAME_MAX_LENGTH].rstrip()

    industry_key = getattr(answers, "industry", None)
    industry = brief_industries.label_for(industry_key) if industry_key and industry_key != "other" else None
    industry = clean_text(industry).lower()

    titles = [s.title for s in (getattr(answers, "services", None) or [])] + _blueprint_services(blueprint)
    services: list[str] = []
    for title in titles:
        text = sanitize_text(title, _SERVICE_CHARS)
        if text and text.lower() not in (s.lower() for s in services):
            services.append(text)
        if len(services) >= _SUGGESTED_SERVICES:
            break

    if not industry and not services:
        return name, None
    subject = f"a {industry} business" if industry else (name or "the business")
    idea = f"A simple symbol for {subject}"
    if services:
        idea += ", inspired by " + " and ".join(services)
    return name, sanitize_text(idea, LOGO_IDEA_MAX_LENGTH)


def _saved(db: Session, project: Project) -> BrandBrief | None:
    return db.query(BrandBrief).filter(BrandBrief.project_id == project.id).first()


def get_brief(db: Session, project: Project) -> LogoBriefState:
    """The saved brief, or the pre-fill when nothing is saved. Suggestions
    are always returned (for a "use suggestion" hint in the panel)."""
    suggested_name, suggested_idea = suggest(_blueprint(project), _answers(db, project))
    row = _saved(db, project)
    if row is None:
        return LogoBriefState(suggested_name, suggested_idea, False, suggested_name, suggested_idea)
    return LogoBriefState(
        brand_name=row.brand_name or suggested_name,
        logo_idea=row.logo_idea,
        saved=True,
        suggested_brand_name=suggested_name,
        suggested_logo_idea=suggested_idea,
    )


def save_brief(db: Session, project: Project, user, brand_name: str, logo_idea: str | None) -> BrandBrief:
    """Upserts the project's brief with already-cleaned values (one row per
    project) and commits. Saving the same values again changes nothing but
    `updated_by_user_id`. A concurrent first save that loses the unique
    race is retried once as an update."""
    for attempt in range(2):
        row = _saved(db, project)
        if row is None:
            row = BrandBrief(project_id=project.id)
            db.add(row)
        row.brand_name = brand_name
        row.logo_idea = logo_idea
        row.updated_by_user_id = user.id
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if attempt:
                raise
            continue
        break
    logger.info(
        "Logo brief saved",
        extra={"event": "logo_brief.saved", "project_id": str(project.id), "user_id": str(user.id),
               "has_logo_idea": logo_idea is not None},
    )
    return row
