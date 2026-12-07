import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base

LOGO_THEME_AUTO = "auto"
LOGO_THEMES = (LOGO_THEME_AUTO, "light", "dark")


class BrandImageSelection(Base):
    """Which brand image a purchased tier currently shows (Phase 2 R2,
    docs/phase2-implementation-plan.md "M3 (R2)" -> "Swap"). One row per
    (project, tier, role); it only exists once the user has switched an
    image at least once, so a tier with no row keeps its generated output
    untouched.

    - `batch_id` + `candidate_id` point at the chosen candidate (looked up
      from the image_batches row, never used as a path). Both null means
      the user went back to Original.
    - `original_ref` is the filename the pages used before the first switch,
      so Original can reverse the rewrite.
    - `version` is bumped on every apply and used as the preview's `?v=`
      cache-busting token.
    - `details` holds swap notes per output dir (e.g. `{"full": "not_used"}`
      when the generator never used the logo), for the UI and admin view.
    """

    __tablename__ = "brand_image_selections"
    __table_args__ = (
        UniqueConstraint("project_id", "tier", "role", name="uq_brand_image_selections_project_tier_role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False
    )
    tier: Mapped[str] = mapped_column(String(32), nullable=False)
    # "logo" ("hero" only on rows from before T11.1, ignored)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("image_batches.id"), nullable=True
    )
    candidate_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    original_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Logo display prefs (R4, FR-P2-67), used on role="logo" rows only.
    # logo_show_name: null = smart default (decided at apply time, T10.7).
    # logo_theme: one of LOGO_THEMES; "auto" picks from the header background.
    logo_show_name: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    logo_theme: Mapped[str] = mapped_column(
        String(8), nullable=False, default=LOGO_THEME_AUTO, server_default=LOGO_THEME_AUTO
    )
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
