from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ...auth.dependencies import require_admin
from ...db.session import get_db
from ...models import AIModelSetting, User
from ...schemas.admin.model_config import (
    AdminTierModelListResponse,
    AdminTierModelRow,
    AdminTierModelUpdateRequest,
    AdminImageModelUpdateRequest,
    AdminImageQcModelUpdateRequest,
    AdminLogoModelResponse,
    AdminLogoModelUpdateRequest,
    AdminModelSettingResponse,
    AdminVisionModelResponse,
    AdminVisionModelUpdateRequest,
)
from ...services import model_config_service, tier_service

router = APIRouter()


def _tier_row(tier: tier_service.Tier, db: Session) -> AdminTierModelRow:
    return AdminTierModelRow(
        key=tier.key,
        label=tier.label,
        is_active=tier.is_active,
        generation_model=tier.generation_model,
        effective_generation_model=model_config_service.get_generation_model(tier.key, db),
        updated_at=tier.updated_at,
        updated_by_admin_id=str(tier.updated_by_admin_id) if tier.updated_by_admin_id else None,
    )


@router.get("/model-config/tiers", response_model=AdminTierModelListResponse)
def list_tier_models(db: Session = Depends(get_db)) -> AdminTierModelListResponse:
    tiers = tier_service.get_all_tiers(db)
    return AdminTierModelListResponse(
        items=[
            _tier_row(tier, db)
            for tier in tiers
        ]
    )


@router.put("/model-config/tiers/{key}", response_model=AdminTierModelRow)
def update_tier_model(
    key: str,
    body: AdminTierModelUpdateRequest,
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminTierModelRow:
    try:
        tier = tier_service.set_generation_model(key, body.generation_model, current_admin.id, db)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    db.commit()

    return _tier_row(tier, db)


@router.get("/model-config/vision-model", response_model=AdminVisionModelResponse)
def get_vision_model(db: Session = Depends(get_db)) -> AdminVisionModelResponse:
    row = db.get(AIModelSetting, model_config_service.VISION_MODEL_KEY)
    return AdminVisionModelResponse(
        model_name=row.model_name if row is not None else None,
        effective_model_name=model_config_service.get_vision_model(db),
        updated_at=row.updated_at if row is not None else None,
        updated_by_admin_id=str(row.updated_by_admin_id) if row is not None and row.updated_by_admin_id else None,
    )


@router.put("/model-config/vision-model", response_model=AdminVisionModelResponse)
def update_vision_model(
    body: AdminVisionModelUpdateRequest,
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminVisionModelResponse:
    row = model_config_service.set_vision_model(body.model_name, current_admin.id, db)
    db.commit()

    return AdminVisionModelResponse(
        model_name=row.model_name,
        effective_model_name=model_config_service.get_vision_model(db),
        updated_at=row.updated_at,
        updated_by_admin_id=str(row.updated_by_admin_id) if row.updated_by_admin_id else None,
    )


# --- Phase 2 image models (FR-P2-41) -----------------------------------------
# Same ai_model_settings rows as the vision model. image_qc_model can be
# cleared (null), which falls back to the vision model.


def _setting_response(key: str, effective: str, db: Session) -> AdminModelSettingResponse:
    row = db.get(AIModelSetting, key)
    return AdminModelSettingResponse(
        model_name=row.model_name if row is not None else None,
        effective_model_name=effective,
        updated_at=row.updated_at if row is not None else None,
        updated_by_admin_id=str(row.updated_by_admin_id) if row is not None and row.updated_by_admin_id else None,
    )


@router.get("/model-config/image-model", response_model=AdminModelSettingResponse)
def get_image_model(db: Session = Depends(get_db)) -> AdminModelSettingResponse:
    return _setting_response(
        model_config_service.IMAGE_MODEL_KEY, model_config_service.get_image_model(db), db
    )


@router.put("/model-config/image-model", response_model=AdminModelSettingResponse)
def update_image_model(
    body: AdminImageModelUpdateRequest,
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminModelSettingResponse:
    model_config_service.set_image_model(body.model_name, current_admin.id, db)
    db.commit()
    return _setting_response(
        model_config_service.IMAGE_MODEL_KEY, model_config_service.get_image_model(db), db
    )


@router.get("/model-config/image-qc-model", response_model=AdminModelSettingResponse)
def get_image_qc_model(db: Session = Depends(get_db)) -> AdminModelSettingResponse:
    return _setting_response(
        model_config_service.IMAGE_QC_MODEL_KEY, model_config_service.get_image_qc_model(db), db
    )


@router.put("/model-config/image-qc-model", response_model=AdminModelSettingResponse)
def update_image_qc_model(
    body: AdminImageQcModelUpdateRequest,
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminModelSettingResponse:
    model_config_service.set_image_qc_model(body.model_name, current_admin.id, db)
    db.commit()
    return _setting_response(
        model_config_service.IMAGE_QC_MODEL_KEY, model_config_service.get_image_qc_model(db), db
    )


# --- Phase 2 R4 logo model (T10.1, FR-P2-67) ---------------------------------
# No tier in the URL, so the response lists the effective model per tier.


def _logo_model_response(db: Session) -> AdminLogoModelResponse:
    row = db.get(AIModelSetting, model_config_service.LOGO_MODEL_KEY)
    return AdminLogoModelResponse(
        model_name=row.model_name if row is not None else None,
        effective_model_by_tier={
            tier.key: model_config_service.get_logo_model(tier.key, db) for tier in tier_service.get_all_tiers(db)
        },
        updated_at=row.updated_at if row is not None else None,
        updated_by_admin_id=str(row.updated_by_admin_id) if row is not None and row.updated_by_admin_id else None,
    )


@router.get("/model-config/logo-model", response_model=AdminLogoModelResponse)
def get_logo_model(db: Session = Depends(get_db)) -> AdminLogoModelResponse:
    return _logo_model_response(db)


@router.put("/model-config/logo-model", response_model=AdminLogoModelResponse)
def update_logo_model(
    body: AdminLogoModelUpdateRequest,
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminLogoModelResponse:
    model_config_service.set_logo_model(body.model_name, current_admin.id, db)
    db.commit()
    return _logo_model_response(db)
