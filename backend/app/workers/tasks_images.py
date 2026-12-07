"""Post-purchase "Generate logo" run (PRD-phase2 R2 FR-P2-46..51;
docs/phase2-implementation-plan.md "M3 (R2)" -> Run task).

M10 (T10.4): the saved logo brief (brand_brief_service.get_brief) gives
the logo's brand name and idea (also moderated); `logo_engine == "svg"`
sends the logo role to logo_svg.agent.run_svg_logo_batch with the tier's
logo model (its text calls are recorded as image_generation under that
model), "image" keeps run_batch and adds the Pillow lockup as a variant.
SVG candidates store their concept, and the last runs' concepts are passed
on so "Generate 3 more" doesn't repeat them. Only the logo counts as
"passed". AI hero images were removed (T11.1, 2026-12-06): a legacy queued
"hero" row is not generated (it ends failed, "role not generated").

routers/brand_images.start_brand_image_run inserted the run's queued
image_batches rows (logo, + section for new sites) under the project
lock and enqueued this task with {project_id, tier, run_number}. Steps:

1. load the project, the reviewed blueprint and (new sites) the wizard
   answers; build the ImageBrief;
2. moderation pre-check (blocklist + fail-open LLM check). Refused -> every
   row `refused`, nothing charged, `image_gen.refused` with the source;
3. rows -> `running`; image_agent.run_batch per role, the roles in parallel
   (each run_batch is pure, no DB): logo x3, section x
   section_count (capped at the generator's slots, with a shorter
   per-request deadline). Files go to brand_candidates/{tier}/{run}/ through
   process_generated_image; ids are "r{run}-{role}-...";
4. image_credit_service.settle_run first (project lock, then wallet; it
   counts earlier runs only, so it doesn't need this run's statuses), then
   each row's status / user-safe candidates / finished_at and the usage
   rows, all in one commit. Only logo passes count (`passed_count`):
   section images are a free bonus. InsufficientCreditsError at settle ->
   the run is failed, uncharged, and its candidate files removed. Every
   failure path after generation still writes the usage rows;
5. new sites: the best passing section candidate per slot goes into the
   data-rdw="section-N" anchors (brand_swap_service.apply_section_images,
   under tier_lock, in its own transaction after the run's commit, so no
   image_batches row lock is held). Best-effort: a failure is logged and
   never fails the run. The logo is never auto-applied.

Any unexpected exception marks the run's rows failed (uncharged), logs
`image_gen.run_failed` and re-raises, like the other tasks, so the queue
row is failed too. A run whose rows are no longer queued when the task
starts (expired as stale, see image_credit_service.expire_stale_runs) is
skipped; one expired while running is never settled.

Logs are `image_gen.*` with project_id / tier / run_number / role / model /
cost_usd, never the prompt text. Usage: purpose "image_generation",
"image_qc" and "image_moderation".
"""

import json
import logging
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from ..ai import image_agent, image_moderation
from ..ai.blueprint_schema import BlueprintDocument
from ..ai.logo_svg import agent as logo_agent
from ..ai.logo_svg import prompts as logo_prompts
from ..ai.openrouter_client import generate_images
from ..config import get_settings
from ..db.session import SessionLocal
from ..models import ImageBatch, Project
from ..observability import context as log_context
from ..schemas.draft import NewSiteAnswers
from ..services import (
    brand_brief_service,
    brand_images_service,
    brand_swap_service,
    cost_settings_service,
    draft_service,
    image_credit_service,
    model_config_service,
    token_usage_service,
)
from ..services.brand_swap_service import CANDIDATES_DIR
from ..services.wallet_service import InsufficientCreditsError

logger = logging.getLogger(__name__)

ROLE_COUNTS = {"logo": 3}
# "Generate 3 more" (SVG engine): concepts of this many earlier runs of the
# tier are passed on so they aren't repeated (FR-P2-67).
PREVIOUS_CONCEPT_RUNS = 3
MAX_PREVIOUS_CONCEPTS = 12
INSUFFICIENT_ERROR = "insufficient credits at settlement"
FAILED_ERROR = "the image run failed"


def _load_project(db, project_id: uuid.UUID) -> Project | None:
    return db.get(Project, project_id)


def _rows(db, project_id: uuid.UUID, tier: str, run_number: int) -> list[ImageBatch]:
    return image_credit_service._run_rows(db, project_id, tier, run_number)


def _rel_dir(tier: str, run_number: int) -> str:
    return f"{CANDIDATES_DIR}/{tier}/{run_number}"


