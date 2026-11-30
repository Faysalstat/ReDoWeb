"""Admin-editable global cost-gate settings (see
docs/generation-cost-gate-plan.md): the USD threshold that triggers the
pre-generation cost-approval gate in tasks_blueprint.py, and the USD-per-
credit rate used to translate an estimated cost into a required wallet
balance. Same DB-wins-over-config.py-default shape as
model_config_service.get_vision_model / AIModelSetting, but for a float
value instead of a model id -- see models/cost_setting.py.
"""

import uuid

from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.session import SessionLocal
from ..models import CostSetting

GENERATION_COST_ALERT_USD_KEY = "generation_cost_alert_usd"
USD_PER_CREDIT_KEY = "usd_per_credit"


def _with_session(db: Session | None, fn):
    if db is not None:
        return fn(db)
    session = SessionLocal()
    try:
        return fn(session)
    finally:
        session.close()


def _get_value(key: str, default: float, db: Session | None) -> float:
    def _query(session: Session) -> float | None:
        row = session.get(CostSetting, key)
        return row.value if row is not None else None

    override = _with_session(db, _query)
    return override if override is not None else default


def _set_value(key: str, value: float, admin_id: uuid.UUID, db: Session | None) -> CostSetting:
    """Admin write path -- upserts the cost_settings row keyed `key`. Unlike
    the read helpers above, a self-opened session (db=None) commits before
    closing, since a write must not be silently lost just because the
    caller didn't pass an existing session."""
    owns_session = db is None
    session = db if db is not None else SessionLocal()
    try:
        row = session.get(CostSetting, key)
        if row is None:
            row = CostSetting(key=key, value=value, updated_by_admin_id=admin_id)
            session.add(row)
        else:
            row.value = value
            row.updated_by_admin_id = admin_id
        session.flush()
        if owns_session:
            session.commit()
        return row
    finally:
        if owns_session:
            session.close()


def get_generation_cost_alert_usd(db: Session | None = None) -> float:
    return _get_value(GENERATION_COST_ALERT_USD_KEY, get_settings().generation_cost_alert_usd_default, db)


def set_generation_cost_alert_usd(value: float, admin_id: uuid.UUID, db: Session | None = None) -> CostSetting:
    return _set_value(GENERATION_COST_ALERT_USD_KEY, value, admin_id, db)


def get_usd_per_credit(db: Session | None = None) -> float:
    return _get_value(USD_PER_CREDIT_KEY, get_settings().usd_per_credit_default, db)


def set_usd_per_credit(value: float, admin_id: uuid.UUID, db: Session | None = None) -> CostSetting:
    return _set_value(USD_PER_CREDIT_KEY, value, admin_id, db)


# ---------------------------------------------------------------------------
# Phase 2 settings (docs/phase2-implementation-plan.md M1). Same table and
# same missing-row-means-config-default rule. cost_settings.value is a
# float, so integer settings are rounded and clamped to a safe range: a
# bad admin value (negative, fractional, out of range) can never produce a
# negative charge, a negative count, or an impossible QC threshold.
# ---------------------------------------------------------------------------

IMAGE_REGEN_CREDITS_KEY = "image_regen_credits"
IMAGE_FREE_BATCHES_PER_DAY_KEY = "image_free_batches_per_day"
IMAGE_QC_MIN_SCORE_KEY = "image_qc_min_score"
SECTION_IMAGE_COUNT_KEY = "section_image_count"
NEW_SITE_GENERATION_CREDITS_KEY = "new_site_generation_credits"
DRAFT_EXPIRY_DAYS_KEY = "draft_expiry_days"
ALLOW_PEOPLE_IN_IMAGES_KEY = "allow_people_in_images"
IMAGE_COST_ESTIMATE_USD_KEY = "image_cost_estimate_usd"

# QC scores are on a 1..5 scale.
IMAGE_QC_SCORE_MIN = 1
IMAGE_QC_SCORE_MAX = 5


def _get_int(key: str, default: int, db: Session | None, *, minimum: int, maximum: int | None = None) -> int:
    value = int(round(_get_value(key, default, db)))
    value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def get_image_regen_credits(db: Session | None = None) -> int:
    """Credits per paid image batch. 0 is allowed (free regenerations)."""
    return _get_int(IMAGE_REGEN_CREDITS_KEY, get_settings().image_regen_credits_default, db, minimum=0)


def get_image_free_batches_per_day(db: Session | None = None) -> int:
    """Free image batches per user per day. 0 means every batch is paid."""
    return _get_int(
        IMAGE_FREE_BATCHES_PER_DAY_KEY, get_settings().image_free_batches_per_day_default, db, minimum=0
    )


