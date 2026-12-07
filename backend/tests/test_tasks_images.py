"""Phase 2 T3.12: workers/tasks_images.run_brand_images_task and
brand_swap_service.apply_section_images (PRD-phase2 R2 FR-P2-47/48/51).

No AI or HTTP calls: moderation, the image model and QC are fakes (the
real image_agent.run_batch runs with T2.4's FakeGenerate / FakeQc, so the
candidates really go through process_generated_image). image_batches and
the ledger are real SQLite tables; Project is Postgres-only, so the task's
_load_project hook and image_credit_service's project lock serve a
stand-in.
"""

import json
import logging
import types
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai import image_agent, image_moderation
from app.db.base import Base
from app.models import BrandBrief, CostSetting, CreditTransaction, CreditWallet, ImageBatch, User
from app.services import (
    brand_images_service,
    brand_swap_service,
    cost_settings_service,
    image_credit_service,
    model_config_service,
    tier_actions_service,
    token_usage_service,
    wallet_service,
)
from app.services.brand_swap_service import BrandSwapError
from app.workers import tasks_images
from tests.test_image_agent import _blueprint
from tests.test_image_batch import FakeGenerate, FakeQc, logo_bytes, photo_bytes

PID = uuid.UUID("abcdef12-3456-4789-8abc-def123456789")
TIER = "pro"
_REAL_RECORD_USAGE = token_usage_service.record_usage
NEW_INDEX = (
    '<html><head></head><body><span data-rdw="logo">Acme</span>'
    '<section data-rdw="hero" class="bg-gradient"><h1>Hi</h1></section>'
    '<div data-rdw="section-1" class="slot"></div><div data-rdw="section-2" class="slot"></div>'
    "</body></html>"
)


@pytest.fixture(autouse=True)
def small_photo_targets(monkeypatch):
    monkeypatch.setitem(image_agent.PHOTO_TARGETS, "section", ((200, 150), 75))


