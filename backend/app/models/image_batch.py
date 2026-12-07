import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base


class ImageBatch(Base):
    """One run of the Phase 2 image agent (one role, n candidates). Gives the
    frontend a row to poll and the admin view its history.

    Since the R2 re-plan (docs/phase2-implementation-plan.md, "M3 (R2)")
    image runs are a post-purchase action: a row belongs to a project and a
    purchased `tier`. One run is the set of rows (logo, + section for new
    sites) sharing `project_id`, `tier` and `run_number`; the index on
    those three columns serves "runs for (project, tier)" lookups and the
    succeeded-run count. `quoted_credits` is the price quoted when the run
    started (settlement never charges more). Drafts are no longer used for
    batches: `draft_id` stays nullable and unused (kept for older rows).
    `user_id` is always set (index on user_id, created_at).
    """

    __tablename__ = "image_batches"
    __table_args__ = (
        Index("ix_image_batches_user_id_created_at", "user_id", "created_at"),
        Index("ix_image_batches_project_tier_run", "project_id", "tier", "run_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    draft_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("project_drafts.id"), nullable=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=True
    )
    # R2: the purchased tier key and the run number within (project, tier).
    # Nullable because pre-R2 rows have neither.
    tier: Mapped[str | None] = mapped_column(String(32), nullable=True)
    run_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quoted_credits: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # "logo" | "section" ("hero" only on rows from before T11.1, ignored)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    # "queued" | "running" | "succeeded" | "failed" | "refused"
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    is_free: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    charged_credits: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # list of {id, path, qc: {...}, passed}
    candidates: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
