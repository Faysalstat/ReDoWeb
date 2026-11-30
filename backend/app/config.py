from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    storage_root: str = "./storage_data"
    # Rejects new work outright rather than silently running out of disk
    # mid-generation -- see storage_capacity_service.check_free_disk_space().
    min_free_disk_gb: float = 2.0
    # Disk retention -- see services/storage_cleanup_service.py. A project
    # older than this loses its crawl snapshot and every unpurchased tier
    # preview; purchased designs are never deleted. 0 disables cleanup.
    # Run by the queue worker every storage_cleanup_interval_hours (and
    # manually via `python -m app.workers.storage_cleanup --dry-run`).
    storage_retention_days: int = 45
    storage_cleanup_interval_hours: float = 24.0
    # Raised 5 -> 20, 2026-09-17, at the user's explicit request (CLAUDE.md's
    # "settled decisions" previously said 3 while this was already 5 -- both
    # now reconciled to 20). Sites over this are still rejected outright, not
    # truncated -- see crawler/discover.py. Blueprint AI-review and initial
    # generation still only ever consider the home page; the rest of a
    # multi-page crawl is reviewed/built lazily on first download/purchase
    # (see workers/tasks_full_site.py).
    max_pages: int = 20
    # Logo / hero image the user uploads at submission (brand_assets_service).
    # Byte limit is per file, before re-encoding; uploads are also downscaled
    # to these long sides so a 6000 px phone photo doesn't bloat every preview.
    brand_asset_max_bytes: int = 5 * 1024 * 1024
    brand_logo_max_side_px: int = 1024
    brand_hero_max_side_px: int = 2560
    # "Trusted by" footer logos uploaded by admins (trusted_company_service).
    # Same re-encoding as brand assets; shown at ~56px tall, so 512 is plenty.
    trusted_logo_max_bytes: int = 2 * 1024 * 1024
    trusted_logo_max_side_px: int = 512
    crawler_user_agent: str = "ReDoWebsBot/0.1 (+https://redowebs.example/bot)"
    request_timeout_seconds: float = 15.0

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_app_url: str = "https://redowebs.local"
    openrouter_app_name: str = "ReDoWebs"
    vision_model: str = "deepseek/deepseek-v4-flash-vision-exp"

    # Phase 2 image agent (docs/phase2-implementation-plan.md M1). An
    # ai_model_settings row (model_config_service) overrides these.
    # image_qc_model=None means "use the vision model".
    image_model: str = "google/gemini-2.5-flash-image"
    image_qc_model: str | None = None
    # A post-purchase image run's queued/running rows older than this are
    # treated as a crashed worker's leftovers and marked failed when the
    # next run starts (image_credit_service.expire_stale_runs), so a dead
    # run can't 409 the tier forever. A healthy run takes ~2 min; the
    # margin covers queue wait behind long full-site / SEO jobs.
    image_run_stale_minutes: int = 30
    # Per-request deadline for section images (new sites), shorter than the
    # client's default so a run stays near PRD-phase2 §7's ~2 min.
    section_image_timeout_seconds: float = 60.0

    generation_model: str = "deepseek/deepseek-v4.1-flash"
    generation_max_tokens: int = 16000
    generation_max_iterations: int = 24
    # SEO pass step budget, scaled to the site: base + per_page * pages,
    # capped. A shared 24-step budget ran out on a real run (2026-10-06).
    seo_max_iterations_base: int = 12
    seo_max_iterations_per_page: int = 4
    seo_max_iterations_cap: int = 80
    generation_max_consecutive_failures: int = 5
    generation_prompt_caching_enabled: bool = True
    # Per-call (one loop iteration, not total generation time) OpenRouter
    # request budget. 6 minutes covers a legitimately slow full-page
    # completion at max_tokens with room to spare, while still bounding how
    # long one stalled call can block the single-threaded queue worker (see
    # openrouter_client._post_with_hard_deadline's extra +30s backstop on
    # top of this). Raised 2026-09-16 from 180s after two real
    # moonshotai/kimi-k2.6 stalls -- both were genuinely dead connections
    # (zero further response, ever), not slow-but-progressing calls, so
    # this bump is about not cutting off a legitimately slow model
    # mid-response, not about "rescuing" a stalled one.
    generation_call_timeout_seconds: float = 360.0

    vision_max_image_dimension: int = 1024
    vision_max_tokens: int = 2048

    # Shared Postgres instance (G:\Standalone Services\postgres, port 5432)
    # used by every project on this machine -- see init/01-init-databases.sh
    # there for the `redowebs` role/database provisioning. This project's
    # own standalone/docker-compose.yml Postgres container is deprecated.
    database_url: str = "postgresql+psycopg://redowebs:redowebs@localhost:5432/redowebs"
    # Shared instance's max_connections is Postgres's default 100, split
    # across 4 other unrelated apps too -- this process's budget is sized so
    # 1 web process + up to 4 queue workers (see queue_worker.py) stays at
    # roughly pool_size+max_overflow=10 each, ~50 total, well under 100. A
    # short pool_timeout makes pool starvation fail fast and visibly rather
    # than silently stalling a request for the SQLAlchemy default 30s.
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout: int = 10

    google_client_id: str = ""
    google_client_secret: str = ""
    google_oauth_redirect_uri: str = "http://localhost:8123/api/v1/auth/google/callback"
    frontend_url: str = "http://localhost:4200"
    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expire_days: int = 7

    # See logging_config.py. "json" emits one JSON object per line, which
    # Railway parses into searchable level/message fields and which keeps a
    # multi-line traceback in a single log entry; "text" is for local dev.
    log_level: str = "INFO"
    log_format: str = "text"
    # Tags every log line (and later Sentry events). Empty = Railway's own
    # RAILWAY_ENVIRONMENT_NAME if present, else "development".
    environment: str = ""
    # Optional log archive (Axiom free tier, 30-day retention) -- see
    # docs/LOGGING.md. Shipping is off while the token is empty, so local dev
    # and tests never send anything.
    axiom_token: str = ""
    axiom_dataset: str = "redowebs"
    axiom_ingest_url: str = "https://api.axiom.co/v1/datasets/{dataset}/ingest"

    rate_limit_auth: str = "10/minute"
    rate_limit_submit: str = "5/minute"
    # Wizard logo/hero uploads (routers/drafts.py). Separate from submit:
    # a user may re-upload a few times per wizard step.
    rate_limit_draft_upload: str = "20/minute"
    # Phase 2 signed-in routes (T9.1), keyed per user (rate_limit.user_or_ip,
    # IP when there's no valid token). image_run: POST .../brand-images
    # (starts a paid/included image run); image_select: POST
    # .../brand-images/select; image_serve: candidate image GETs (project
    # and draft); draft_save: PATCH /drafts/{id} (wizard autosave on Next).
    # slowapi syntax; ";" joins several limits.
    rate_limit_image_run: str = "5/minute;30/day"
    rate_limit_image_select: str = "60/minute"
    rate_limit_image_serve: str = "240/minute"
    rate_limit_draft_save: str = "60/minute"
    # Client IP behind a reverse proxy (rate_limit.client_ip), used as the
    # rate-limit key and as projects.submitted_ip. trusted_proxy_hops is how
    # many proxies in front of the app append to X-Forwarded-For; the client
    # is the entry that many places from the right, so anything a client
    # puts in the header itself is ignored. 0 (default) ignores the header:
    # the TCP peer is the client, as before. Railway: 1 (docs/RAILWAY.md).
    # trusted_proxy_cidrs (comma-separated, optional) also requires the TCP
    # peer to be in one of these networks before the header is read; empty
    # means any peer, which is only safe when the app can't be reached
    # except through the proxy.
    trusted_proxy_hops: int = 0
    trusted_proxy_cidrs: str = ""

    # Cold-start defaults for the cost_settings table (see
    # docs/generation-cost-gate-plan.md) -- a missing row falls back to
    # these; an admin-set row (services/cost_settings_service.py) wins.
    # generation_cost_alert_usd: above this estimated total (all enabled
    # tiers combined), tasks_blueprint.py pauses the pipeline for approval
    # instead of fanning out generate_tier jobs. usd_per_credit: converts
    # that USD estimate into a required wallet-credit balance -- no such
    # rate existed anywhere in this codebase before this feature.
    generation_cost_alert_usd_default: float = 1.00
    usd_per_credit_default: float = 1.00

    # Phase 2 cold-start defaults for cost_settings rows (same
    # missing-row-means-default rule; see cost_settings_service). The
    # table stores floats, so the getters convert integer/boolean ones.
    image_regen_credits_default: int = 2
    image_free_batches_per_day_default: int = 3
    image_qc_min_score_default: int = 3
    section_image_count_default: int = 3
    new_site_generation_credits_default: int = 1
    draft_expiry_days_default: int = 7
    allow_people_in_images_default: int = 0
    image_cost_estimate_usd_default: float = 0.05
    # Phase 2 R3/R4 (FR-P2-59, FR-P2-60). Hero images are off by default
    # (0/1, like allow_people_in_images). logo_engine picks how logos are
    # made: "svg" (text model writes SVG) or "image" (the image-model path).
    hero_generation_enabled_default: int = 0
    logo_engine_default: str = "svg"

    # PayPal (Orders v2 + JS SDK buttons) -- see docs/paypal-payments-plan.md.
    # paypal_env picks the API host: "sandbox" for testing, "live" for real
    # money. The client id is public by design (the frontend reads it from
    # GET /billing/config); the secret never leaves the backend.
    # paypal_webhook_id is the id PayPal assigns when the webhook URL is
    # registered on the app -- signature verification needs it, and webhooks
    # are rejected while it's empty (the browser-capture path still works).
    paypal_client_id: str = ""
    paypal_client_secret: str = ""
    paypal_env: str = "sandbox"
    paypal_webhook_id: str = ""
    paypal_brand_name: str = "ReDoWebs"
    paypal_timeout_seconds: float = 20.0
    # "paypal" (default) or "mock": mock auto-approves every payment for
    # local testing (payments/mock_gateway.py) and is ignored unless
    # frontend_url is localhost, so it can't leak into a deployment.
    payments_mode: str = "paypal"
    rate_limit_checkout: str = "10/minute"
    # Pending-purchase reconciler (workers/billing_reconcile.py), run by the
    # queue worker: re-checks PayPal purchases still pending/failed after
    # min_age (the browser capture and webhook get first chance) and stops
    # trying after max_age (older ones are left to the admin Re-check).
    billing_reconcile_interval_minutes: float = 10.0
    billing_reconcile_min_age_minutes: float = 5.0
    billing_reconcile_max_age_hours: float = 72.0
    billing_reconcile_batch_limit: int = 50

    class Config:
        env_prefix = "REDOWEBS_"
        env_file = ".env"


@lru_cache
def get_settings() -> Settings:
    return Settings()
