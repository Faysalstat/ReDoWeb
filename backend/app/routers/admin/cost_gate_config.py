import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from ...auth.dependencies import require_admin
from ...db.session import get_db
from ...models import CostSetting, User
from ...schemas.admin.cost_gate_config import (
    AdminBoolSettingResponse,
    AdminCostSettingResponse,
    AdminCostSettingUpdateRequest,
    AdminIntSettingResponse,
    AdminLogoEngineSettingResponse,
    AdminPhase2SettingsResponse,
    AdminPhase2SettingsUpdateRequest,
)
from ...services import cost_settings_service

logger = logging.getLogger(__name__)

router = APIRouter()


def _response(key: str, effective_value: float, db: Session) -> AdminCostSettingResponse:
    row = db.get(CostSetting, key)
    return AdminCostSettingResponse(
        value=effective_value,
        is_default=row is None,
        updated_at=row.updated_at if row is not None else None,
        updated_by_admin_id=str(row.updated_by_admin_id) if row is not None and row.updated_by_admin_id else None,
    )


async def _cost_setting_update_body(request: Request) -> AdminCostSettingUpdateRequest:
    # NaN/Infinity -> 422, not 500 (see _parse_finite_json_body below).
    return _parse_finite_json_body(await request.body(), AdminCostSettingUpdateRequest)


_COST_SETTING_BODY_DOC = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": AdminCostSettingUpdateRequest.model_json_schema()}},
    }
}


@router.get("/cost-gate/threshold", response_model=AdminCostSettingResponse)
def get_cost_alert_threshold(db: Session = Depends(get_db)) -> AdminCostSettingResponse:
    return _response(
        cost_settings_service.GENERATION_COST_ALERT_USD_KEY,
        cost_settings_service.get_generation_cost_alert_usd(db),
        db,
    )


