import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base


class ProjectDraft(Base):
    """A Phase 2 wizard draft (docs/PRD-phase2.md §5.2): the "build a new
    site" brief (`kind="new"`) or the AI brand-image step of a redesign
    (`kind="redesign_assets"`). Candidate images live on disk under
    drafts/{id}/, never in this row; `selected_logo`/`selected_hero` are
    draft-relative paths. Once submitted, `submitted_project_id` is set and
    the row is kept for audit.

    One active (unsubmitted) draft per user per kind is enforced by the
    partial unique index below (FR-P2-6), which also stops a user opening
    many drafts to collect more free image batches.
    """

    __tablename__ = "project_drafts"
    __table_args__ = (
        Index(
            "uq_project_drafts_active_user_kind",
            "user_id",
            "kind",
            unique=True,
            postgresql_where=text("submitted_project_id IS NULL"),
            sqlite_where=text("submitted_project_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    # "new" | "redesign_assets"
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    answers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'"))
    free_batches_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    paid_batches_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    selected_logo: Mapped[str | None] = mapped_column(Text, nullable=True)
    selected_hero: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Start of the current draft lifecycle: moved to the reset time when an
    # expired draft is resumed (services/draft_service.py).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_project_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=True
    )