def _log_extra(event: str, project_id, tier: str, run_number: int, **fields) -> dict:
    return {"event": event, "project_id": str(project_id), "tier": tier, "run_number": run_number, **fields}


def _answers(db, project) -> NewSiteAnswers | None:
    if getattr(project, "kind", None) != "new":
        return None
    try:
        return draft_service.draft_answers(draft_service.load_project_draft(db, project))
    except (LookupError, ValueError):
        return None


def _record(db, project, model: str, purpose: str, usage: dict, tier: str, run_number: int) -> None:
    """One usage row, attributed to the run. The cost is OpenRouter's
    reported `usage.cost` (image models are priced per image, so the token
    estimate is ~$0). An aggregated usage dict carries the sum of the costs
    the responses reported; when none reported one (cost None) the row
    falls back to the pricing-table estimate. A batch where only some
    responses reported a cost stores that sum plus the pricing-table
    estimate of the unreported calls' tokens (image_agent._add_usage keeps
    them apart as unreported_prompt_tokens / unreported_completion_tokens)."""
    cost = usage.get("cost")
    unreported = (int(usage.get("unreported_prompt_tokens") or 0), int(usage.get("unreported_completion_tokens") or 0))
    if token_usage_service.reported_cost_usd(cost) is not None and any(unreported):
        cost = cost + token_usage_service.estimate_cost_usd(
            model, *unreported, token_usage_service.get_model_pricing(db)
        )
    token_usage_service.record_usage(
        db,
        project_id=project.id,
        user_id=project.user_id,
        job_id=None,
        model_name=model,
        purpose=purpose,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        cost_override_usd=cost,
        tier=tier,
        run_number=run_number,
    )


def _mark(rows, status: str, now: datetime, error: str | None = None) -> None:
    for row in rows:
        row.status = status
        row.error = error
        row.is_free = False
        row.charged_credits = 0
        row.finished_at = now


def _record_batch_usage(db, ctx: dict) -> None:
    """Generation + QC usage rows of every finished role, once per run (the
    caller commits). Called on the success path and every failure path
    after the images were made, so paid calls are never left unrecorded."""
    if ctx.get("usage_recorded") or not ctx.get("batches"):
        return
    project, (model, qc_model) = ctx["project"], ctx["models"]
    run = (ctx["tier"], ctx["run_number"])
    for role, batch in ctx["batches"].items():
        if batch.generation_calls:
            # The SVG logo engine's text calls go under the logo model, still
            # purpose image_generation (FR-P2-67).
            role_model = ctx.get("role_models", {}).get(role, model)
            _record(db, project, role_model, "image_generation", batch.generation_usage, *run)
        if batch.qc_calls:
            _record(db, project, qc_model, "image_qc", batch.qc_usage, *run)


def _commit_with_usage(db, ctx: dict) -> None:
    """Commits the session; the usage rows it carries count as recorded
    only once the commit went through (a rollback drops them)."""
    db.commit()
    if ctx.get("batches"):
        ctx["usage_recorded"] = True


def _fail_run(db, project_id: uuid.UUID, tier: str, run_number: int, error: str, ctx: dict) -> None:
    """Best-effort: every still-active row of the run -> failed, uncharged,
    plus the usage of any images already made."""
    try:
        db.rollback()
        rows = [r for r in _rows(db, project_id, tier, run_number) if r.status in image_credit_service.ACTIVE_STATUSES]
        _mark(rows, "failed", datetime.now(timezone.utc), error)
        _record_batch_usage(db, ctx)
        _commit_with_usage(db, ctx)
    except Exception:
        logger.exception(
            "could not mark the image run failed",
            extra=_log_extra("image_gen.run_mark_failed", project_id, tier, run_number),
        )


def run_brand_images_task(project_id: str, tier: str, run_number: int) -> dict:
    pid = uuid.UUID(str(project_id))
    run_number = int(run_number)
    db = SessionLocal()
    # Filled once the images exist, so a failure path can still record the
    # usage of the paid calls already made.
    ctx: dict = {}
    # Every nested line (image_agent, openrouter_client, moderation) carries
    # the run's correlation fields, also in the role threads below.
    with log_context.scope(project_id=pid, tier=tier, run_number=run_number):
        return _run_task(db, pid, tier, run_number, ctx)


def _run_task(db, pid: uuid.UUID, tier: str, run_number: int, ctx: dict) -> dict:
    try:
        try:
            return _run(db, pid, tier, run_number, ctx)
        except Exception:
            logger.exception(
                "image run failed", extra=_log_extra("image_gen.run_failed", pid, tier, run_number)
            )
            _fail_run(db, pid, tier, run_number, FAILED_ERROR, ctx)
            raise
    finally:
        db.close()


