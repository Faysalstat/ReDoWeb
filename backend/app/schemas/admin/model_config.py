from datetime import datetime

from pydantic import BaseModel, Field, field_validator

# ai_model_settings.model_name is String(128).
MODEL_NAME_MAX_LENGTH = 128


class AdminTierModelRow(BaseModel):
    key: str
    label: str
    is_active: bool
    generation_model: str | None = None
    effective_generation_model: str
    updated_at: datetime
    updated_by_admin_id: str | None = None


class AdminTierModelListResponse(BaseModel):
    items: list[AdminTierModelRow]


class AdminTierModelUpdateRequest(BaseModel):
    generation_model: str | None = None


class AdminVisionModelResponse(BaseModel):
    model_name: str | None = None
    effective_model_name: str
    updated_at: datetime | None = None
    updated_by_admin_id: str | None = None


class AdminVisionModelUpdateRequest(BaseModel):
    # Same limits as AdminImageModelUpdateRequest: stripped first, so a blank
    # value is a 422; over 128 chars is a 422 instead of a DB error (500).
    model_name: str = Field(min_length=1, max_length=MODEL_NAME_MAX_LENGTH)

    @field_validator("model_name", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value


class AdminModelSettingResponse(AdminVisionModelResponse):
    """Phase 2 image models (`image_model`, `image_qc_model`): same shape as
    the vision-model response -- the stored override (null = none) and the
    model actually used."""


class AdminImageModelUpdateRequest(BaseModel):
    # Stripped before the length checks, so a blank value is a 422.
    model_name: str = Field(min_length=1, max_length=MODEL_NAME_MAX_LENGTH)

    @field_validator("model_name", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value


class AdminImageQcModelUpdateRequest(BaseModel):
    # null or "" clears the override -> falls back to the vision model.
    model_name: str | None = Field(default=None, max_length=MODEL_NAME_MAX_LENGTH)

    @field_validator("model_name", mode="before")
    @classmethod
    def _strip_blank_to_none(cls, value):
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class AdminLogoModelResponse(BaseModel):
    """`logo_model` (FR-P2-67): the stored override (null = none) and, per
    tier, the model a logo run for that tier would use (the override, or
    that tier's generation model)."""

    model_name: str | None = None
    effective_model_by_tier: dict[str, str]
    updated_at: datetime | None = None
    updated_by_admin_id: str | None = None


class AdminLogoModelUpdateRequest(AdminImageQcModelUpdateRequest):
    """Same rules as image_qc_model: stripped, at most 128 chars, and null
    or "" clears the override (-> the tier's generation model)."""