@pytest.fixture
def env(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine,
        tables=[User.__table__, CreditWallet.__table__, CreditTransaction.__table__, CostSetting.__table__,
                ImageBatch.__table__, BrandBrief.__table__],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        user = User(email="me@example.com", is_email_verified=True)
        db.add(user)
        db.commit()
        user_id = user.id

    state = types.SimpleNamespace(
        factory=factory,
        user_id=user_id,
        project=types.SimpleNamespace(
            id=PID, user_id=user_id, deleted_at=None, kind="redesign", status="ready",
            updated_at=datetime.now(timezone.utc) - timedelta(days=2),
        ),
        root=tmp_path / "projects" / str(PID),
        usage=[],
        moderation=image_moderation.ModerationResult(
            allowed=True, reason=None, source=None, llm_checked=True,
            usage={"prompt_tokens": 30, "completion_tokens": 3},
        ),
        moderation_calls=[],
        blocked=False,
        batch_calls=[],
        generate=FakeGenerate(default=logo_bytes),
        qc=FakeQc(),
    )
    monkeypatch.setattr(tasks_images, "SessionLocal", factory)
    monkeypatch.setattr(tasks_images, "_load_project", lambda db, pid: state.project if pid == PID else None)
    monkeypatch.setattr(image_credit_service, "_lock_project", lambda db, pid: state.project)
    monkeypatch.setattr(model_config_service, "get_image_model", lambda db=None: "img-model")
    monkeypatch.setattr(model_config_service, "get_image_qc_model", lambda db=None: "qc-model")
    monkeypatch.setattr(model_config_service, "get_vision_model", lambda db=None: "mod-model")
    monkeypatch.setattr(brand_images_service, "switch_blocked", lambda db, project, tier, now: state.blocked)
    # T10.4: these tests cover the image engine (their pre-M10 behaviour).
    # The default svg engine is covered in test_logo_svg_run.py. Since T11.1
    # a run has no hero role.
    monkeypatch.setattr(cost_settings_service, "get_logo_engine", lambda db=None: "image")

    def moderate(name, description, notes, *, model):
        state.moderation_calls.append({"name": name, "notes": notes, "model": model})
        return state.moderation

    monkeypatch.setattr(image_moderation, "moderate", moderate)
    monkeypatch.setattr(
        token_usage_service, "record_usage",
        lambda db, **kw: state.usage.append((kw["purpose"], kw["model_name"], kw["prompt_tokens"])),
    )

    real_run_batch = image_agent.run_batch
    real_generate = tasks_images._generate

    # The batches run in pool threads: fakes there never touch the shared
    # SQLite connection. Row state is observed from the task's own thread,
    # just before the parallel generation starts.
    def generate(db, project, brief, tier, run_number, roles, project_root, ctx):
        with factory() as other:
            state.statuses_during_generation = {
                r.role: r.status for r in other.query(ImageBatch).all() if r.run_number == run_number
            }
        return real_generate(db, project, brief, tier, run_number, roles, project_root, ctx)

    monkeypatch.setattr(tasks_images, "_generate", generate)

    def run_batch(role, brief, **kw):
        state.batch_calls.append({"role": role, **kw})
        if "generate" not in kw:
            kw["generate"] = state.generate
        return real_run_batch(role, brief, qc=state.qc, **kw)

    monkeypatch.setattr(image_agent, "run_batch", run_batch)

    state.root.mkdir(parents=True)
    (state.root / "blueprint").mkdir()
    (state.root / "blueprint" / "blueprint.json").write_text(_blueprint().model_dump_json(), encoding="utf-8")
    (state.root / "metadata.json").write_text("{}", encoding="utf-8")
    (state.root / "generated" / TIER).mkdir(parents=True)
    (state.root / "generated" / TIER / "index.html").write_text("<html><body></body></html>", encoding="utf-8")
    _wallet(state, 60)
    with factory() as db:
        wallet_service.spend(db, user_id, 60, "download_spend", idempotency_key=wallet_service.download_spend_key(PID, TIER))
        db.commit()
    yield state
    get_settings.cache_clear()


def _wallet(state, add):
    with state.factory() as db:
        wallet_service.get_or_create_wallet(db, state.user_id).balance += add
        db.commit()


def _balance(state):
    with state.factory() as db:
        return wallet_service.get_or_create_wallet(db, state.user_id).balance


def _start(state):
    with state.factory() as db:
        quote = image_credit_service.start_run(
            db, project=state.project, tier=TIER, user_id=state.user_id,
            roles=brand_images_service.run_roles(db, state.project.kind),
        )
        db.commit()
        return quote


def _rows(state, run_number):
    with state.factory() as db:
        rows = db.query(ImageBatch).filter(ImageBatch.run_number == run_number).all()
        return {r.role: r for r in rows}


def _regen(state):
    with state.factory() as db:
        return db.query(CreditTransaction).filter(CreditTransaction.reason == "image_regen").all()


def _run(state, run_number):
    return tasks_images.run_brand_images_task(str(PID), TIER, run_number)


def _fake_batch(status, passed=1):
    def fake(role, brief, *, n, rel_dir, id_prefix, project_root, **_):
        result = image_agent.BatchResult(role=role, requested=n, status=status, generation_calls=1, qc_calls=1)
        for slot in range(passed if status == "succeeded" else 0):
            name = f"{id_prefix}-{role}-{slot}a-{uuid.uuid4().hex[:12]}"
            folder = project_root / rel_dir
            folder.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (40, 30), (1, 2, 3)).save(folder / f"{name}.png")
            result.candidates.append(image_agent.Candidate(
                id=name, role=role, path=f"{rel_dir}/{name}.png", slot=slot, attempt=1, qc={"score_1_5": 4}))
        return result
    return fake


# --- success ------------------------------------------------------------------------


