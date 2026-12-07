"""Phase 2 T10.4: the image run task with the M10 defaults: the SVG logo
engine (logo_engine="svg"), no hero role (AI hero generation was removed in
T11.1), the saved logo brief, "Generate 3 more" concepts, and the image engine's
added Pillow lockup. Reuses test_tasks_images' env (SQLite tables, fakes for
moderation / image model / QC); the SVG agent runs for real with a fake
chat. No AI or HTTP calls."""

import logging

import pytest
from PIL import Image

from app.ai import image_agent
from app.ai.logo_svg import agent as logo_agent
from app.models import BrandBrief
from app.services import brand_images_service, cost_settings_service, image_credit_service, model_config_service
from app.workers import tasks_images
from tests.test_logo_svg_agent import CONCEPTS, FakeChat
from tests.test_image_batch import FakeQc
from tests.test_tasks_images import (  # noqa: F401  (fixtures)
    PID,
    TIER,
    _balance,
    _regen,
    _rows,
    _run,
    _start,
    _wallet,
    env,
    small_photo_targets,
)


@pytest.fixture
def svg_env(env, monkeypatch):
    monkeypatch.setattr(cost_settings_service, "get_logo_engine", lambda db=None: "svg")
    monkeypatch.setattr(model_config_service, "get_logo_model", lambda tier, db=None: f"logo-model-{tier}")
    env.chat = FakeChat()
    env.svg_qc = FakeQc()
    env.svg_calls = []
    real = logo_agent.run_svg_logo_batch

    def run_svg(brief, **kw):
        env.svg_calls.append({"brief": brief, **kw})
        return real(brief, chat=env.chat, qc=env.svg_qc, **kw)

    monkeypatch.setattr(logo_agent, "run_svg_logo_batch", run_svg)
    return env


def test_default_run_is_svg_logo_only_and_included(svg_env, caplog):
    caplog.set_level(logging.DEBUG)
    quote = _start(svg_env)
    assert quote.included

    result = _run(svg_env, 1)

    assert result["status"] == "succeeded" and result["passed"] == 3
    rows = _rows(svg_env, 1)
    assert set(rows) == {"logo"}  # no hero row (T11.1)
    logo = rows["logo"]
    assert logo.status == "succeeded" and logo.is_free and logo.charged_credits == 0
    assert svg_env.batch_calls == []  # run_batch (image model) never called
    (call,) = svg_env.svg_calls
    assert call["model"] == f"logo-model-{TIER}" and call["qc_model"] == "qc-model" and call["n"] == 3
    assert call["rel_dir"] == f"brand_candidates/{TIER}/1" and call["id_prefix"] == "r1"
    assert call["previous_concepts"] == []
    assert len(logo.candidates) == 3
    for c in logo.candidates:
        assert c["concept"] in CONCEPTS and c["path"] == c["variants"]["symbol_png"]
        for key in ("lockup_light_png", "lockup_dark_png", "lockup_light_svg", "symbol_svg"):
            assert (svg_env.root / c["variants"][key]).is_file()
    assert _regen(svg_env) == [] and _balance(svg_env) == 0
    # Usage: the SVG agent's text calls as image_generation under the logo model.
    purposes = sorted((p, m) for p, m, _ in svg_env.usage)
    assert purposes == [("image_generation", f"logo-model-{TIER}"), ("image_moderation", "mod-model"),
                        ("image_qc", "qc-model")]
    (finished,) = [r for r in caplog.records if getattr(r, "event", None) == "image_gen.role_finished"]
    assert finished.model == f"logo-model-{TIER}" and finished.role == "logo"
    # No prompt, concept or brief text in any log line.
    for record in caplog.records:
        blob = record.getMessage() + str(record.__dict__)
        for text in ("Harbour Plumbing", CONCEPTS[0], "Logo design principles", "Fast, friendly plumbing"):
            assert text not in blob, getattr(record, "event", None)


