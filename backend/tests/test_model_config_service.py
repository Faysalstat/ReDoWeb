import types
import uuid
from datetime import datetime, timezone

from app.config import get_settings
from app.services import model_config_service


class _FakeTierRow:
    def __init__(self, key, generation_model):
        self.key = key
        self.label = key
        self.is_active = True
        self.sort_order = 1
        self.download_credit_cost = 1
        self.generation_model = generation_model
        self.updated_at = datetime.now(timezone.utc)
        self.updated_by_admin_id = None


class _FakeSessionForTier:
    def __init__(self, row):
        self._row = row

    def scalar(self, _query):
        return self._row


class _FakeSessionForAISetting:
    def __init__(self, row):
        self._row = row

    def get(self, _model, _key):
        return self._row


def test_get_generation_model_uses_tier_override_when_set():
    db = _FakeSessionForTier(_FakeTierRow("pro", "anthropic/claude-opus-5"))

    assert model_config_service.get_generation_model("pro", db) == "anthropic/claude-opus-5"


def test_get_generation_model_falls_back_to_config_default_when_tier_has_no_override():
    db = _FakeSessionForTier(_FakeTierRow("pro", None))

    assert model_config_service.get_generation_model("pro", db) == get_settings().generation_model


def test_get_generation_model_falls_back_to_config_default_when_tier_missing():
    db = _FakeSessionForTier(None)

    assert model_config_service.get_generation_model("unknown-tier", db) == get_settings().generation_model


def test_get_vision_model_uses_db_override_when_present():
    row = types.SimpleNamespace(model_name="anthropic/claude-opus-5")
    db = _FakeSessionForAISetting(row)

    assert model_config_service.get_vision_model(db) == "anthropic/claude-opus-5"


def test_get_vision_model_falls_back_to_config_default_when_no_row():
    db = _FakeSessionForAISetting(None)

    assert model_config_service.get_vision_model(db) == get_settings().vision_model


def _make_admin(db_session):
    from app.models import User

    admin = User(email="model-config-admin@example.com", is_email_verified=True, is_admin=True)
    db_session.add(admin)
    db_session.commit()
    return admin


def test_set_vision_model_creates_row_when_missing(db_session):
    admin = _make_admin(db_session)

    setting = model_config_service.set_vision_model("openai/gpt-4o-mini", admin.id, db_session)
    db_session.commit()

    assert setting.model_name == "openai/gpt-4o-mini"
    assert setting.updated_by_admin_id == admin.id
    assert model_config_service.get_vision_model(db_session) == "openai/gpt-4o-mini"


def test_set_vision_model_updates_existing_row(db_session):
    admin = _make_admin(db_session)
    model_config_service.set_vision_model("openai/gpt-4o-mini", admin.id, db_session)
    db_session.commit()

    model_config_service.set_vision_model("anthropic/claude-opus-5", admin.id, db_session)
    db_session.commit()

    from app.models import AIModelSetting

    rows = db_session.query(AIModelSetting).filter(AIModelSetting.key == "vision_model").all()
    assert len(rows) == 1
    assert rows[0].model_name == "anthropic/claude-opus-5"


# --- Phase 2 image models (T1.2) --------------------------------------------


class _FakeSessionByKey:
    """Returns a row per ai_model_settings key, so fallbacks between keys
    can be tested."""

    def __init__(self, rows: dict):
        self._rows = rows

    def get(self, _model, key):
        name = self._rows.get(key)
        return types.SimpleNamespace(model_name=name) if name is not None else None


def test_get_image_model_falls_back_to_config_default_when_no_row():
    db = _FakeSessionByKey({})

    assert model_config_service.get_image_model(db) == get_settings().image_model
    assert get_settings().image_model == "google/gemini-2.5-flash-image"


def test_get_image_model_uses_db_override_when_present():
    db = _FakeSessionByKey({model_config_service.IMAGE_MODEL_KEY: "openai/gpt-image-1"})

    assert model_config_service.get_image_model(db) == "openai/gpt-image-1"


def test_get_image_qc_model_uses_db_override_when_present():
    db = _FakeSessionByKey(
        {
            model_config_service.IMAGE_QC_MODEL_KEY: "openai/gpt-4o-mini",
            model_config_service.VISION_MODEL_KEY: "some/vision-model",
        }
    )

    assert model_config_service.get_image_qc_model(db) == "openai/gpt-4o-mini"


def test_get_image_qc_model_falls_back_to_config_vision_model_by_default():
    db = _FakeSessionByKey({})

    assert get_settings().image_qc_model is None
    assert model_config_service.get_image_qc_model(db) == get_settings().vision_model


def test_get_image_qc_model_falls_back_to_vision_model_db_override():
    db = _FakeSessionByKey({model_config_service.VISION_MODEL_KEY: "some/vision-model"})

    assert model_config_service.get_image_qc_model(db) == "some/vision-model"


def test_get_image_qc_model_prefers_config_value_over_vision_model(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "image_qc_model", "config/qc-model")
    db = _FakeSessionByKey({model_config_service.VISION_MODEL_KEY: "some/vision-model"})

    assert model_config_service.get_image_qc_model(db) == "config/qc-model"


def test_image_model_getters_read_real_rows(db_session):
    from app.models import AIModelSetting

    db_session.add(AIModelSetting(key=model_config_service.IMAGE_MODEL_KEY, model_name="db/image-model"))
    db_session.commit()

    assert model_config_service.get_image_model(db_session) == "db/image-model"
    assert model_config_service.get_image_qc_model(db_session) == get_settings().vision_model
