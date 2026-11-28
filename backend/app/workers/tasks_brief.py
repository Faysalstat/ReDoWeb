"""`build_brief_blueprint` -- the first queue stage of a "Design a new
website" project (PRD-phase2 FR-P2-22; plan M4 "Stage"). It stands in for
run_crawl + extract_blueprint, which a new site never runs (both stay
unmodified), and ends exactly like extract_blueprint_task: a Blueprint row,
status `blueprint_ready`, the same cost gate (`_apply_cost_gate`, imported
from tasks_blueprint, not moved) and one `generate_tier` job per tier.

Queue payload (enqueued by POST /projects/new-site, T4.7):
    {"project_id": "<uuid str>", "tier_keys": ["premium", "pro", ...]}
-- the same shape as `extract_blueprint`: `tier_keys` is the enabled tiers
snapshotted at submission, so the fan-out count equals the enabled tiers.
The project row must have `kind == "new"` and point at its wizard draft via
`brand_draft_id` (or be that draft's `submitted_project_id`).

Steps:
1. status `extracting_blueprint`;
2. copy the draft's selected logo/hero into brand_assets/ (none selected =
   "after I buy", R2 -- the generator then draws a wordmark / gradient);
3. (R2: no section images here; they come after purchase.)
4. write metadata.json (with `page_count` = every ticked page), then
   blueprint/scraped.json;
5. review page 0 only with the from-brief Call B, write blueprint.json +
   design.md;
6. Blueprint row; 7. `blueprint_ready`; 8. cost gate (`extra_fixed_usd=0`
   under R2), then fan out.

Failure policy matches the other stages: any exception before the Blueprint
row marks the project `failed` with a user-facing reason and re-raises.
"""

import json
import logging
import uuid
from pathlib import Path

from ..ai.blueprint_legacy_compat import render_design_md_compat
from ..ai.blueprint_review import SOURCE_KIND_NEW, review_blueprint
from ..ai.brief_blueprint import build_brief_text, build_metadata_stub, build_scraped_document
from ..config import get_settings
from ..db.session import SessionLocal
from ..errors import user_facing_message
from ..models import Blueprint, Project, ProjectDraft
from ..schemas.draft import NewSiteAnswers
from ..services import (
    cost_estimation_service,
    cost_settings_service,
    draft_service,
    model_config_service,
    prompt_template_service,
    token_usage_service,
)
from ..services.blueprint_service import build_blueprint_row
from .queue import enqueue
from .tasks_blueprint import _apply_cost_gate

logger = logging.getLogger(__name__)

TASK_NAME = "build_brief_blueprint"
FAILURE_MESSAGE = "Something went wrong while building your new site. Please try again."
# R2: section images are made after purchase, so this stage adds no fixed
# image cost to the gate's estimate.
SECTION_IMAGE_EXTRA_USD = 0.0


def _load_draft(db, project) -> ProjectDraft:
    """The project's wizard draft, checked to be a "new" draft of the same
    user. Raises LookupError when there isn't one."""
    draft = db.get(ProjectDraft, project.brand_draft_id) if project.brand_draft_id else None
    if draft is None:
        draft = db.query(ProjectDraft).filter(ProjectDraft.submitted_project_id == project.id).first()
    if draft is None or draft.user_id != project.user_id or draft.kind != "new":
        raise LookupError(f"no new-site draft for project {project.id}")
    return draft