def _run(db, pid: uuid.UUID, tier: str, run_number: int, ctx: dict) -> dict:
    rows = _rows(db, pid, tier, run_number)
    if not rows or any(r.status != "queued" for r in rows):
        logger.warning(
            "image run skipped: rows missing or no longer queued",
            extra=_log_extra("image_gen.run_skipped", pid, tier, run_number,
                             statuses=sorted({r.status for r in rows})),
        )
        return {"status": "skipped"}
    project = _load_project(db, pid)
    if project is None or project.deleted_at is not None:
        _mark(rows, "failed", datetime.now(timezone.utc), "project not available")
        db.commit()
        return {"status": "failed"}

    project_root = (Path(get_settings().storage_root) / "projects" / str(pid)).resolve()
    blueprint = BlueprintDocument.model_validate(
        json.loads((project_root / "blueprint" / "blueprint.json").read_text(encoding="utf-8"))
    )
    answers = _answers(db, project)
    brief = image_agent.brief_from_blueprint(
        blueprint, answers, allow_people=cost_settings_service.get_allow_people_in_images(db=db)
    )
    # The saved logo brief (or its pre-fill): its brand name and logo idea
    # override the blueprint for the logo (FR-P2-56).
    saved = brand_brief_service.get_brief(db, project)
    logo_brief = logo_prompts.make_logo_brief(
        brief, brand_name=saved.brand_name, logo_idea=saved.logo_idea,
        category=brief.industry or blueprint.meta.site_category, audience=getattr(answers, "audience", None),
    )
    ctx["logo_brief"] = logo_brief

    # Moderation pre-check, before any image call (PRD §5.7). It also covers
    # the logo brief: the brand name as the name, the logo idea (and a
    # blueprint name the brand name replaced) with the description.
    moderation_model = model_config_service.get_vision_model(db)
    description = " | ".join(
        t for t in (brief.description, logo_brief.logo_idea,
                    brief.name if brief.name != logo_brief.brand_name else "") if t
    )
    verdict = image_moderation.moderate(
        logo_brief.brand_name, description, answers.style_notes if answers else None, model=moderation_model
    )
    if verdict.usage:
        _record(db, project, moderation_model, "image_moderation", verdict.usage, tier, run_number)
    # One per check, so the refusal rate is refused / checked (by source).
    logger.info(
        "image moderation checked",
        extra=_log_extra("image_gen.moderation_checked", pid, tier, run_number, allowed=verdict.allowed,
                         source=verdict.source, llm_checked=verdict.llm_checked, model=moderation_model,
                         cost_usd=verdict.usage.get("cost")),
    )
    if not verdict.allowed:
        _mark(rows, "refused", datetime.now(timezone.utc), f"refused by moderation ({verdict.source})")
        db.commit()
        # The matched blocklist term (from the list file) and field, never
        # the user's text nor the moderation model's reason.
        logger.info(
            "image run refused by moderation",
            extra=_log_extra("image_gen.refused", pid, tier, run_number, source=verdict.source,
                             model=moderation_model, llm_checked=verdict.llm_checked,
                             blocklist_term=verdict.blocklist_term, matched_field=verdict.matched_field,
                             user_id=str(project.user_id)),
        )
        return {"status": "refused", "source": verdict.source}

    for row in rows:
        row.status = "running"
    db.commit()

    _generate(db, project, brief, tier, run_number, [r.role for r in rows], project_root, ctx)
    return _finish(db, project, tier, run_number, ctx, project_root)


