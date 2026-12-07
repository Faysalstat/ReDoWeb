"""Phase 2 T3.5: the `image_gen.*` log events of a "Generate logo" run
(docs/LOGGING.md event catalogue): names, the correlation fields
(project_id / tier / run_number / role / model / cost_usd / user_id), the
moderation refusal-rate pair (`moderation_checked` + `refused` with its
source), the usage purposes, and that no line carries the prompt or the
brief text. Uses test_tasks_images' env (fakes for every AI call, SQLite
tables); the switch event `image_gen.applied` is tested in
test_brand_images_router.py. No AI or HTTP calls.
"""

import logging
import types

import pytest

import app.ai.openrouter_client as client_module
from app.ai import image_agent, image_moderation
from app.logging_config import ContextFilter
from app.observability import context as log_context
from app.workers import tasks_images
from tests.test_image_agent import _blueprint
from tests.test_openrouter_images import PNG, _data_url, _documented
from tests.test_tasks_images import (  # noqa: F401  (fixtures)
    PID,
    TIER,
    _fake_batch,
    _run,
    _start,
    _wallet,
    env,
    small_photo_targets,
)

REAL_MODERATE = image_moderation.moderate
BRIEF_TEXTS = ("Harbour Plumbing", "Fast, friendly plumbing repairs")


@pytest.fixture
def logs(caplog):
    caplog.set_level(logging.DEBUG)
    caplog.handler.addFilter(ContextFilter())  # snapshots log_context, as the real handlers do
    return caplog


def _events(caplog, name):
    return [r for r in caplog.records if getattr(r, "event", None) == name]


def _one(caplog, name):
    (record,) = _events(caplog, name)
    return record


def _assert_no_text(caplog, *texts):
    for record in caplog.records:
        blob = record.getMessage() + str(record.__dict__)
        for text in texts:
            assert text not in blob, (getattr(record, "event", None), text)


def _new_site(env, monkeypatch, **answers):
    env.project.kind = "new"
    monkeypatch.setattr(
        tasks_images.draft_service, "load_project_draft", lambda db, project: types.SimpleNamespace(answers=answers)
    )


def _real_moderation(monkeypatch, chat=None):
    def moderate(name, description, notes, *, model):
        return REAL_MODERATE(name, description, notes, model=model, chat=chat or _never_called)

    monkeypatch.setattr(image_moderation, "moderate", moderate)


def _never_called(*a, **kw):
    raise AssertionError("the LLM pre-check must not run after a blocklist hit")


# --- success run ---------------------------------------------------------------------


def test_success_run_events_fields_and_no_prompt_or_brief_text(env, logs):
    _start(env)
    started = _one(logs, "image_gen.run_started")
    assert (started.project_id, started.tier, started.run_number) == (str(PID), TIER, 1)
    assert started.user_id == str(env.user_id)

    assert _run(env, 1)["status"] == "succeeded"

    checked = _one(logs, "image_gen.moderation_checked")
    assert (checked.project_id, checked.tier, checked.run_number) == (str(PID), TIER, 1)
    assert checked.allowed is True and checked.source is None and checked.model == "mod-model"
    assert "cost_usd" in checked.__dict__
    assert _events(logs, "image_gen.refused") == []
    assert _one(logs, "image_gen.run_generating").model == "img-model"

    finished = {r.role: r for r in _events(logs, "image_gen.role_finished")}
    assert set(finished) == {"logo"}  # T11.1: no hero role
    for role, r in finished.items():
        assert (r.project_id, r.tier, r.run_number, r.model, r.qc_model) == (str(PID), TIER, 1, "img-model", "qc-model")
        assert r.cost_usd and r.cost_usd > 0 and r.qc_cost_usd is not None

    # Lines written inside the role threads keep the run's fields + role.
    batches = {r.role: r for r in _events(logs, "image_gen.batch_completed")}
    assert set(batches) == {"logo"}
    for role, r in batches.items():
        assert r.log_context == {"project_id": str(PID), "tier": TIER, "run_number": 1, "role": role}
        assert r.model == "img-model" and r.cost_usd is not None

    run = _one(logs, "image_gen.run_finished")
    assert run.user_id == str(env.user_id) and run.passed == 3 and run.charged is False and run.included is True
    assert _events(logs, "image_gen.charged") == []

    prompts = [image_agent.build_prompt(role, image_agent.brief_from_blueprint(_blueprint(), allow_people=False))
               for role in ("logo", "section")]
    _assert_no_text(logs, *prompts, *BRIEF_TEXTS)
    # The scope ends with the task.
    assert log_context.current() == {}


def test_usage_purposes(env):
    _start(env)
    _run(env, 1)
    by_purpose = {(p, m) for p, m, _ in env.usage}
    assert by_purpose == {("image_moderation", "mod-model"), ("image_generation", "img-model"),
                          ("image_qc", "qc-model")}


# --- moderation refusals ------------------------------------------------------------------