def build_brief_files(
    project_root: Path,
    project_id: str,
    answers: NewSiteAnswers,
    draft: ProjectDraft,
    *,
    vision_model: str | None,
    available_categories: list[str] | None,
) -> dict:
    """Steps 2-5 on disk. Returns the same dict shape as
    blueprint_pipeline.run_blueprint_pipeline, so build_blueprint_row and
    the cost gate below read it exactly as extract_blueprint_task does."""
    project_root.mkdir(parents=True, exist_ok=True)
    brand = draft_service.copy_selection_to_project(draft, project_root)

    # The mapper never reads answers.domain itself; pass it explicitly.
    domain = answers.domain
    scraped = build_scraped_document(
        answers,
        logo_path=brand["logo"],
        hero_path=brand["hero"],
        section_images=[],
        domain=domain,
        project_root=project_root,
    )
    metadata = build_metadata_stub(
        project_id, answers, domain=domain, page_count=len(scraped.pages), section_assets=[]
    )
    (project_root / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    blueprint_dir = project_root / "blueprint"
    blueprint_dir.mkdir(parents=True, exist_ok=True)
    scraped_json_path = blueprint_dir / "scraped.json"
    scraped_json_path.write_text(json.dumps(scraped.model_dump(mode="json"), indent=2), encoding="utf-8")

    # Page 0 only, like the redesign preview (FR-P2-12); "Generate all
    # pages" reviews the rest later through tasks_full_site.
    blueprint, usage = review_blueprint(
        project_root,
        scraped,
        model=vision_model,
        page_indices=[0],
        include_meta=True,
        available_categories=available_categories,
        source_kind=SOURCE_KIND_NEW,
        brief_text=build_brief_text(answers),
    )
    # The business name is the user's own fact, not a guess: Call A may
    # rewrite tagline/fonts/tone, but never the name the user typed.
    blueprint.meta.site_name = scraped.meta.site_name

    blueprint_json_path = blueprint_dir / "blueprint.json"
    blueprint_json_path.write_text(json.dumps(blueprint.model_dump(mode="json"), indent=2), encoding="utf-8")
    design_md_path = blueprint_dir / "design.md"
    design_md_path.write_text(render_design_md_compat(blueprint), encoding="utf-8")

    return {
        "scraped_json_path": scraped_json_path.relative_to(project_root).as_posix(),
        "blueprint_json_path": blueprint_json_path.relative_to(project_root).as_posix(),
        "design_md_path": design_md_path.relative_to(project_root).as_posix(),
        "blueprint": blueprint.model_dump(mode="json"),
        "usage": usage,
        "page_count": len(scraped.pages),
        "brand_assets": brand,
    }


def build_brief_blueprint_task(project_id: str, tier_keys: list[str]) -> str:
    settings = get_settings()
    project_root = Path(settings.storage_root) / "projects" / str(uuid.UUID(project_id))
    db = SessionLocal()
    try:
        project = db.get(Project, uuid.UUID(project_id))
        project.status = "extracting_blueprint"
        db.commit()

        vision_model = model_config_service.get_vision_model(db)
        available_categories = prompt_template_service.get_active_template_categories(db)
        try:
            if project.kind != "new":
                raise ValueError(f"project {project_id} is not a new-site project")
            draft = _load_draft(db, project)
            answers = NewSiteAnswers.model_validate(draft.answers or {})
            result = build_brief_files(
                project_root,
                project_id,
                answers,
                draft,
                vision_model=vision_model,
                available_categories=available_categories,
            )
        except Exception as exc:
            project.status = "failed"
            project.rejection_reason = user_facing_message(exc, FAILURE_MESSAGE)
            db.commit()
            logger.warning(
                "brief blueprint failed for project %s: %s",
                project_id,
                type(exc).__name__,
                extra={"event": "brief.blueprint_failed", "project_id": project_id},
            )
            raise

        token_usage_service.record_usage(
            db,
            project_id=project.id,
            user_id=project.user_id,
            job_id=None,
            model_name=vision_model,
            purpose="blueprint_extraction",
            prompt_tokens=result["usage"]["prompt_tokens"],
            completion_tokens=result["usage"]["completion_tokens"],
        )

        db.query(Blueprint).filter(
            Blueprint.project_id == project.id, Blueprint.is_current.is_(True)
        ).update({"is_current": False})
        next_version = db.query(Blueprint).filter(Blueprint.project_id == project.id).count() + 1
        db.add(build_blueprint_row(project.id, next_version, result))
        project.status = "blueprint_ready"

        # Same cost gate and fan-out as extract_blueprint_task.
        design_md = (project_root / "blueprint" / "design.md").read_text(encoding="utf-8")
        estimate = cost_estimation_service.estimate_generation_cost(
            db, tier_keys, design_md, extra_fixed_usd=SECTION_IMAGE_EXTRA_USD
        )
        alert_threshold_usd = cost_settings_service.get_generation_cost_alert_usd(db)
        gated = _apply_cost_gate(project, tier_keys, estimate, alert_threshold_usd)
        if not gated:
            for tier_key in tier_keys:
                enqueue(db, "generate_tier", {"project_id": project_id, "tier": tier_key})

        db.commit()
        logger.info(
            "brief blueprint ready for project %s (%d pages)",
            project_id,
            result["page_count"],
            extra={
                "event": "brief.blueprint_ready",
                "project_id": project_id,
                "page_count": result["page_count"],
                "has_logo": result["brand_assets"]["logo"] is not None,
                "has_hero": result["brand_assets"]["hero"] is not None,
                "cost_gated": gated,
            },
        )
        return project_id
    finally:
        db.close()