def test_included_run_succeeds_free_with_candidates_on_disk(env, caplog):
    quote = _start(env)
    assert quote.included and quote.credits == 0
    caplog.set_level(logging.INFO)

    result = _run(env, 1)

    assert result["status"] == "succeeded"
    rows = _rows(env, 1)
    assert set(rows) == {"logo"}  # T11.1: no hero row
    for role, row in rows.items():
        assert row.status == "succeeded" and row.finished_at is not None
        assert row.is_free is True and row.charged_credits == 0
        assert len(row.candidates) == 3
        for c in row.candidates:
            assert c["path"].startswith(f"brand_candidates/{TIER}/1/") and c["id"].startswith(f"r1-{role}-")
            assert set(c["qc"]) == set(image_agent.USER_SAFE_QC_KEYS)  # no notes / model / errors
            with Image.open(env.root / c["path"]) as img:
                assert img.format == "PNG"
            assert brand_swap_service.resolve_candidate_path(env.root, row, c["id"], tier=TIER, role=role)
    assert _regen(env) == [] and _balance(env) == 0
    # Status transitions: rows were running while the agent generated.
    assert env.statuses_during_generation == {"logo": "running"}
    assert [c["role"] for c in env.batch_calls] == ["logo"]
    call = next(c for c in env.batch_calls if c["role"] == "logo")
    assert call["rel_dir"] == f"brand_candidates/{TIER}/1" and call["id_prefix"] == "r1" and call["n"] == 3
    assert call["model"] == "img-model" and call["qc_model"] == "qc-model"
    # Usage per purpose.
    purposes = sorted((p, m) for p, m, _ in env.usage)
    assert purposes == sorted([("image_moderation", "mod-model"), ("image_generation", "img-model"),
                               ("image_qc", "qc-model")])
    # Logs: image_gen.* with the correlation fields, never the prompt.
    finished = [r for r in caplog.records if getattr(r, "event", None) == "image_gen.role_finished"]
    assert {r.role for r in finished} == {"logo"}
    for r in finished:
        assert (r.project_id, r.tier, r.run_number, r.model) == (str(PID), TIER, 1, "img-model")
        assert r.cost_usd is not None
    prompt = image_agent.build_prompt("logo", image_agent.brief_from_blueprint(_blueprint(), allow_people=False))
    assert not any(prompt in r.getMessage() or prompt in str(r.__dict__) for r in caplog.records)
    # The logo is not auto-applied.
    assert not (env.root / "generated" / TIER / "images").exists()


def test_a_legacy_queued_hero_row_is_not_generated_and_never_charged(env):
    """T11.1: a hero row queued before AI hero generation was removed is
    skipped (failed, "role not generated"); the logo still runs."""
    _start(env)
    with env.factory() as db:
        db.add(ImageBatch(user_id=env.user_id, project_id=PID, tier=TIER, run_number=1, quoted_credits=0,
                          role="hero", status="queued"))
        db.commit()

    assert _run(env, 1)["status"] == "succeeded"

    rows = _rows(env, 1)
    assert [c["role"] for c in env.batch_calls] == ["logo"]
    assert rows["logo"].status == "succeeded" and len(rows["logo"].candidates) == 3
    assert rows["hero"].status == "failed" and rows["hero"].error == "role not generated"
    assert rows["hero"].candidates == [] and rows["hero"].charged_credits == 0
    assert _regen(env) == []


def test_run_2_is_charged_per_the_quote(env, monkeypatch):
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))
    _start(env)
    _run(env, 1)
    _wallet(env, 5)
    quote = _start(env)
    assert quote.run_number == 2 and quote.credits == 2

    assert _run(env, 2)["status"] == "succeeded"

    (txn,) = _regen(env)
    assert txn.amount == -2 and txn.idempotency_key == f"image_regen:{PID}:{TIER}:2"
    rows = _rows(env, 2)
    assert sum(r.charged_credits for r in rows.values()) == 2 and not any(r.is_free for r in rows.values())
    assert _balance(env) == 3


