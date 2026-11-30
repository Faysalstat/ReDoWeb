"""DB-backed overrides for which OpenRouter model each AI call uses, so a
model can be swapped without a rebuild/redeploy. Only called from the
queue-worker task layer (tasks_generate.py / tasks_blueprint.py), which
already holds a live `db` session -- the resolved model id is then threaded
down as a plain argument into the DB-free ai/ layer (site_generator.py,
blueprint_pipeline.py, blueprint_review.py, openrouter_client.py), so those
stay unit-testable without a DB.

Two independent knobs, mirroring how the calls themselves are split:
- get_generation_model(tier_key): per-tier override, since each tier
  already runs its own prompt strategy (site_generator.py) -- backed by
  tiers.generation_model (NULL falls back to config.py's default).
- get_vision_model(): one shared override for every blueprint_review.py
  call (meta/content/gap-check), since none of those are tier-specific --
  backed by the ai_model_settings row keyed "vision_model" (a missing row
  falls back to config.py's default).

Follows the same DB-wins-over-hardcoded-default shape as
token_usage_service.get_model_pricing / ModelPricing.
"""

import uuid

from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.session import SessionLocal
from ..models import AIModelSetting
from . import tier_service

VISION_MODEL_KEY = "vision_model"
# Phase 2 image agent: same ai_model_settings table, two more keys.
IMAGE_MODEL_KEY = "image_model"
IMAGE_QC_MODEL_KEY = "image_qc_model"
# Phase 2 R4 (FR-P2-61/67): text model that writes SVG logos.
LOGO_MODEL_KEY = "logo_model"


def _with_session(db: Session | None, fn):
    if db is not None:
        return fn(db)
    session = SessionLocal()
    try:
        return fn(session)
    finally:
        session.close()


def get_generation_model(tier_key: str, db: Session | None = None) -> str:
    tier = tier_service.get_tier(tier_key, db)
    if tier is not None and tier.generation_model:
        return tier.generation_model
    return get_settings().generation_model


def _get_override(key: str, db: Session | None) -> str | None:
    def _query(session: Session) -> str | None:
        row = session.get(AIModelSetting, key)
        return row.model_name if row is not None else None

    return _with_session(db, _query)


def get_vision_model(db: Session | None = None) -> str:
    override = _get_override(VISION_MODEL_KEY, db)
    return override or get_settings().vision_model


def get_image_model(db: Session | None = None) -> str:
    """Model that generates logo/hero/section images (Phase 2)."""
    override = _get_override(IMAGE_MODEL_KEY, db)
    return override or get_settings().image_model


def get_image_qc_model(db: Session | None = None) -> str:
    """Vision model that scores generated images. Order: DB row, then
    config.py's image_qc_model, then the shared vision model (which has
    its own DB override and default)."""
    override = _get_override(IMAGE_QC_MODEL_KEY, db)
    if override:
        return override
    configured = get_settings().image_qc_model
    if configured:
        return configured
    return get_vision_model(db)


def get_logo_override(db: Session | None = None) -> str | None:
    """The admin's logo_model override, or None when there is none."""
    return _get_override(LOGO_MODEL_KEY, db) or None


def get_logo_model(tier_key: str, db: Session | None = None) -> str:
    """Text model for the SVG logo engine (FR-P2-67): the admin override
    if set, else the given (purchased) tier's generation model. There is
    no separate default model id."""
    return get_logo_override(db) or get_generation_model(tier_key, db)


def set_vision_model(model_name: str, admin_id: uuid.UUID, db: Session | None = None) -> AIModelSetting:
    """Admin write path -- upserts the ai_model_settings row keyed
    VISION_MODEL_KEY. Unlike the read helpers above, a self-opened session
    (db=None) commits before closing, since a write must not be silently
    lost just because the caller didn't pass an existing session."""
    return _set_setting(VISION_MODEL_KEY, model_name, admin_id, db)


def set_image_model(model_name: str, admin_id: uuid.UUID, db: Session | None = None) -> AIModelSetting:
    """Admin write path for IMAGE_MODEL_KEY, same upsert as set_vision_model."""
    return _set_setting(IMAGE_MODEL_KEY, model_name.strip(), admin_id, db)


def set_image_qc_model(
    model_name: str | None, admin_id: uuid.UUID, db: Session | None = None
) -> AIModelSetting | None:
    """Admin write path for IMAGE_QC_MODEL_KEY. None or a blank string
    clears the override (deletes the row), so get_image_qc_model falls
    back to config.py and then the vision model. Returns the row, or None
    once cleared."""
    if model_name is None or not model_name.strip():
        _clear_setting(IMAGE_QC_MODEL_KEY, db)
        return None
    return _set_setting(IMAGE_QC_MODEL_KEY, model_name.strip(), admin_id, db)


def set_logo_model(
    model_name: str | None, admin_id: uuid.UUID, db: Session | None = None
) -> AIModelSetting | None:
    """Admin write path for LOGO_MODEL_KEY. None or a blank string clears
    the override, so get_logo_model falls back to the tier's generation
    model. Returns the row, or None once cleared."""
    if model_name is None or not model_name.strip():
        _clear_setting(LOGO_MODEL_KEY, db)
        return None
    return _set_setting(LOGO_MODEL_KEY, model_name.strip(), admin_id, db)


def _set_setting(key: str, model_name: str, admin_id: uuid.UUID, db: Session | None) -> AIModelSetting:
    owns_session = db is None
    session = db if db is not None else SessionLocal()
    try:
        row = session.get(AIModelSetting, key)
        if row is None:
            row = AIModelSetting(key=key, model_name=model_name, updated_by_admin_id=admin_id)
            session.add(row)
        else:
            row.model_name = model_name
            row.updated_by_admin_id = admin_id
        session.flush()
        if owns_session:
            session.commit()
        return row
    finally:
        if owns_session:
            session.close()


def _clear_setting(key: str, db: Session | None) -> None:
    owns_session = db is None
    session = db if db is not None else SessionLocal()
    try:
        row = session.get(AIModelSetting, key)
        if row is not None:
            session.delete(row)
            session.flush()
        if owns_session:
            session.commit()
    finally:
        if owns_session:
            session.close()