@router.put("/cost-gate/threshold", response_model=AdminCostSettingResponse, openapi_extra=_COST_SETTING_BODY_DOC)
def update_cost_alert_threshold(
    body: AdminCostSettingUpdateRequest = Depends(_cost_setting_update_body),
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminCostSettingResponse:
    cost_settings_service.set_generation_cost_alert_usd(body.value, current_admin.id, db)
    db.commit()
    return _response(
        cost_settings_service.GENERATION_COST_ALERT_USD_KEY,
        cost_settings_service.get_generation_cost_alert_usd(db),
        db,
    )


@router.get("/cost-gate/usd-per-credit", response_model=AdminCostSettingResponse)
def get_usd_per_credit(db: Session = Depends(get_db)) -> AdminCostSettingResponse:
    return _response(
        cost_settings_service.USD_PER_CREDIT_KEY, cost_settings_service.get_usd_per_credit(db), db
    )


@router.put("/cost-gate/usd-per-credit", response_model=AdminCostSettingResponse, openapi_extra=_COST_SETTING_BODY_DOC)
def update_usd_per_credit(
    body: AdminCostSettingUpdateRequest = Depends(_cost_setting_update_body),
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminCostSettingResponse:
    cost_settings_service.set_usd_per_credit(body.value, current_admin.id, db)
    db.commit()
    return _response(
        cost_settings_service.USD_PER_CREDIT_KEY, cost_settings_service.get_usd_per_credit(db), db
    )


# Phase 2 settings (T8.2). A separate endpoint, so the two single-value
# routes above keep their response shape for frontend/ and frontend-playful/.
_PHASE2_GETTERS = {
    cost_settings_service.IMAGE_REGEN_CREDITS_KEY: cost_settings_service.get_image_regen_credits,
    cost_settings_service.IMAGE_FREE_BATCHES_PER_DAY_KEY: cost_settings_service.get_image_free_batches_per_day,
    cost_settings_service.IMAGE_QC_MIN_SCORE_KEY: cost_settings_service.get_image_qc_min_score,
    cost_settings_service.SECTION_IMAGE_COUNT_KEY: cost_settings_service.get_section_image_count,
    cost_settings_service.NEW_SITE_GENERATION_CREDITS_KEY: cost_settings_service.get_new_site_generation_credits,
    cost_settings_service.DRAFT_EXPIRY_DAYS_KEY: cost_settings_service.get_draft_expiry_days,
    cost_settings_service.ALLOW_PEOPLE_IN_IMAGES_KEY: cost_settings_service.get_allow_people_in_images,
    cost_settings_service.IMAGE_COST_ESTIMATE_USD_KEY: cost_settings_service.get_image_cost_estimate_usd,
    cost_settings_service.HERO_GENERATION_ENABLED_KEY: cost_settings_service.get_hero_generation_enabled,
    cost_settings_service.LOGO_ENGINE_KEY: cost_settings_service.get_logo_engine,
}
_PHASE2_BOOL_KEYS = (
    cost_settings_service.ALLOW_PEOPLE_IN_IMAGES_KEY,
    cost_settings_service.HERO_GENERATION_ENABLED_KEY,
)


def _phase2_response(db: Session) -> AdminPhase2SettingsResponse:
    fields = {}
    for key, getter in _PHASE2_GETTERS.items():
        row = db.get(CostSetting, key)
        common = {
            "value": getter(db),
            "is_default": row is None,
            "updated_at": row.updated_at if row is not None else None,
            "updated_by_admin_id": str(row.updated_by_admin_id) if row is not None and row.updated_by_admin_id else None,
        }
        if key in _PHASE2_BOOL_KEYS:
            fields[key] = AdminBoolSettingResponse(**common)
        elif key == cost_settings_service.LOGO_ENGINE_KEY:
            fields[key] = AdminLogoEngineSettingResponse(**common)
        elif key == cost_settings_service.IMAGE_COST_ESTIMATE_USD_KEY:
            fields[key] = AdminCostSettingResponse(**common)
        else:
            fields[key] = AdminIntSettingResponse(**common)
    return AdminPhase2SettingsResponse(**fields)


def _reject_non_finite(token: str):
    raise ValueError(token)


def _parse_finite_json_body(raw: bytes, model: type[BaseModel]):
    """Parses a PUT body by hand. Python's json accepts NaN/Infinity, and
    FastAPI's default 422 body echoes the bad input back, which can't be
    serialized for a non-finite float (it turned into a 500). Here a
    non-finite token is refused at parse time with a plain 422, and model
    errors are re-raised without their input values."""
    try:
        data = json.loads(raw, parse_constant=_reject_non_finite)
    except ValueError:
        raise RequestValidationError(
            [{"type": "json_invalid", "loc": ("body",), "msg": "Body must be valid JSON without NaN or Infinity"}]
        )
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        raise RequestValidationError([{**err, "loc": ("body", *err["loc"])} for err in errors])


async def _phase2_update_body(request: Request) -> AdminPhase2SettingsUpdateRequest:
    return _parse_finite_json_body(await request.body(), AdminPhase2SettingsUpdateRequest)


@router.get("/cost-gate/phase2-settings", response_model=AdminPhase2SettingsResponse)
def get_phase2_settings(db: Session = Depends(get_db)) -> AdminPhase2SettingsResponse:
    return _phase2_response(db)


@router.put(
    "/cost-gate/phase2-settings",
    response_model=AdminPhase2SettingsResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": AdminPhase2SettingsUpdateRequest.model_json_schema()}},
        }
    },
)
def update_phase2_settings(
    body: AdminPhase2SettingsUpdateRequest = Depends(_phase2_update_body),
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminPhase2SettingsResponse:
    changes = body.model_dump(exclude_unset=True)
    for key, value in changes.items():
        cost_settings_service.set_phase2_setting(key, value, current_admin.id, db)
    db.commit()
    logger.info(
        "admin updated Phase 2 settings",
        extra={"event": "admin.phase2_settings_updated", "user_id": str(current_admin.id), "keys": sorted(changes)},
    )
    return _phase2_response(db)