@pytest.mark.parametrize("status", ["failed", "refused"])
def test_empty_or_model_refused_run_is_free_and_keeps_the_included_run(env, monkeypatch, status):
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch(status))
    _start(env)
    assert _run(env, 1)["status"] == "failed"
    assert {r.status for r in _rows(env, 1).values()} == {status}
    assert all(r.charged_credits == 0 and not r.is_free for r in _rows(env, 1).values())
    with env.factory() as db:
        assert image_credit_service.quote_run(db, env.project, TIER).included is True
    assert _regen(env) == []


@pytest.mark.parametrize("source", ["blocklist", "llm"])
def test_moderation_refusal_refuses_every_row_without_an_image_call(env, caplog, source):
    env.moderation = image_moderation.ModerationResult(
        allowed=False, reason=image_moderation.REFUSAL_MESSAGE, source=source, detail="internal",
        llm_checked=source == "llm", usage={"prompt_tokens": 9} if source == "llm" else {},
    )
    caplog.set_level(logging.INFO)
    _start(env)

    assert _run(env, 1) == {"status": "refused", "source": source}

    assert {r.status for r in _rows(env, 1).values()} == {"refused"}
    assert env.batch_calls == [] and _regen(env) == []
    (refused,) = [r for r in caplog.records if getattr(r, "event", None) == "image_gen.refused"]
    assert refused.source == source and refused.run_number == 1 and refused.tier == TIER
    assert [p for p, _, _ in env.usage] == (["image_moderation"] if source == "llm" else [])
    with env.factory() as db:
        assert image_credit_service.quote_run(db, env.project, TIER).included is True


def test_insufficient_balance_at_settle_fails_the_run_uncharged(env, monkeypatch):
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))
    _start(env)
    _run(env, 1)
    _wallet(env, 2)
    _start(env)
    _wallet(env, -2)  # spent elsewhere while the run was queued
    env.usage.clear()

    assert _run(env, 2)["status"] == "failed"

    rows = _rows(env, 2)
    assert {r.status for r in rows.values()} == {"failed"}
    assert all(r.error == tasks_images.INSUFFICIENT_ERROR and r.charged_credits == 0 for r in rows.values())
    assert _regen(env) == [] and _balance(env) == 0
    assert not (env.root / "brand_candidates" / TIER / "2").exists()
    # The rollback doesn't lose the record of the paid calls.
    assert sorted(p for p, _, _ in env.usage) == ["image_generation", "image_moderation", "image_qc"]


def test_exception_after_generation_still_records_usage(env, monkeypatch):
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))

    def broken_settle(*a, **kw):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(image_credit_service, "settle_run", broken_settle)
    _start(env)
    with pytest.raises(RuntimeError):
        _run(env, 1)
    assert {r.status for r in _rows(env, 1).values()} == {"failed"}
    assert sorted(p for p, _, _ in env.usage) == ["image_generation", "image_moderation", "image_qc"]


def test_one_role_raising_still_records_the_other_roles_usage(env, monkeypatch):
    _new_site(env, monkeypatch)
    fake = _fake_batch("succeeded")

    def section_raises(role, brief, **kw):
        if role == "section":
            raise RuntimeError("section exploded")
        return fake(role, brief, **kw)

    monkeypatch.setattr(image_agent, "run_batch", section_raises)
    _start(env)
    with pytest.raises(RuntimeError):
        _run(env, 1)
    assert {r.status for r in _rows(env, 1).values()} == {"failed"} and _regen(env) == []
    assert sorted(p for p, _, _ in env.usage) == ["image_generation", "image_moderation", "image_qc"]


def _fake_by_role(statuses):
    fakes = {role: _fake_batch(status) for role, status in statuses.items()}

    def fake(role, brief, **kw):
        return fakes[role](role, brief, **kw)

    return fake