def _generate(
    db, project, brief, tier: str, run_number: int, roles: list[str], project_root: Path, ctx: dict
) -> dict:
    """Runs the roles' batches in parallel and stores them (with the
    models) in ctx, also when a role raised, then re-raises."""
    model = model_config_service.get_image_model(db)
    qc_model = model_config_service.get_image_qc_model(db)
    min_score = cost_settings_service.get_image_qc_min_score(db=db)
    common = dict(
        model=model, qc_model=qc_model, min_score=min_score, project_root=project_root,
        rel_dir=_rel_dir(tier, run_number), id_prefix=f"r{run_number}",
    )
    logo_brief = ctx.get("logo_brief")
    jobs = {}
    role_models: dict[str, str] = {}
    for role in roles:
        if role == "section":
            count = brand_images_service.section_count(db, getattr(project, "kind", None))
            if count <= 0:
                continue
            jobs[role] = dict(
                n=count,
                subjects=image_agent.section_subjects(brief, count),
                generate=partial(generate_images, timeout=get_settings().section_image_timeout_seconds),
            )
        elif role == "logo" and logo_brief is not None:
            engine = cost_settings_service.get_logo_engine(db=db)
            jobs[role] = dict(n=ROLE_COUNTS[role], engine=engine, logo_brief=logo_brief)
            if engine == cost_settings_service.LOGO_ENGINE_SVG:
                role_models[role] = model_config_service.get_logo_model(tier, db=db)
                jobs[role].update(model=role_models[role],
                                  previous_concepts=_previous_concepts(db, project.id, tier, run_number))
        elif role in ROLE_COUNTS:
            jobs[role] = dict(n=ROLE_COUNTS[role])
        # Any other role (a legacy "hero" row) is not generated.
    logger.info(
        "image run generating",
        extra=_log_extra("image_gen.run_generating", project.id, tier, run_number, roles=list(jobs), model=model,
                         logo_engine=jobs.get("logo", {}).get("engine"), logo_model=role_models.get("logo")),
    )
    # Roles in parallel so a run stays near PRD §7's ~2 min.
    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        futures = {
            role: log_context.submit_with_context(pool, _run_role, role, brief, **{**common, **kw})
            for role, kw in jobs.items()
        }
    results, error = {}, None
    for role, future in futures.items():
        try:
            results[role] = future.result()
        except Exception as exc:  # the other roles' paid calls still get their usage rows
            error = error or exc
    ctx.update(project=project, models=(model, qc_model), batches=results, tier=tier, run_number=run_number,
               role_models=role_models)
    if error is not None:
        raise error
    return results


def _run_role(role: str, brief, *, engine: str | None = None, logo_brief=None, **kw):
    """One role's batch in a pool thread, its lines tagged with the role.
    The logo goes to the SVG agent when engine == "svg"; the image engine's
    logos get the Pillow lockup with the brief's brand name added, and
    their prompt takes the logo brief's name (context) and idea (T10.7b)."""
    with log_context.scope(role=role):
        if role == "logo" and engine == cost_settings_service.LOGO_ENGINE_SVG:
            return logo_agent.run_svg_logo_batch(logo_brief, **kw)
        if role == "logo" and logo_brief is not None:
            brief = image_agent.with_logo_brief(
                brief, brand_name=logo_brief.brand_name, logo_idea=logo_brief.logo_idea
            )
        result = image_agent.run_batch(role, brief, **kw)
        if role == "logo" and logo_brief is not None:
            image_agent.add_raster_lockups(result, kw["project_root"], logo_brief.brand_name, brief.heading_font)
        return result


def _previous_concepts(db, project_id: uuid.UUID, tier: str, run_number: int) -> list[str]:
    """Concepts of the tier's last PREVIOUS_CONCEPT_RUNS earlier logo runs
    (stored on their candidates), newest first."""
    rows = [r for r in brand_images_service.tier_batches(db, project_id, tier)
            if r.role == "logo" and (r.run_number or 0) < run_number]
    runs = sorted({r.run_number for r in rows}, reverse=True)[:PREVIOUS_CONCEPT_RUNS]
    out: list[str] = []
    for number in runs:
        for row in (r for r in rows if r.run_number == number):
            for c in row.candidates or []:
                concept = c.get("concept") if isinstance(c, dict) else None
                if isinstance(concept, str) and concept and concept not in out:
                    out.append(concept)
    return out[:MAX_PREVIOUS_CONCEPTS]


