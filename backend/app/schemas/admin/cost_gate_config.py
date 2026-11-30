from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator


class AdminCostSettingResponse(BaseModel):
    """Shared shape for both cost-gate settings (generation_cost_alert_usd,
    usd_per_credit) -- both are a single admin-editable float with the same
    row-present-wins-else-config-default semantics, so one response schema
    covers both endpoints in routers/admin/cost_gate_config.py."""

    value: float
    is_default: bool
    updated_at: datetime | None = None
    updated_by_admin_id: str | None = None


class AdminCostSettingUpdateRequest(BaseModel):
    # A finite float: an overflowing literal like 1e400 parses to inf and is
    # refused here (NaN/Infinity tokens are refused by the route's parser).
    value: float = Field(allow_inf_nan=False)


# ---------------------------------------------------------------------------
# Phase 2 settings (T8.2, FR-P2-41): GET/PUT /admin/cost-gate/phase2-settings.
# A separate endpoint so the two routes above keep their exact shape for
# frontend/ and frontend-playful/. Limits are enforced here (the getters in
# cost_settings_service also clamp, as a second line of defence). Upper caps
# not named in the PRD are deliberately generous sanity limits.
# ---------------------------------------------------------------------------

PHASE2_INT_LIMITS: dict[str, tuple[int, int]] = {
    "image_regen_credits": (0, 1000),
    "image_free_batches_per_day": (0, 100),
    "image_qc_min_score": (1, 5),
    "section_image_count": (0, 6),
    "new_site_generation_credits": (0, 1000),
    "draft_expiry_days": (1, 90),
}
IMAGE_COST_ESTIMATE_USD_MAX = 5.0


class AdminIntSettingResponse(BaseModel):
    value: int
    is_default: bool
    updated_at: datetime | None = None
    updated_by_admin_id: str | None = None


class AdminBoolSettingResponse(BaseModel):
    value: bool
    is_default: bool
    updated_at: datetime | None = None
    updated_by_admin_id: str | None = None


LogoEngine = Literal["svg", "image"]


class AdminLogoEngineSettingResponse(BaseModel):
    value: LogoEngine
    is_default: bool
    updated_at: datetime | None = None
    updated_by_admin_id: str | None = None


class AdminPhase2SettingsResponse(BaseModel):
    image_regen_credits: AdminIntSettingResponse
    image_free_batches_per_day: AdminIntSettingResponse
    image_qc_min_score: AdminIntSettingResponse
    section_image_count: AdminIntSettingResponse
    new_site_generation_credits: AdminIntSettingResponse
    draft_expiry_days: AdminIntSettingResponse
    allow_people_in_images: AdminBoolSettingResponse
    image_cost_estimate_usd: AdminCostSettingResponse
    # T10.1 (FR-P2-59, FR-P2-60), additive.
    hero_generation_enabled: AdminBoolSettingResponse
    logo_engine: AdminLogoEngineSettingResponse


def _int_field(key: str):
    low, high = PHASE2_INT_LIMITS[key]
    return Field(default=None, ge=low, le=high)


class AdminPhase2SettingsUpdateRequest(BaseModel):
    """Partial update: only the keys sent are changed. Ints must be real
    JSON integers (2.5 and true are rejected), the float must be finite
    (NaN/inf are rejected), null and unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    image_regen_credits: StrictInt = _int_field("image_regen_credits")
    image_free_batches_per_day: StrictInt = _int_field("image_free_batches_per_day")
    image_qc_min_score: StrictInt = _int_field("image_qc_min_score")
    section_image_count: StrictInt = _int_field("section_image_count")
    new_site_generation_credits: StrictInt = _int_field("new_site_generation_credits")
    draft_expiry_days: StrictInt = _int_field("draft_expiry_days")
    allow_people_in_images: StrictBool = None
    image_cost_estimate_usd: float = Field(
        default=None, ge=0.0, le=IMAGE_COST_ESTIMATE_USD_MAX, allow_inf_nan=False
    )
    hero_generation_enabled: StrictBool = None
    # Literal matches exact strings only ("SVG", 0 and null are rejected).
    logo_engine: LogoEngine = None

    @field_validator("image_cost_estimate_usd", mode="before")
    @classmethod
    def _reject_bool_and_text(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a number")
        return value