def test_unhandled_exception_fails_the_rows_and_reraises(env, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(image_agent, "run_batch", boom)
    _start(env)
    with pytest.raises(RuntimeError):
        _run(env, 1)
    rows = _rows(env, 1)
    assert {r.status for r in rows.values()} == {"failed"}
    assert all(r.error == tasks_images.FAILED_ERROR and r.charged_credits == 0 for r in rows.values())
    assert _regen(env) == []


def test_missing_blueprint_fails_queued_rows(env):
    (env.root / "blueprint" / "blueprint.json").unlink()
    _start(env)
    with pytest.raises(OSError):
        _run(env, 1)
    assert {r.status for r in _rows(env, 1).values()} == {"failed"}


def test_a_run_no_longer_queued_is_skipped(env):
    _start(env)
    with env.factory() as db:
        image_credit_service.expire_stale_runs(db, PID, TIER, datetime.now(timezone.utc) + timedelta(hours=2))
        db.commit()
    assert _run(env, 1) == {"status": "skipped"}
    assert env.batch_calls == [] and env.moderation_calls == []
    assert {r.status for r in _rows(env, 1).values()} == {"failed"}


def test_a_run_expired_while_running_is_never_settled(env, monkeypatch):
    monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))
    generate = tasks_images._generate

    def generate_then_expire(db, *args):
        # On the task's thread, after the pool finished: a concurrent
        # start_run expired the run meanwhile.
        result = generate(db, *args)
        with env.factory() as other:
            for row in other.query(ImageBatch).all():
                row.status = "failed"
            other.commit()
        return result

    monkeypatch.setattr(tasks_images, "_generate", generate_then_expire)
    _start(env)
    assert _run(env, 1) == {"status": "skipped"}
    assert {r.status for r in _rows(env, 1).values()} == {"failed"}
    assert all(r.candidates is None for r in _rows(env, 1).values())
    # The paid calls are still recorded.
    assert sorted(p for p, _, _ in env.usage) == ["image_generation", "image_moderation", "image_qc"]
    assert not (env.root / "brand_candidates" / TIER / "1").exists()


# --- new sites: section images --------------------------------------------------------


def _new_site(env, monkeypatch):
    env.project.kind = "new"
    (env.root / "metadata.json").write_text(json.dumps({"kind": "new"}), encoding="utf-8")
    (env.root / "generated" / TIER / "index.html").write_text(NEW_INDEX, encoding="utf-8")
    monkeypatch.setattr(
        tasks_images.draft_service, "load_project_draft",
        lambda db, project: types.SimpleNamespace(answers={"business_name": "Acme", "style_notes": "calm blues"}),
    )


def test_new_site_run_makes_sections_and_auto_applies_them(env, monkeypatch):
    _new_site(env, monkeypatch)
    timeouts = []

    def section_generate(prompt, *, model, n, aspect_ratio=None, timeout=None):
        timeouts.append(timeout)
        return FakeGenerate(default=photo_bytes)(prompt, model=model, n=n, aspect_ratio=aspect_ratio)

    monkeypatch.setattr(tasks_images, "generate_images", section_generate)
    _start(env)

    result = _run(env, 1)

    rows = _rows(env, 1)
    assert set(rows) == {"logo", "section"} and rows["section"].status == "succeeded"
    section_call = next(c for c in env.batch_calls if c["role"] == "section")
    assert section_call["n"] == 3 and len(section_call["subjects"]) == 3
    assert timeouts and set(timeouts) == {60.0}
    assert env.moderation_calls[0]["name"] == "Acme" and env.moderation_calls[0]["notes"] == "calm blues"
    # Slots 1 and 2 exist in the page; the third candidate has nowhere to go.
    assert result["sections_applied"] == {"preview": [1, 2]}
    # T9.3a: the placed candidates carry their slot on the row.
    assert sorted(c["applied_slot"] for c in rows["section"].candidates if c.get("applied_slot")) == [1, 2]
    html = (env.root / "generated" / TIER / "index.html").read_text(encoding="utf-8")
    assert '<div data-rdw="section-1" class="slot"><img src="images/brand-section-1.webp"' in html
    assert 'data-rdw-swap="section-2"' in html and "section-3" not in html
    assert (env.root / "generated" / TIER / "images" / "brand-section-1.webp").is_file()
    assert not list((env.root / "generated" / TIER / "images").glob("brand-logo*"))  # logo not auto-applied
    assert '<span data-rdw="logo">Acme</span>' in html