def test_blocklist_refusal_logs_source_term_and_field_never_the_text(env, logs, monkeypatch):
    _new_site(env, monkeypatch, business_name="Nike Running Hub", style_notes="Bold orange swirls")
    _real_moderation(monkeypatch)
    _start(env)

    assert _run(env, 1) == {"status": "refused", "source": "blocklist"}

    checked = _one(logs, "image_gen.moderation_checked")
    assert checked.allowed is False and checked.source == "blocklist" and checked.llm_checked is False
    assert checked.cost_usd is None
    refused = _one(logs, "image_gen.refused")
    assert (refused.project_id, refused.tier, refused.run_number) == (str(PID), TIER, 1)
    assert refused.source == "blocklist" and refused.blocklist_term == "nike" and refused.matched_field == "name"
    assert refused.model == "mod-model" and refused.user_id == str(env.user_id)
    assert env.usage == [] and env.batch_calls == []
    _assert_no_text(logs, "Nike Running Hub", "Bold orange swirls", "Harbour Plumbing")


def test_llm_refusal_logs_source_cost_and_usage_never_the_reason(env, logs, monkeypatch):
    _new_site(env, monkeypatch, business_name="Copycat Coffee", style_notes="make it look exactly like theirs")

    def chat(system, user_text, images, *, model):
        assert model == "mod-model"
        return {"allowed": False, "reason": "imitates SECRET-MODEL-REASON"}, {
            "prompt_tokens": 40, "completion_tokens": 4, "cost": 0.0002}

    _real_moderation(monkeypatch, chat)
    _start(env)

    assert _run(env, 1) == {"status": "refused", "source": "llm"}

    checked = _one(logs, "image_gen.moderation_checked")
    assert checked.allowed is False and checked.source == "llm" and checked.llm_checked is True
    assert checked.cost_usd == pytest.approx(0.0002)
    refused = _one(logs, "image_gen.refused")
    assert refused.source == "llm" and refused.blocklist_term is None and refused.matched_field is None
    assert [(p, m) for p, m, _ in env.usage] == [("image_moderation", "mod-model")]
    _assert_no_text(logs, "SECRET-MODEL-REASON", "Copycat Coffee", "make it look exactly like theirs")


def test_refusal_rate_is_refused_over_checked(env, logs, monkeypatch):
    """Every run logs one moderation_checked; only refusals log refused."""
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))
    _start(env)
    _run(env, 1)  # allowed (the env's default verdict)
    env.moderation = image_moderation.ModerationResult(
        allowed=False, reason=image_moderation.REFUSAL_MESSAGE, source="blocklist",
        blocklist_term="nike", matched_field="description",
    )
    _wallet(env, 2)
    _start(env)
    _run(env, 2)
    assert len(_events(logs, "image_gen.moderation_checked")) == 2
    assert [r.run_number for r in _events(logs, "image_gen.refused")] == [2]


# --- charge / insufficient credits ---------------------------------------------------------


def test_paid_run_logs_charged_with_user_and_credits(env, logs, monkeypatch):
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))
    _start(env)
    _run(env, 1)
    _wallet(env, 5)
    _start(env)
    logs.clear()

    _run(env, 2)

    charged = _one(logs, "image_gen.charged")
    assert (charged.project_id, charged.tier, charged.run_number, charged.credits) == (str(PID), TIER, 2, 2)
    assert charged.user_id == str(env.user_id)
    run = _one(logs, "image_gen.run_finished")
    assert run.charged is True and run.credits == 2 and run.included is False


def test_insufficient_credits_at_settle_logs_the_event_and_no_charge(env, logs, monkeypatch):
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))
    _start(env)
    _run(env, 1)
    _wallet(env, 2)
    _start(env)
    _wallet(env, -2)
    logs.clear()

    assert _run(env, 2)["status"] == "failed"

    event = _one(logs, "image_gen.insufficient_credits")
    assert (event.project_id, event.tier, event.run_number) == (str(PID), TIER, 2)
    assert event.user_id == str(env.user_id) and event.levelno == logging.WARNING
    assert _events(logs, "image_gen.charged") == [] and _events(logs, "image_gen.run_finished") == []


def test_run_failed_carries_the_run_fields(env, logs, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(image_agent, "run_batch", boom)
    _start(env)
    with pytest.raises(RuntimeError):
        _run(env, 1)
    failed = _one(logs, "image_gen.run_failed")
    assert (failed.project_id, failed.tier, failed.run_number) == (str(PID), TIER, 1)


# --- openrouter_client keeps the context in its request threads ---------------------------------


def test_generate_images_request_threads_keep_the_log_context(monkeypatch, logs):
    seen = []

    def fake_chat_completion(payload, timeout=None):
        seen.append(log_context.current())
        return _documented(_data_url(PNG, "image/png"))

    monkeypatch.setattr(client_module, "chat_completion", fake_chat_completion)
    fields = {"project_id": str(PID), "tier": TIER, "run_number": 3, "role": "logo"}
    with log_context.scope(**fields):
        result = client_module.generate_images("a prompt", model="img-model", n=3)

    assert len(result.images) == 3
    assert seen == [fields] * 3
    completed = _one(logs, "image_gen.call_completed")
    assert completed.log_context == fields and completed.model == "img-model"
    assert completed.cost_usd == pytest.approx(0.039 * 3)
