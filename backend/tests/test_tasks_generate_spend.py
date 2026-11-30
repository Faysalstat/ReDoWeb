"""T9.3a: generate_tier_task charges `credits_for_initial_generation(...)`
under the project-scoped `generation_spend:{project}` key -- the old
constant for a redesign, the admin setting for a new site."""

import types
import uuid

import pytest

from app.config import get_settings
from app.services import wallet_service
from app.workers import tasks_generate

PROJECT_ID = "11111111-2222-3333-4444-555555555555"
USER_ID = uuid.UUID("99999999-8888-7777-6666-555555555555")


class _StopAfterSpend(Exception):
    pass


class _FakeQuery:
    def __init__(self, blueprint):
        self.blueprint = blueprint

    def filter(self, *args):
        return self

    def one_or_none(self):
        return self.blueprint


class _FakeSession:
    def __init__(self, project):
        self.project = project
        self.blueprint = types.SimpleNamespace(id=uuid.uuid4(), site_category="business")
        self.added: list = []

    def get(self, model, key):
        return self.project

    def query(self, model):
        return _FakeQuery(self.blueprint)

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        pass

    def close(self):
        pass


def _run(monkeypatch, tmp_path, kind: str) -> list[dict]:
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    project = types.SimpleNamespace(
        id=uuid.UUID(PROJECT_ID), user_id=USER_ID, kind=kind, status="generating", rejection_reason=None
    )
    session = _FakeSession(project)
    spends: list[dict] = []

    def fake_spend(db, **kwargs):
        spends.append(kwargs)

    def stop(*args, **kwargs):
        raise _StopAfterSpend()

    monkeypatch.setattr(tasks_generate, "SessionLocal", lambda: session)
    monkeypatch.setattr(tasks_generate, "check_free_disk_space", lambda: None)
    monkeypatch.setattr(tasks_generate.wallet_service, "spend", fake_spend)
    monkeypatch.setattr(wallet_service.cost_settings_service, "get_new_site_generation_credits", lambda db=None: 7)
    monkeypatch.setattr(tasks_generate.model_config_service, "get_generation_model", stop)
    monkeypatch.setattr(tasks_generate, "_apply_project_status", lambda db, project, failure_reason=None: "failed")
    with pytest.raises(_StopAfterSpend):
        tasks_generate.generate_tier_task(PROJECT_ID, "pro")
    return spends


def test_redesign_spends_the_old_constant_under_the_project_key(monkeypatch, tmp_path):
    spends = _run(monkeypatch, tmp_path, "redesign")
    assert len(spends) == 1
    assert spends[0]["amount"] == wallet_service.GENERATION_SPEND_CREDITS
    assert spends[0]["reason"] == "generation_spend"
    assert spends[0]["idempotency_key"] == f"generation_spend:{PROJECT_ID}"
    assert spends[0]["user_id"] == USER_ID


def test_new_site_spends_the_admin_setting_under_the_same_key(monkeypatch, tmp_path):
    spends = _run(monkeypatch, tmp_path, "new")
    assert len(spends) == 1
    assert spends[0]["amount"] == 7
    assert spends[0]["reason"] == "generation_spend"
    assert spends[0]["idempotency_key"] == f"generation_spend:{PROJECT_ID}"