@pytest.mark.parametrize("paid", [False, True])
def test_section_only_pass_is_free_and_keeps_the_included_run(env, monkeypatch, paid):
    _new_site(env, monkeypatch)
    monkeypatch.setattr(image_agent, "run_batch", _fake_by_role({"logo": "failed", "section": "succeeded"}))
    if paid:  # the included run is used up by a logo pass first
        monkeypatch.setattr(image_agent, "run_batch", _fake_batch("succeeded"))
        _start(env)
        _run(env, 1)
        monkeypatch.setattr(image_agent, "run_batch", _fake_by_role({"logo": "failed", "section": "succeeded"}))
        _wallet(env, 2)
    quote = _start(env)
    assert quote.included is not paid

    result = _run(env, quote.run_number)

    assert result["status"] == "failed" and result["sections_applied"] == {"preview": [1]}
    rows = _rows(env, quote.run_number)
    assert rows["section"].status == "succeeded"
    assert sum(r.charged_credits for r in rows.values()) == 0 and not any(r.is_free for r in rows.values())
    assert _regen(env) == [] and _balance(env) == (2 if paid else 0)
    with env.factory() as db:
        nxt = image_credit_service.quote_run(db, env.project, TIER)
        assert nxt.included is not paid and nxt.credits == (2 if paid else 0)
        rows_now = [r for r in brand_images_service.tier_batches(db, PID, TIER) if r.run_number == quote.run_number]
        assert tier_actions_service.brand_images_status(rows_now) == "failed"


def test_section_apply_failure_never_fails_the_run(env, monkeypatch):
    _new_site(env, monkeypatch)
    monkeypatch.setattr(tasks_images, "generate_images", FakeGenerate(default=photo_bytes))

    def broken(*a, **kw):
        raise BrandSwapError("disk full")

    monkeypatch.setattr(brand_swap_service, "apply_section_images", broken)
    _start(env)
    result = _run(env, 1)
    assert result["status"] == "succeeded" and result["sections_applied"] == {}
    assert {r.status for r in _rows(env, 1).values()} == {"succeeded"}
    assert not any(c.get("applied_slot") for c in _rows(env, 1)["section"].candidates)
    assert (env.root / "generated" / TIER / "index.html").read_text(encoding="utf-8") == NEW_INDEX


def test_sections_not_applied_while_a_build_of_the_tier_runs(env, monkeypatch):
    _new_site(env, monkeypatch)
    monkeypatch.setattr(tasks_images, "generate_images", FakeGenerate(default=photo_bytes))
    env.blocked = True
    _start(env)
    assert _run(env, 1)["sections_applied"] == {}
    assert (env.root / "generated" / TIER / "index.html").read_text(encoding="utf-8") == NEW_INDEX


# --- apply_section_images ---------------------------------------------------------------


def _candidate(env, name, color, size=(200, 150)):
    folder = env.root / "brand_candidates" / TIER / "1"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    Image.new("RGB", size, color).save(path, "WEBP")
    return path


