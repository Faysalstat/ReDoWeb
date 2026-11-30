"""GET /api/v1/admin/projects/{id}/brand-images (PRD-phase2 FR-P2-43, R2;
T8.4): the wizard brief and every image run per tier, admin only."""

from datetime import datetime

from pydantic import BaseModel


class AdminProjectBrief(BaseModel):
    draft_id: str
    # The wizard answers as saved (read-only).
    answers: dict
    # Start of the current draft lifecycle (reset on expiry), not the
    # first creation time.
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AdminImageCandidate(BaseModel):
    candidate_id: str
    batch_id: str
    role: str
    passed: bool
    # The QC record as stored on the image_batches row.
    qc: dict | None = None
    # Admin-only route, only for a passed candidate of a succeeded row.
    image_url: str | None = None
    # This candidate is the tier's current selection for its role.
    applied: bool = False
    # Section candidates: the data-rdw="section-N" slot it was auto-applied
    # to (T9.3a; null when not placed, and for logo / hero).
    applied_slot: int | None = None


class AdminImageRun(BaseModel):
    run_number: int
    # none | running | succeeded | failed (stale-aware)
    status: str
    # role -> display status (a stale queued/running row shows as failed)
    roles: dict[str, str]
    # role -> the row's internal error (admin only)
    errors: dict[str, str] = {}
    included: bool
    quoted_credits: int | None = None
    charged_credits: int = 0
    created_at: datetime | None = None
    finished_at: datetime | None = None
    candidates: list[AdminImageCandidate] = []
    # USD of this run's image calls (generation + QC + moderation); null when
    # no usage row is attributed to the run (e.g. recorded before T3.14).
    image_cost_usd: float | None = None


class AdminImageSelection(BaseModel):
    role: str
    # null = Original
    candidate_id: str | None = None
    batch_id: str | None = None
    version: int = 0
    applied_at: datetime | None = None
    # per output dir (preview / full / seo): applied | not_used | original
    dirs: dict[str, str] = {}


class AdminTierImages(BaseModel):
    tier: str
    status: str
    runs: list[AdminImageRun]
    selections: list[AdminImageSelection]


class AdminImageCost(BaseModel):
    purpose: str
    cost_usd: float
    call_count: int


class AdminProjectImagesResponse(BaseModel):
    project_id: str
    kind: str
    brief: AdminProjectBrief | None = None
    tiers: list[AdminTierImages]
    # Separate from the generation jobs' cost: image usage rows have no job.
    image_costs: list[AdminImageCost]
    image_cost_total_usd: float