def _finish(db, project, tier: str, run_number: int, ctx: dict, project_root: Path) -> dict:
    batches = ctx["batches"]
    model, qc_model = ctx["models"]
    pid = project.id
    now = datetime.now(timezone.utc)
    # Only logo passes are charged and use up the included run;
    # section images are a free bonus (still auto-applied below).
    passed = sum(batches[role].passed_count for role in image_credit_service.CHARGEABLE_ROLES if role in batches)

    rows = _rows(db, pid, tier, run_number)
    if any(r.status != "running" for r in rows):
        # Expired as stale while this task ran: never settle it.
        logger.warning(
            "image run expired while running; not settled",
            extra=_log_extra("image_gen.run_skipped", pid, tier, run_number, statuses=sorted({r.status for r in rows})),
        )
        _record_batch_usage(db, ctx)
        _commit_with_usage(db, ctx)
        _remove_run_dir(project_root, tier, run_number)
        return {"status": "skipped"}

    try:
        settled = image_credit_service.settle_run(
            db, project_id=pid, tier=tier, run_number=run_number, passed_count=passed, now=now
        )
    except InsufficientCreditsError:
        db.rollback()
        _mark(_rows(db, pid, tier, run_number), "failed", now, INSUFFICIENT_ERROR)
        _record_batch_usage(db, ctx)
        _commit_with_usage(db, ctx)
        _remove_run_dir(project_root, tier, run_number)
        logger.warning(
            "image run not charged: balance too low at settlement",
            extra=_log_extra("image_gen.insufficient_credits", pid, tier, run_number, user_id=str(project.user_id)),
        )
        return {"status": "failed", "error": INSUFFICIENT_ERROR}

    rows = {r.role: r for r in _rows(db, pid, tier, run_number)}
    for role, row in rows.items():
        batch = batches.get(role)
        row.status = batch.status if batch is not None else "failed"
        row.candidates = batch.records() if batch is not None else []
        row.error = batch.error if batch is not None else "role not generated"
        row.finished_at = now
        if batch is None:
            continue
        logger.info(
            "image role finished",
            extra=_log_extra("image_gen.role_finished", pid, tier, run_number, role=role,
                             model=ctx.get("role_models", {}).get(role, model),
                             status=batch.status, passed=batch.passed_count, requested=batch.requested,
                             cost_usd=batch.generation_usage.get("cost"), qc_model=qc_model,
                             qc_cost_usd=batch.qc_usage.get("cost")),
        )
    _record_batch_usage(db, ctx)
    _commit_with_usage(db, ctx)
    logger.info(
        "image run finished",
        extra=_log_extra("image_gen.run_finished", pid, tier, run_number, user_id=str(project.user_id), passed=passed,
                         charged=bool(settled and settled.charged), credits=settled.credits if settled else 0,
                         included=bool(settled and settled.included)),
    )

    section = batches.get("section")
    applied = _apply_sections(db, project, tier, run_number, rows.get("section"), section, project_root)
    return {"status": "succeeded" if passed else "failed", "passed": passed, "sections_applied": applied}


def _remove_run_dir(project_root: Path, tier: str, run_number: int) -> None:
    try:
        shutil.rmtree(image_agent.candidate_dir(project_root, _rel_dir(tier, run_number)), ignore_errors=True)
    except ValueError:
        pass


def _mark_applied_slots(row, best: dict, applied: dict[str, list[int]]) -> None:
    """Stores `applied_slot` (N of data-rdw="section-N") on each section
    candidate placed in at least one output dir, so the run can report
    whether its section images were placed (T9.3a). A new list, so the JSON
    column change is detected."""
    placed = {number for numbers in applied.values() for number in numbers}
    slots = {c.id: slot + 1 for slot, c in best.items() if slot + 1 in placed}
    if not slots:
        return
    row.candidates = [
        {**c, "applied_slot": slots[c["id"]]} if isinstance(c, dict) and c.get("id") in slots else c
        for c in row.candidates or []
    ]


def _apply_sections(db, project, tier: str, run_number: int, row, batch, project_root: Path) -> dict:
    """FR-P2-51: best-effort auto-apply of the passing section candidates
    (at most one per slot) into data-rdw="section-{slot+1}"."""
    if row is None or batch is None or not batch.candidates or getattr(project, "kind", None) != "new":
        return {}
    try:
        brand_swap_service.tier_lock(db, project.id, tier)
        if brand_images_service.switch_blocked(db, project, tier, datetime.now(timezone.utc)):
            db.rollback()
            logger.info(
                "section images not applied: a build of the tier is running",
                extra=_log_extra("image_gen.sections_skipped", project.id, tier, run_number, role="section"),
            )
            return {}
        best: dict[int, image_agent.Candidate] = {}
        for candidate in batch.candidates:
            current = best.get(candidate.slot)
            score = (candidate.qc or {}).get("score_1_5") or 0
            if current is None or score > ((current.qc or {}).get("score_1_5") or 0):
                best[candidate.slot] = candidate
        images = {
            slot + 1: brand_swap_service.resolve_candidate_path(project_root, row, c.id, tier=tier, role="section")
            for slot, c in sorted(best.items())
        }
        applied = brand_swap_service.apply_section_images(project_root, tier, images)
        _mark_applied_slots(row, best, applied)
        db.commit()
        return applied
    except Exception:
        logger.warning(
            "section images not applied",
            extra=_log_extra("image_gen.sections_failed", project.id, tier, run_number, role="section"),
            exc_info=True,
        )
        try:
            db.rollback()
        except Exception:
            pass
        return {}