def test_apply_section_images_replaces_instead_of_stacking_and_covers_nested_copies(env):
    root = env.root
    (root / "generated" / TIER / "index.html").write_text(NEW_INDEX, encoding="utf-8")
    (root / "generated" / TIER / "full").mkdir()
    (root / "generated" / TIER / "full" / "index.html").write_text(NEW_INDEX, encoding="utf-8")
    (root / "downloads").mkdir()
    (root / "downloads" / f"{TIER}.zip").write_bytes(b"zip")

    first = brand_swap_service.apply_section_images(root, TIER, {1: _candidate(env, "a.webp", (255, 0, 0))})
    second = brand_swap_service.apply_section_images(root, TIER, {1: _candidate(env, "b.webp", (0, 255, 0), (300, 200))})

    assert first == second == {"preview": [1], "full": [1]}
    for sub in ("", "full"):
        html = (root / "generated" / TIER / sub / "index.html").read_text(encoding="utf-8")
        assert html.count('data-rdw-swap="section-1"') == 1 and 'width="300" height="200"' in html
        with Image.open(root / "generated" / TIER / sub / "images" / "brand-section-1.webp") as img:
            assert img.size == (300, 200)
    assert not (root / "downloads" / f"{TIER}.zip").exists()


def test_apply_section_images_refuses_paths_outside_the_tier_candidates(env):
    outside = env.root / "brand_candidates" / "premium" / "1"
    outside.mkdir(parents=True)
    Image.new("RGB", (10, 10)).save(outside / "x.webp", "WEBP")
    with pytest.raises(BrandSwapError):
        brand_swap_service.apply_section_images(env.root, TIER, {1: outside / "x.webp"})
    with pytest.raises(BrandSwapError):
        brand_swap_service.apply_section_images(env.root, "../x", {})


# --- T3.14: reported cost, attributed to the run -----------------------------------------


@pytest.fixture
def real_usage(env):
    """Undo env's record_usage stub: rows go into a real token_usage_logs table."""
    from app.models import ModelPricing, TokenUsageLog

    Base.metadata.create_all(env.factory.kw["bind"], tables=[ModelPricing.__table__, TokenUsageLog.__table__])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(token_usage_service, "record_usage", _REAL_RECORD_USAGE)
        with env.factory() as db:
            # The moderation fake reports no cost -> priced from this row.
            db.add(ModelPricing(model_name="mod-model", prompt_price_per_1m=1.0, completion_price_per_1m=2.0))
            db.commit()
        yield env


def test_image_run_records_reported_costs_attributed_to_the_run(real_usage):
    import math

    from app.models import TokenUsageLog
    from app.services import admin_project_images_service

    _start(real_usage)
    assert _run(real_usage, 1)["status"] == "succeeded"

    with real_usage.factory() as db:
        rows = db.query(TokenUsageLog).all()
        lines = {c.purpose: c for c in admin_project_images_service.image_costs(db, PID)}
        by_run = admin_project_images_service.image_costs_by_run(db, PID)
    assert sorted(r.purpose for r in rows) == sorted(["image_moderation", "image_generation", "image_qc"])
    for r in rows:
        assert (r.project_id, r.tier, r.run_number, r.job_id) == (PID, TIER, 1, None)
        if r.purpose == "image_generation":
            # FakeGenerate reports $0.04 and 10 prompt tokens per call.
            assert r.cost_estimate_usd > 0 and math.isclose(r.cost_estimate_usd, r.prompt_tokens * 0.004)
        elif r.purpose == "image_qc":
            # FakeQc reports $0.001 and 50 prompt tokens per call.
            assert r.cost_estimate_usd > 0 and math.isclose(r.cost_estimate_usd, r.prompt_tokens * 0.00002)
        else:
            # No reported cost: 30 x $1/1M + 3 x $2/1M from model_pricing.
            assert math.isclose(r.cost_estimate_usd, 36 / 1_000_000)
    generation = sum(r.cost_estimate_usd for r in rows if r.purpose == "image_generation")
    assert generation >= 0.04 and math.isclose(lines["image_generation"].cost_usd, generation)
    assert math.isclose(by_run[(TIER, 1)], sum(r.cost_estimate_usd for r in rows))
