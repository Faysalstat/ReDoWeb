import types

import pytest

from app.config import get_settings
from app.services import cost_settings_service


class _FakeSessionForCostSetting:
    def __init__(self, row):
        self._row = row

    def get(self, _model, _key):
        return self._row


def test_get_generation_cost_alert_usd_uses_db_override_when_present():
    row = types.SimpleNamespace(value=2.5)
    db = _FakeSessionForCostSetting(row)

    assert cost_settings_service.get_generation_cost_alert_usd(db) == 2.5


def test_get_generation_cost_alert_usd_falls_back_to_config_default_when_no_row():
    db = _FakeSessionForCostSetting(None)

    assert (
        cost_settings_service.get_generation_cost_alert_usd(db)
        == get_settings().generation_cost_alert_usd_default
    )


def test_get_usd_per_credit_uses_db_override_when_present():
    row = types.SimpleNamespace(value=0.5)
    db = _FakeSessionForCostSetting(row)

    assert cost_settings_service.get_usd_per_credit(db) == 0.5


def test_get_usd_per_credit_falls_back_to_config_default_when_no_row():
    db = _FakeSessionForCostSetting(None)

    assert cost_settings_service.get_usd_per_credit(db) == get_settings().usd_per_credit_default


def _make_admin(db_session):
    from app.models import User

    admin = User(email="cost-settings-admin@example.com", is_email_verified=True, is_admin=True)
    db_session.add(admin)
    db_session.commit()
    return admin


def test_set_generation_cost_alert_usd_creates_row_when_missing(db_session):
    admin = _make_admin(db_session)

    cost_settings_service.set_generation_cost_alert_usd(3.0, admin.id, db_session)
    db_session.commit()

    assert cost_settings_service.get_generation_cost_alert_usd(db_session) == 3.0


def test_set_generation_cost_alert_usd_updates_existing_row(db_session):
    admin = _make_admin(db_session)
    cost_settings_service.set_generation_cost_alert_usd(3.0, admin.id, db_session)
    db_session.commit()

    cost_settings_service.set_generation_cost_alert_usd(4.5, admin.id, db_session)
    db_session.commit()

    from app.models import CostSetting

    rows = (
        db_session.query(CostSetting)
        .filter(CostSetting.key == cost_settings_service.GENERATION_COST_ALERT_USD_KEY)
        .all()
    )
    assert len(rows) == 1
    assert rows[0].value == 4.5


def test_set_usd_per_credit_creates_row_when_missing(db_session):
    admin = _make_admin(db_session)

    cost_settings_service.set_usd_per_credit(0.75, admin.id, db_session)
    db_session.commit()

    assert cost_settings_service.get_usd_per_credit(db_session) == 0.75


def test_set_usd_per_credit_updates_existing_row(db_session):
    admin = _make_admin(db_session)
    cost_settings_service.set_usd_per_credit(0.75, admin.id, db_session)
    db_session.commit()

    cost_settings_service.set_usd_per_credit(1.25, admin.id, db_session)
    db_session.commit()

    from app.models import CostSetting

    rows = (
        db_session.query(CostSetting)
        .filter(CostSetting.key == cost_settings_service.USD_PER_CREDIT_KEY)
        .all()
    )
    assert len(rows) == 1
    assert rows[0].value == 1.25


# --- Phase 2 settings (T1.2) -------------------------------------------------



_PHASE2_INT_GETTERS = [
    ("get_image_regen_credits", "image_regen_credits_default", 2),
    ("get_image_free_batches_per_day", "image_free_batches_per_day_default", 3),
    ("get_image_qc_min_score", "image_qc_min_score_default", 3),
    ("get_section_image_count", "section_image_count_default", 3),
    ("get_new_site_generation_credits", "new_site_generation_credits_default", 1),
    ("get_draft_expiry_days", "draft_expiry_days_default", 7),
]


@pytest.mark.parametrize("getter,setting,expected", _PHASE2_INT_GETTERS)
def test_phase2_int_getter_falls_back_to_config_default_when_no_row(getter, setting, expected):
    db = _FakeSessionForCostSetting(None)

    value = getattr(cost_settings_service, getter)(db)

    assert value == getattr(get_settings(), setting) == expected
    assert isinstance(value, int)


@pytest.mark.parametrize("getter,_setting,_expected", _PHASE2_INT_GETTERS)
def test_phase2_int_getter_uses_db_override_as_int(getter, _setting, _expected):
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=4.0))

    value = getattr(cost_settings_service, getter)(db)

    assert value == 4
    assert isinstance(value, int)


def test_phase2_int_getter_rounds_fractional_override():
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=2.6))

    assert cost_settings_service.get_image_regen_credits(db) == 3


@pytest.mark.parametrize(
    "getter",
    [
        "get_image_regen_credits",
        "get_image_free_batches_per_day",
        "get_section_image_count",
        "get_new_site_generation_credits",
    ],
)
def test_phase2_count_getters_clamp_negative_override_to_zero(getter):
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=-3.0))

    assert getattr(cost_settings_service, getter)(db) == 0


def test_get_draft_expiry_days_clamps_to_at_least_one_day():
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=0.0))

    assert cost_settings_service.get_draft_expiry_days(db) == 1


@pytest.mark.parametrize("stored,expected", [(0.0, 1), (-2.0, 1), (9.0, 5), (5.0, 5), (1.0, 1)])
def test_get_image_qc_min_score_clamps_to_one_through_five(stored, expected):
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=stored))

    assert cost_settings_service.get_image_qc_min_score(db) == expected


def test_get_allow_people_in_images_defaults_to_false():
    db = _FakeSessionForCostSetting(None)

    assert get_settings().allow_people_in_images_default == 0
    assert cost_settings_service.get_allow_people_in_images(db) is False


@pytest.mark.parametrize("stored,expected", [(1.0, True), (0.0, False)])
def test_get_allow_people_in_images_uses_db_override(stored, expected):
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=stored))

    assert cost_settings_service.get_allow_people_in_images(db) is expected


def test_get_image_cost_estimate_usd_falls_back_to_config_default_when_no_row():
    db = _FakeSessionForCostSetting(None)

    assert cost_settings_service.get_image_cost_estimate_usd(db) == get_settings().image_cost_estimate_usd_default
    assert get_settings().image_cost_estimate_usd_default == 0.05


def test_get_image_cost_estimate_usd_uses_db_override_when_present():
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=0.12))

    assert cost_settings_service.get_image_cost_estimate_usd(db) == 0.12


def test_get_image_cost_estimate_usd_clamps_negative_override_to_zero():
    db = _FakeSessionForCostSetting(types.SimpleNamespace(value=-1.0))

    assert cost_settings_service.get_image_cost_estimate_usd(db) == 0.0


def test_phase2_getter_reads_real_cost_settings_row(db_session):
    admin = _make_admin(db_session)
    cost_settings_service._set_value(
        cost_settings_service.IMAGE_REGEN_CREDITS_KEY, 5.0, admin.id, db_session
    )
    db_session.commit()

    assert cost_settings_service.get_image_regen_credits(db_session) == 5
    # Other keys are unaffected and keep their defaults.
    assert cost_settings_service.get_image_free_batches_per_day(db_session) == 3