def get_image_qc_min_score(db: Session | None = None) -> int:
    """Lowest QC score (1..5) a candidate needs to pass."""
    return _get_int(
        IMAGE_QC_MIN_SCORE_KEY,
        get_settings().image_qc_min_score_default,
        db,
        minimum=IMAGE_QC_SCORE_MIN,
        maximum=IMAGE_QC_SCORE_MAX,
    )


def get_section_image_count(db: Session | None = None) -> int:
    """Section images generated per new site. 0 turns them off."""
    return _get_int(SECTION_IMAGE_COUNT_KEY, get_settings().section_image_count_default, db, minimum=0)


def get_new_site_generation_credits(db: Session | None = None) -> int:
    """Credits charged when a new-site draft is submitted for generation."""
    return _get_int(
        NEW_SITE_GENERATION_CREDITS_KEY, get_settings().new_site_generation_credits_default, db, minimum=0
    )


def get_draft_expiry_days(db: Session | None = None) -> int:
    """Days before an unsubmitted draft expires. At least 1, so a draft
    never expires the moment it is created."""
    return _get_int(DRAFT_EXPIRY_DAYS_KEY, get_settings().draft_expiry_days_default, db, minimum=1)


def get_allow_people_in_images(db: Session | None = None) -> bool:
    """Stored as 0/1. Any value >= 0.5 counts as on."""
    return _get_value(ALLOW_PEOPLE_IN_IMAGES_KEY, get_settings().allow_people_in_images_default, db) >= 0.5


def get_image_cost_estimate_usd(db: Session | None = None) -> float:
    """Estimated USD per generated image, for the cost gate. Never negative."""
    return max(0.0, float(_get_value(IMAGE_COST_ESTIMATE_USD_KEY, get_settings().image_cost_estimate_usd_default, db)))


# Phase 2 R3/R4 (T10.1). cost_settings.value is a float, so the bool is
# stored as 0/1 and the engine as a code: 0 = "svg", 1 = "image".
HERO_GENERATION_ENABLED_KEY = "hero_generation_enabled"
LOGO_ENGINE_KEY = "logo_engine"
LOGO_ENGINE_SVG = "svg"
LOGO_ENGINE_IMAGE = "image"
LOGO_ENGINES = (LOGO_ENGINE_SVG, LOGO_ENGINE_IMAGE)
_LOGO_ENGINE_CODES = {LOGO_ENGINE_SVG: 0.0, LOGO_ENGINE_IMAGE: 1.0}


def get_hero_generation_enabled(db: Session | None = None) -> bool:
    """Whether image runs make hero images (FR-P2-59). Off by default.
    Stored as 0/1; any value >= 0.5 counts as on."""
    return _get_value(HERO_GENERATION_ENABLED_KEY, get_settings().hero_generation_enabled_default, db) >= 0.5


def get_logo_engine(db: Session | None = None) -> str:
    """"svg" or "image" (FR-P2-60). A stored code >= 0.5 means "image";
    a bad config default falls back to "svg"."""
    default = get_settings().logo_engine_default
    if default not in _LOGO_ENGINE_CODES:
        default = LOGO_ENGINE_SVG

    def _query(session: Session) -> float | None:
        row = session.get(CostSetting, LOGO_ENGINE_KEY)
        return row.value if row is not None else None

    stored = _with_session(db, _query)
    if stored is None:
        return default
    return LOGO_ENGINE_IMAGE if stored >= 0.5 else LOGO_ENGINE_SVG


# Admin write path for the Phase 2 settings (T8.2). The admin router
# validates types and ranges before calling this; this only refuses keys
# that are not Phase 2 settings and stores bools as 0/1.
PHASE2_SETTING_KEYS = (
    IMAGE_REGEN_CREDITS_KEY,
    IMAGE_FREE_BATCHES_PER_DAY_KEY,
    IMAGE_QC_MIN_SCORE_KEY,
    SECTION_IMAGE_COUNT_KEY,
    NEW_SITE_GENERATION_CREDITS_KEY,
    DRAFT_EXPIRY_DAYS_KEY,
    ALLOW_PEOPLE_IN_IMAGES_KEY,
    IMAGE_COST_ESTIMATE_USD_KEY,
    HERO_GENERATION_ENABLED_KEY,
    LOGO_ENGINE_KEY,
)


def set_phase2_setting(
    key: str, value: int | float | bool | str, admin_id: uuid.UUID, db: Session | None = None
) -> CostSetting:
    if key not in PHASE2_SETTING_KEYS:
        raise ValueError(f"unknown Phase 2 setting: {key}")
    if key == LOGO_ENGINE_KEY:
        if not isinstance(value, str) or value not in _LOGO_ENGINE_CODES:
            raise ValueError(f"unknown logo engine: {value!r}")
        return _set_value(key, _LOGO_ENGINE_CODES[value], admin_id, db)
    stored = (1.0 if value else 0.0) if isinstance(value, bool) else float(value)
    return _set_value(key, stored, admin_id, db)
