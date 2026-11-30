import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import Base

BRAND_NAME_MAX_LENGTH = 80


class BrandBrief(Base):
    """The per-project logo brief (Phase 2 R3, FR-P2-56): the exact brand
    name the code adds to the logo lockup, and the user's logo idea. One
    row per project, created on the first save; a project with no row is
    pre-filled from its blueprint (T10.2). Kept in its own table so the
    `projects` table stays untouched.
    """

    __tablename__ = "brand_briefs"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False, unique=True
    )
    brand_name: Mapped[str | None] = mapped_column(String(BRAND_NAME_MAX_LENGTH), nullable=True)
    logo_idea: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
