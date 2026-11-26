"""The display value every API response returns as `source_url`.

Phase 2 made `projects.source_url` nullable (a "new" site built from a
wizard brief may have no domain), but every response schema keeps
`source_url: str` so existing clients never see a null. A redesign always
has a URL and gets it back unchanged (docs/PRD-phase2.md section 10, row 1);
only a project without one gets a label built from its site name.
"""

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Blueprint

NEW_SITE_LABEL = "New site"


def display_source(source_url: str | None, site_name: str | None = None) -> str:
    """Pure form of project_display_source, for query rows that carry the
    URL but not the Project object (e.g. the admin cost-by-project rows)."""
    if source_url:
        return source_url
    name = (site_name or "").strip()
    if name:
        return f"{name} (new site)"
    return NEW_SITE_LABEL


def project_display_source(project, site_name: str | None = None) -> str:
    """`project.source_url` when set (byte-identical for a redesign), else
    "<site name> (new site)", else "New site". No DB access."""
    return display_source(project.source_url, site_name)


def current_site_names(db: Session, project_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str | None]:
    """One batched lookup of the current blueprint's site_name per project.
    Callers pass only the ids whose source_url is None, so a page of
    redesigns runs no extra query at all."""
    ids = list(dict.fromkeys(project_ids))
    if not ids:
        return {}
    rows = db.execute(
        select(Blueprint.project_id, Blueprint.site_name).where(
            Blueprint.project_id.in_(ids), Blueprint.is_current.is_(True)
        )
    ).all()
    return {project_id: site_name for project_id, site_name in rows}