def test_generate_3_more_passes_previous_concepts_and_is_charged(svg_env):
    _start(svg_env)
    _run(svg_env, 1)
    first = sorted(c["concept"] for c in _rows(svg_env, 1)["logo"].candidates)
    _wallet(svg_env, 2)
    quote = _start(svg_env)
    assert quote.run_number == 2 and quote.credits == 2

    assert _run(svg_env, 2)["status"] == "succeeded"

    assert sorted(svg_env.svg_calls[1]["previous_concepts"]) == first
    user = svg_env.chat.of("concepts")[1]["payload"]["messages"][1]["content"]
    assert all(concept in user for concept in first)
    (txn,) = _regen(svg_env)
    assert txn.amount == -2 and _balance(svg_env) == 0


def test_failed_svg_logo_is_free_and_keeps_the_included_run(svg_env):
    svg_env.svg_qc = FakeQc(False, False, False)
    _start(svg_env)
    assert _run(svg_env, 1)["status"] == "failed"
    rows = _rows(svg_env, 1)
    assert set(rows) == {"logo"} and rows["logo"].status == "failed"
    assert rows["logo"].charged_credits == 0 and not rows["logo"].is_free
    with svg_env.factory() as db:
        assert image_credit_service.quote_run(db, svg_env.project, TIER).included is True
    # The paid calls are still recorded.
    assert sorted(p for p, _, _ in svg_env.usage) == ["image_generation", "image_moderation", "image_qc"]


def test_saved_logo_brief_drives_the_logo_and_moderation(svg_env):
    with svg_env.factory() as db:
        db.add(BrandBrief(project_id=PID, brand_name="Northwind Pipes", logo_idea="a compass made of pipes"))
        db.commit()
    _start(svg_env)
    _run(svg_env, 1)

    (mod,) = svg_env.moderation_calls
    assert mod["name"] == "Northwind Pipes"
    brief = svg_env.svg_calls[0]["brief"]
    assert brief.brand_name == "Northwind Pipes" and brief.logo_idea == "a compass made of pipes"
    user = svg_env.chat.of("concepts")[0]["payload"]["messages"][1]["content"]
    assert "a compass made of pipes" in user and "variation on the owner's logo idea" in user


def test_moderation_description_covers_the_logo_idea(svg_env, monkeypatch):
    seen = {}

    def moderate(name, description, notes, *, model):
        seen.update(name=name, description=description)
        return svg_env.moderation

    monkeypatch.setattr(tasks_images.image_moderation, "moderate", moderate)
    with svg_env.factory() as db:
        db.add(BrandBrief(project_id=PID, brand_name="Northwind Pipes", logo_idea="a compass"))
        db.commit()
    _start(svg_env)
    _run(svg_env, 1)
    assert seen["name"] == "Northwind Pipes" and "a compass" in seen["description"]
    assert "Harbour Plumbing" in seen["description"]  # the replaced blueprint name is still checked


def test_image_engine_unchanged_plus_pillow_lockup(svg_env, monkeypatch):
    monkeypatch.setattr(cost_settings_service, "get_logo_engine", lambda db=None: "image")
    _start(svg_env)
    assert _run(svg_env, 1)["status"] == "succeeded"

    assert svg_env.svg_calls == []
    (call,) = svg_env.batch_calls
    assert call["role"] == "logo" and call["model"] == "img-model" and "engine" not in call
    rows = _rows(svg_env, 1)
    assert set(rows) == {"logo"}
    for c in rows["logo"].candidates:
        assert set(c) == {"id", "path", "passed", "qc", "variants"}
        assert c["variants"]["symbol_png"] == c["path"]
        for theme in ("light", "dark"):
            with Image.open(svg_env.root / c["variants"][f"lockup_{theme}_png"]) as img:
                assert img.mode == "RGBA" and img.width > img.height  # mark + name
    assert sorted((p, m) for p, m, _ in svg_env.usage) == [
        ("image_generation", "img-model"), ("image_moderation", "mod-model"), ("image_qc", "qc-model")]


