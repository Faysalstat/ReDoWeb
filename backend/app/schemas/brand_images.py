"""Post-purchase brand images of one tier (PRD-phase2 R2 FR-P2-46..49;
routers/brand_images.py)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class BrandImageCandidate(BaseModel):
    candidate_id: str
    batch_id: str
    role: str
    passed: bool
    qc: dict | None = None
    # Owner-only route (bearer auth), only for a passed candidate of a
    # succeeded row -- the only ones that can be served or applied.
    image_url: str | None = None


class BrandImageRun(BaseModel):
    run_number: int
    # none | running | succeeded | failed, as tier_actions.brand_images_status
    status: str
    # role -> that role's image_batches status (queued | running |
    # succeeded | failed | refused)
    roles: dict[str, str]
    included: bool
    quoted_credits: int | None = None
    charged_credits: int = 0
    created_at: datetime | None = None
    finished_at: datetime | None = None
    candidates: list[BrandImageCandidate] = []
    # New sites: this run's section images were placed in at least one
    # data-rdw="section-N" slot (they are auto-applied, not switchable).
    sections_applied: bool = False


class BrandImageSelectionState(BaseModel):
    role: str
    # null = Original (also before the first switch)
    candidate_id: str | None = None
    batch_id: str | None = None
    version: int = 0
    applied_at: datetime | None = None
    # per output dir (preview / full / seo): applied | not_used | original
    dirs: dict[str, str] = {}
    # Owner-only route serving the tier's Original image for this role, for
    # the "Original" thumbnail; null when there is none (e.g. a text
    # wordmark logo or a gradient hero).
    original_image_url: str | None = None


class BrandImagesResponse(BaseModel):
    project_id: str
    tier: str
    status: str
    run_active: bool
    next_run_credits: int
    next_run_included: bool
    # Preview cache-busting token (?v=): grows on every switch of the tier.
    v: int
    selections: list[BrandImageSelectionState]
    runs: list[BrandImageRun]


class BrandImageSelectRequest(BaseModel):
    role: Literal["logo", "hero"]
    candidate_id: str | None = None


class BrandImageRunStartResponse(BaseModel):
    """POST .../brand-images (empty body): the started run and its quoted
    price (0 for the included run). Poll GET .../brand-images for progress."""

    run_number: int
    quoted_credits: int


class LogoBriefRequest(BaseModel):
    """PUT /projects/{id}/logo-brief (PRD-phase2 R3 FR-P2-56). Both fields
    are cleaned (brand_brief_service.clean_*) and the caps checked on the
    cleaned text: brand name 1-80 characters, logo idea up to 300 (empty ->
    null). The raw max_length only bounds the request size."""

    brand_name: str = Field(max_length=2000)
    logo_idea: str | None = Field(default=None, max_length=4000)

    @field_validator("brand_name")
    @classmethod
    def _brand_name(cls, value: str) -> str:
        from ..services.brand_brief_service import clean_brand_name

        return clean_brand_name(value)

    @field_validator("logo_idea")
    @classmethod
    def _logo_idea(cls, value: str | None) -> str | None:
        from ..services.brand_brief_service import clean_logo_idea

        return clean_logo_idea(value)


class LogoBriefResponse(BaseModel):
    brand_name: str
    logo_idea: str | None = None
    # False while nothing is saved: brand_name / logo_idea are then the
    # blueprint pre-fill (the same as the suggestions).
    saved: bool
    suggested_brand_name: str
    suggested_logo_idea: str | None = None
