# Deploying to Railway

Step-by-step deployment of the backend (API + queue worker), Postgres, and
the Angular frontend to [Railway](https://railway.com). Added 2026-10-03.
For the generic Docker Compose/VPS path see [DOCKER.md](DOCKER.md); local
dev is unchanged ([INSTALLATION.md](INSTALLATION.md)).

## Plan choice

| Plan | Cost | Per-service limits | Fit |
|---|---|---|---|
| Trial | $5 one-time credit | 1 GB RAM, 0.5 GB volume | Testing only |
| Free | $0 (small monthly credit) | 0.5 GB RAM, 0.5 GB volume | Too small: 3 always-on services, and crawl/generated output fills 0.5 GB fast |
| Hobby | $5/mo incl. $5 usage | up to 48 GB RAM, 5 GB volume | Real use |

Limits as of 2026-10 — check https://docs.railway.com/reference/pricing/plans.

## Railway layout (3 services in one project)

| Service | Source | Notes |
|---|---|---|
| `Postgres` | Railway's PostgreSQL template | Managed DB |
| backend | repo, root dir `/backend`, built from `backend/Dockerfile` | Runs **API + queue worker in one container** via `start.sh`; volume at `/app/storage_data` |
| frontend | repo, root dir `/frontend` | `ng build` output served by `npx serve -s` |

**Why API and worker share one service:** Railway allows only one volume per
service and a volume can't be shared across services, but the worker writes
generated output that the API serves via `/preview` (and both read
`storage_data/`). Consequences:

- Only one worker process. Don't enable Railway replicas — services with a
  volume can't have them anyway.
- Redeploys have a few seconds of downtime (a volume can't be mounted by two
  deployments at once).
- **Admin-uploaded prompt templates are not persistent**: they're written to
  `/app/prompts` (`site_generator.PROMPTS_DIR`), which is baked into the image,
  not on the volume — they vanish on every redeploy. The hand-authored
  templates committed to `backend/prompts/` are unaffected. Fixing this would
  mean making `PROMPTS_DIR` configurable and pointing it inside the volume.

## Steps

### 1. Project + database
1. Sign up at railway.com with GitHub.
2. **New Project → Deploy PostgreSQL**.
3. **+ Create → GitHub Repo** → `Faysalstat/ReDoWeb` (this becomes the backend service).

### 2. Backend service settings
- **Source → Root Directory:** `/backend` · **Branch:** the branch you pushed
- **Deploy → Pre-deploy Command:** `alembic upgrade head`
- **Deploy → Custom Start Command:** `bash start.sh`
- **Networking → Generate Domain** (port: Railway injects `$PORT`; `start.sh` binds to it, falling back to 8123)
- Right-click service → **Attach Volume**, mount path `/app/storage_data`
- **Deploy → Healthcheck Path:** `/health`
- Settings edits are only **staged** until you click **Deploy** on the
  "changes" banner at the top of the project canvas — until then the service
  keeps building with the old settings (seen 2026-10-04: build failed with
  `"/start.sh": not found` because Root Directory was still unset).

### 3. Backend variables (Variables → Raw Editor)
```
REDOWEBS_DATABASE_URL=postgresql+psycopg://${{Postgres.PGUSER}}:${{Postgres.PGPASSWORD}}@${{Postgres.PGHOST}}:${{Postgres.PGPORT}}/${{Postgres.PGDATABASE}}
REDOWEBS_STORAGE_ROOT=/app/storage_data
REDOWEBS_MIN_FREE_DISK_GB=0.1
REDOWEBS_OPENROUTER_API_KEY=<key>
REDOWEBS_GOOGLE_CLIENT_ID=<client id>
REDOWEBS_GOOGLE_CLIENT_SECRET=<client secret>
REDOWEBS_GOOGLE_OAUTH_REDIRECT_URI=https://<backend-domain>/api/v1/auth/google/callback
REDOWEBS_FRONTEND_URL=https://<frontend-domain>
REDOWEBS_JWT_SECRET_KEY=<python -c "import secrets; print(secrets.token_hex(32))">
REDOWEBS_PAYPAL_CLIENT_ID=<paypal app client id>
REDOWEBS_PAYPAL_CLIENT_SECRET=<paypal app secret>
REDOWEBS_PAYPAL_ENV=sandbox
REDOWEBS_PAYPAL_WEBHOOK_ID=<id shown after registering https://<backend-domain>/api/v1/billing/paypal/webhook>
RAILWAY_RUN_UID=0
REDOWEBS_LOG_FORMAT=json
REDOWEBS_TRUSTED_PROXY_HOPS=1
```
- `REDOWEBS_TRUSTED_PROXY_HOPS=1` (added 2026-11-29, Phase 2 T9.1a): Railway's edge proxy is the app's TCP peer, so without this every user shares one rate-limit bucket (submit, draft uploads, auth, checkout) and `projects.submitted_ip` stores the proxy's address. With it, `rate_limit.client_ip` takes the client from `X-Forwarded-For`, **counting from the right** (the entry the edge appended). Anything a client writes into the header itself sits further left and is ignored, so spoofing it doesn't change the key. A missing or malformed header falls back to the peer. The default `0` ignores the header (local dev, the compose files). Use the number of proxies that each append an entry, so 1 on Railway, or 2 if you put another proxy such as Cloudflare in front of the domain. The optional `REDOWEBS_TRUSTED_PROXY_CIDRS` (comma-separated) also requires the peer to be inside those networks before the header is read. It's left empty on Railway because Railway doesn't publish its edge addresses. That is safe as long as the service has no TCP proxy enabled and nothing on the private network sends it HTTP, because then only the edge can reach the container port. If you enable either, set the CIDRs. No start-command change is needed. Don't use uvicorn's `--forwarded-allow-ips='*'` for this: when it trusts every peer it takes the **leftmost** entry, which the client controls.
- Phase 2 rate limits (added 2026-11-29, T9.1), optional, defaults shown: `REDOWEBS_RATE_LIMIT_IMAGE_RUN=5/minute;30/day` (start a logo run), `REDOWEBS_RATE_LIMIT_IMAGE_SELECT=60/minute` (switch image), `REDOWEBS_RATE_LIMIT_IMAGE_SERVE=240/minute` (candidate image GETs, project and draft), `REDOWEBS_RATE_LIMIT_DRAFT_SAVE=60/minute` (wizard `PATCH /drafts/{id}`). These are counted per signed-in user (verified bearer token), falling back to the client IP from `REDOWEBS_TRUSTED_PROXY_HOPS` above when there's no valid token. The older limits keep their IP key and values. Route table: [INSTALLATION.md](INSTALLATION.md) §2.2. All rate-limit counts are kept in memory **per API process** (slowapi, no shared store), so they reset on every redeploy and would split if the API ever ran more than the one uvicorn process `start.sh` starts.
- Phase 2 image settings are **not env vars on Railway**: the image model and QC model (Model config page) and the numeric image/wizard settings (regeneration price, QC score, section images, people in images, new-site generation credits, draft expiry; Cost gate page) are set in the admin panel. `config.py`'s values (see [INSTALLATION.md](INSTALLATION.md) §2.2) only apply until an admin saves one.
- `REDOWEBS_LOG_FORMAT=json`: one JSON object per log line (`level`, `logger`, `message`, plus `traceback` on errors), so Railway's log view can filter by level (`@level:error`) and a traceback stays a single entry. Local dev keeps the default `text`. `REDOWEBS_LOG_LEVEL` (default `INFO`) is also available. Since 2026-10-06 each line also carries `trace_id`/`project_id`/`tier`/`user_id`/`event` fields (filter with `@trace_id:<id>`), and setting `REDOWEBS_AXIOM_TOKEN` additionally ships logs to a free 30-day Axiom archive — see [LOGGING.md](LOGGING.md).
- The `postgresql+psycopg://` prefix is required — Railway's own `DATABASE_URL` uses `postgresql://`, which picks the wrong SQLAlchemy driver.
- `REDOWEBS_MIN_FREE_DISK_GB`: the default (2.0) exceeds a Trial volume and would reject every submission. On Hobby (5 GB) raise to ~1.
- `RAILWAY_RUN_UID=0`: the Dockerfile runs as non-root `appuser`, which can't write to Railway volumes otherwise.
- `REDOWEBS_FRONTEND_URL` also drives the CORS allow-list (`main.py`).
- `REDOWEBS_PAYPAL_*`: switch `REDOWEBS_PAYPAL_ENV` to `live` (with the live app's id/secret and a webhook registered on the live app) only when taking real money. See `docs/paypal-payments-plan.md`.

Check: `https://<backend-domain>/health` → `{"status":"ok"}`.

### 4. Frontend service

> **Current setup (2026-10-04):** the frontend is **not** on Railway. It's
> built locally (`npm run build`) and the contents of
> `frontend/dist/frontend/browser/` are uploaded to cPanel at
> https://www.test.pundraengineeringplc.com. `frontend/public/.htaccess`
> (copied into the build) handles SPA deep links on Apache. The backend's
> `REDOWEBS_FRONTEND_URL` points there. The Railway steps below are kept for
> reference. Full CLI guide: [railway-deployment-guide.md](railway-deployment-guide.md).

1. **Before deploying**, set `DEPLOYED_API_BASE_URL` in
   `frontend/src/app/core/api-config.ts` to the backend domain from step 2, commit, push.
2. **+ Create → GitHub Repo** (same repo).
3. **Root Directory:** `/frontend` · **Build Command:** `npm run build` ·
   **Start Command:** `npx serve -s dist/frontend/browser -l $PORT`
   (`-s` = SPA fallback, so deep links like `/history` and `/admin` work on reload).
4. **Networking → Generate Domain** → copy it into the backend's `REDOWEBS_FRONTEND_URL`.

### 5. Google OAuth (Google Cloud Console → Credentials → the OAuth client)
- Authorized redirect URI: `https://<backend-domain>/api/v1/auth/google/callback`
- Authorized JavaScript origin: `https://<frontend-domain>`

### 6. Promote yourself to admin
Sign in once on the deployed site, then from your machine using the Postgres
service's `DATABASE_PUBLIC_URL` (with `postgresql://` → `postgresql+psycopg://`):
```powershell
cd "G:\Current Works\ReDoWebs\backend"
$env:REDOWEBS_DATABASE_URL = "postgresql+psycopg://..."
python -m scripts.promote_admin you@example.com
```

### 7. Smoke test
Submit a small site and watch backend **Deployments → Logs** (API and worker
logs are interleaved there).

## Operating notes
- Pushing to the configured branch auto-redeploys.
- Set a spend cap under **Workspace → Usage**.
- If either the API or the worker dies, `start.sh` stops the other and exits
  non-zero so Railway restarts the whole container (container-level restart
  only — the app's task-level no-auto-retry policy is unchanged).

## Disk retention (keeps the Hobby 5 GB volume from filling up)

Added 2026-10-06 (`services/storage_cleanup_service.py`). Projects average
~20 MB on disk (up to ~40 MB), so without cleanup the 5 GB volume holds
roughly 150–250 projects. Once a project is older than
`REDOWEBS_STORAGE_RETENTION_DAYS` (default **45**; `0` turns it off):

| Deleted | Kept |
|---|---|
| Every **unpurchased** tier preview (`generated/{tier}/`) | Purchased tiers' preview, `full/` and `seo/` output |
| The crawl snapshot (`snapshot/`) — except on a paid multi-page project whose "Generate all pages" hasn't succeeded yet (it reads images from there) | `blueprint/`, `metadata.json` (tiny; full-site/SEO need them) |
| Cached download ZIPs (`downloads/`, rebuilt on every download) | Every DB row |

After that the project is marked `previews_expired_at`: unpurchased tiers
can't be bought (410) or retried (410), the UI shows "preview expired", and a
project still waiting for cost approval is marked failed. Projects with a job
started in the last 24 h, or still mid-pipeline and active within the
window, are skipped.

It runs inside the queue worker (first run 5 min after start, then every
`REDOWEBS_STORAGE_CLEANUP_INTERVAL_HOURS`, default 24), only between jobs,
guarded by a Postgres advisory lock so several workers never double up. Run
it by hand — always try `--dry-run` first:

```bash
python -m app.workers.storage_cleanup --dry-run   # report only
python -m app.workers.storage_cleanup             # delete
```

Requires migration `b2d6f8a4c1e7` (applied automatically by the pre-deploy
`alembic upgrade head`).

**Phase 2 folders on the same volume (2026-11-30).** All of these count
toward the 5 GB:
- `drafts/{id}/` (wizard uploads, outside `projects/`): deleted by the same
  daily pass once a draft is past its expiry (admin "draft expiry days",
  default 7; `storage.draft_cleanup` event). The `project_drafts` rows stay.
- `projects/{id}/brand_candidates/{tier}/{run}/` (Generate logo
  candidates, plus new-site section images) and `projects/{id}/brand_swap/` (what a switch needs to put
  the original back). They only exist on purchased tiers, so retention never
  deletes them; an admin project delete removes them with the rest of the
  folder. Neither folder is reachable through the preview route.

The Phase 2 migrations `2851f1f6b786`, `f1eb28eeeedb` and `ce82fdaaeb00`
run with the same pre-deploy `alembic upgrade head`; nothing extra to do.

## Code changes made for this deployment (2026-10-03)

| File | Change |
|---|---|
| `backend/start.sh` (new) | Runs queue worker + uvicorn (`$PORT`) in one container; stops both if either exits. Railway-only, opt-in via start command. |
| `backend/.gitattributes` (new) | Forces LF for `*.sh` (Windows `core.autocrlf=true` would break the script in Linux). |
| `backend/Dockerfile` | `COPY start.sh .` — default `CMD` (uvicorn only) unchanged, so both compose files behave as before. |
| `backend/app/main.py` | CORS allows `http://localhost:4200` **plus** `settings.frontend_url` (was hardcoded localhost only). |
| `frontend/src/app/core/api-config.ts` | Uses `http://localhost:8123` on localhost/127.0.0.1, otherwise `DEPLOYED_API_BASE_URL` (placeholder — must be filled in). |
| `backend/app/logging_config.py` (new, 2026-10-04) | Shared logging setup for API + worker: everything to stdout (Railway marks stderr as error), uvicorn's loggers routed through it, `text`/`json` format via `REDOWEBS_LOG_FORMAT`. Called from `main.py` and `queue_worker.py`. |
| `backend/app/workers/queue_worker.py` (2026-10-04) | `print` → logger; failed jobs now log the full traceback (`queued_jobs.error` still stores only `str(exc)`). Logging only, no behavior change. |
| `backend/app/rate_limit.py`, `config.py` (2026-11-29) | Proxy-aware client IP (`trusted_proxy_hops`/`trusted_proxy_cidrs`) for the rate-limit key and `submitted_ip`. Default unchanged; set `REDOWEBS_TRUSTED_PROXY_HOPS=1` on Railway (step 3). |
| `backend/app/rate_limit.py`, `config.py`, `routers/brand_images.py`, `routers/drafts.py` (2026-11-29, T9.1) | Per-user key `user_or_ip` and four new limits (`REDOWEBS_RATE_LIMIT_IMAGE_RUN`/`_IMAGE_SELECT`/`_IMAGE_SERVE`/`_DRAFT_SAVE`, step 3). Defaults work as-is; nothing to set. |
| `.gitignore` (new, repo root) | Ignores `clients/` (Google OAuth client-secret downloads). |
| `clients/client_secret_…json` | Untracked via `git rm --cached` (file kept on disk). It was previously committed and pushed — **rotate the client secret in Google Cloud Console** if the repo was ever public. |