def test_image_engine_logo_prompt_takes_the_saved_brief(svg_env, monkeypatch):
    """T10.7b (FR-P2-56): the brand name as context and the sanitised logo
    idea; the fixed clauses (no text) still come last."""
    monkeypatch.setattr(cost_settings_service, "get_logo_engine", lambda db=None: "image")
    with svg_env.factory() as db:
        db.add(BrandBrief(project_id=PID, brand_name="Northwind Pipes",
                          logo_idea='a compass\nmade of "pipes"\x07 ' + "x" * 400))
        db.commit()
    _start(svg_env)
    assert _run(svg_env, 1)["status"] == "succeeded"

    prompt = svg_env.generate.calls[0]["prompt"]
    assert '"Northwind Pipes"' in prompt
    idea = image_agent.sanitize_text('a compass\nmade of "pipes"\x07 ' + "x" * 400, image_agent.MAX_LOGO_IDEA_CHARS)
    assert f'idea for the symbol: "{idea}".' in prompt and "\n" not in prompt and "\x07" not in prompt
    assert len(idea) == image_agent.MAX_LOGO_IDEA_CHARS
    assert prompt.endswith(" ".join(image_agent.fixed_clauses("logo", allow_people=False)))
    assert "draw the name" not in prompt.lower() and "with the name" not in prompt.lower()


def test_pillow_lockup_failure_keeps_the_candidate(svg_env, monkeypatch):
    monkeypatch.setattr(cost_settings_service, "get_logo_engine", lambda db=None: "image")

    def broken(*a, **kw):
        raise OSError("disk")

    monkeypatch.setattr(image_agent.image_postprocess, "render_logo_full", broken)
    _start(svg_env)
    assert _run(svg_env, 1)["status"] == "succeeded"
    for c in _rows(svg_env, 1)["logo"].candidates:
        assert "variants" not in c


def test_new_site_svg_run_is_logo_plus_sections_and_charges_the_logo_only(svg_env, monkeypatch):
    """T11.1: a new site's run is the SVG logo + the section images (no
    hero); only the logo pass counts as `passed` (sections are a bonus)."""
    import types

    from tests.test_image_batch import FakeGenerate, photo_bytes

    svg_env.project.kind = "new"
    monkeypatch.setattr(
        tasks_images.draft_service, "load_project_draft",
        lambda db, project: types.SimpleNamespace(answers={"business_name": "Acme"}),
    )
    monkeypatch.setattr(tasks_images, "generate_images", FakeGenerate(default=photo_bytes))
    _start(svg_env)

    result = _run(svg_env, 1)

    assert result["passed"] == 3
    rows = _rows(svg_env, 1)
    assert set(rows) == {"logo", "section"} and rows["section"].status == "succeeded"
    assert [c["role"] for c in svg_env.batch_calls] == ["section"]
    assert len(svg_env.svg_calls) == 1
    assert sum(r.charged_credits for r in rows.values()) == 0 and _regen(svg_env) == []


def test_previous_concepts_reads_the_last_runs_only(svg_env):
    with svg_env.factory() as db:
        for run in (1, 2, 3, 4):
            from app.models import ImageBatch

            db.add(ImageBatch(user_id=svg_env.user_id, project_id=PID, tier=TIER, run_number=run, role="logo",
                              status="succeeded", candidates=[{"id": f"x{run}", "concept": f"idea {run}"},
                                                              {"id": f"y{run}"}, "junk"]))
            db.add(ImageBatch(user_id=svg_env.user_id, project_id=PID, tier=TIER, run_number=run, role="hero",
                              status="succeeded", candidates=[{"id": "h", "concept": "hero idea"}]))
        db.commit()
        assert tasks_images._previous_concepts(db, PID, TIER, 5) == ["idea 4", "idea 3", "idea 2"]
        assert tasks_images._previous_concepts(db, PID, TIER, 1) == []
        assert brand_images_service.run_roles(db, "redesign") == ["logo"]
