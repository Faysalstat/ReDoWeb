# ReDoWebs — Local Installation & Running

Everything needed to get `standalone/` (Postgres), the FastAPI backend, the
queue worker, and the Angular frontend running on a fresh machine. Written
for Windows (PowerShell), since that's this project's dev environment — Git
Bash equivalents are noted where the command differs.

This machine already runs an unrelated Docker container using the standard
Postgres (5432) port, so `standalone/docker-compose.yml` remaps the host
port to **15432** — that's already baked into `backend/app/config.py`'s
default, nothing to adjust unless your port differs.

Every command block below starts with a `cd` to its **full absolute path** on
this machine, so each block can be run on its own in a fresh terminal without
depending on where a previous block left you.

- Repo root: `G:\Current Works\ReDoWebs`
- Standalone (Docker Compose): `G:\Current Works\ReDoWebs\standalone`
- Backend: `G:\Current Works\ReDoWebs\backend`
- Frontend: `G:\Current Works\ReDoWebs\frontend`

## 0. Prerequisites

- Docker Desktop (for Postgres)
- Python 3.12
- Node.js + npm (for Angular 20 / Tailwind v4)

## 1. Standalone services (Postgres)

```powershell
cd "G:\Current Works\ReDoWebs\standalone"
docker compose up -d
docker compose ps        # should show "healthy"
```

To stop it later: `docker compose down` (add `-v` only if you intentionally
want to wipe the Postgres volume — that deletes all local data).

## 2. Backend (FastAPI + queue worker)

### 2.1 Create the virtualenv and install dependencies

```powershell
cd "G:\Current Works\ReDoWebs\backend"
python -m venv venv
.\venv\Scripts\Activate.ps1        # Git Bash: source venv/Scripts/activate
pip install -r requirements.txt
```

### 2.2 Configure environment variables

```powershell
cd "G:\Current Works\ReDoWebs\backend"
Copy-Item .env.example .env
```

Then fill in `G:\Current Works\ReDoWebs\backend\.env`:

| Variable | Required for | Notes |
|---|---|---|
| `REDOWEBS_OPENROUTER_API_KEY` | crawl→blueprint→generate pipeline | OpenRouter key (used for both the vision call and the generation agent loop) |
| `REDOWEBS_GOOGLE_CLIENT_ID` | Google sign-in | OAuth Client ID from Google Cloud Console (Web application type) |
| `REDOWEBS_GOOGLE_CLIENT_SECRET` | Google sign-in | Client Secret from the same Google Cloud Console OAuth client as the ID above |
| `REDOWEBS_GOOGLE_OAUTH_REDIRECT_URI` | Google sign-in | Defaults to `http://localhost:8123/api/v1/auth/google/callback` — must be registered under that OAuth client's "Authorized redirect URIs" in Google Cloud Console |
| `REDOWEBS_FRONTEND_URL` | Google sign-in | Defaults to `http://localhost:4200` — where the backend redirects the browser after a successful/failed login |
| `REDOWEBS_JWT_SECRET_KEY` | signing our own JWTs | A random secret **you generate** — never reuse the Google Client Secret or any other provider credential here. Generate with: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `REDOWEBS_PAYPAL_CLIENT_ID` | buying credits | Client ID of a REST app at developer.paypal.com (use a **sandbox** app locally). Public by design — the frontend reads it from `GET /api/v1/billing/config` |
| `REDOWEBS_PAYPAL_CLIENT_SECRET` | buying credits | Secret of the same PayPal app. Never sent to the browser |
| `REDOWEBS_PAYPAL_ENV` | buying credits | `sandbox` (default) or `live` — picks the PayPal API host |
| `REDOWEBS_PAYPAL_WEBHOOK_ID` | PayPal webhook backup | Id PayPal shows after you register `https://<backend>/api/v1/billing/paypal/webhook` on the app. Optional locally (needs a public URL, e.g. ngrok) — without it webhooks are rejected, but buying credits still works through the browser capture |

| `REDOWEBS_PAYMENTS_MODE` | local testing without PayPal | `paypal` (default) or `mock`. **`mock` makes every payment succeed instantly** — checkout shows a "Complete test payment" button instead of PayPal, and the credits are added through the same code path as a real purchase. Only honoured while `REDOWEBS_FRONTEND_URL` is `localhost`/`127.0.0.1`, so it can't hand out free credits on a deployment. Test purchases are stored with `source="mock"` and never count as revenue |

Rate limits (optional, slowapi syntax, `;` joins several limits). The
Phase 2 ones below are counted **per signed-in user** (`rate_limit.user_or_ip`:
the user id from a valid bearer token, else the client IP), so people behind
one office NAT don't share a bucket. The older limits (`REDOWEBS_RATE_LIMIT_AUTH`
`10/minute`, `_SUBMIT` `5/minute` incl. `/projects/new-site`, `_DRAFT_UPLOAD`
`20/minute`, `_CHECKOUT` `10/minute`) stay keyed by client IP.

| Variable | Default | Route |
|---|---|---|
| `REDOWEBS_RATE_LIMIT_IMAGE_RUN` | `5/minute;30/day` | `POST /projects/{id}/tiers/{tier}/brand-images` (start a logo run) |
| `REDOWEBS_RATE_LIMIT_IMAGE_SELECT` | `60/minute` | `POST .../brand-images/select` |
| `REDOWEBS_RATE_LIMIT_IMAGE_SERVE` | `240/minute` | `GET .../brand-images/{candidate_id}` and `GET /drafts/{id}/images/{candidate_id}` |
| `REDOWEBS_RATE_LIMIT_DRAFT_SAVE` | `60/minute` | `PATCH /drafts/{id}` (wizard save on Next) |

The limiter keeps its counts in process memory, so they reset on restart and
are per API process.

Client IP behind a reverse proxy (optional): `REDOWEBS_TRUSTED_PROXY_HOPS`
(default `0` = ignore `X-Forwarded-For`, right for local dev; `1` on Railway)
and `REDOWEBS_TRUSTED_PROXY_CIDRS` (default empty). See
[RAILWAY.md](RAILWAY.md) step 3 for how they work.

Phase 2 image and wizard settings (optional). Every one of these is a
**cold-start default only**: once an admin saves the value in the admin panel
(Model config page for the models, Cost gate page for the rest), the DB value
wins and the env var is ignored.

| Variable | Default | Notes |
|---|---|---|
| `REDOWEBS_IMAGE_MODEL` | `google/gemini-2.5-flash-image` | OpenRouter image model for Generate logo (image engine) and new-site section images |
| `REDOWEBS_IMAGE_QC_MODEL` | *(empty)* | Empty = use the vision model for the image quality check |
| `REDOWEBS_IMAGE_REGEN_CREDITS_DEFAULT` | `2` | Credits per extra image run (the first run per purchased tier is included) |
| `REDOWEBS_IMAGE_QC_MIN_SCORE_DEFAULT` | `3` | Minimum QC score (1–5) for a candidate to pass |
| `REDOWEBS_SECTION_IMAGE_COUNT_DEFAULT` | `3` | Section images per run for new sites (0 = off) |
| `REDOWEBS_NEW_SITE_GENERATION_CREDITS_DEFAULT` | `1` | Credits spent on a new site's initial generation |
| `REDOWEBS_DRAFT_EXPIRY_DAYS_DEFAULT` | `7` | Wizard drafts' folders are deleted after this |
| `REDOWEBS_ALLOW_PEOPLE_IN_IMAGES_DEFAULT` | `0` | `1` lets image prompts include people |
| `REDOWEBS_IMAGE_COST_ESTIMATE_USD_DEFAULT` | `0.05` | Per-image cost estimate, shown on the admin page |

`REDOWEBS_IMAGE_FREE_BATCHES_PER_DAY_DEFAULT` (`3`) also exists but is unused
since the R2 revision (images after purchase), and the pipeline cost gate no
longer adds image cost either. Two plain settings have no admin page:
`REDOWEBS_IMAGE_RUN_STALE_MINUTES` (default `30`: a run's queued/running rows
older than this are marked failed when the next run starts, so a crashed
worker can't block the tier) and `REDOWEBS_SECTION_IMAGE_TIMEOUT_SECONDS`
(default `60`, per-request deadline for section images).

Optional fonts: `backend/assets/fonts/` can hold OFL `.ttf`/`.otf` files for
the logo lockup in a new site's ZIP (`brand/logo-full.png`). Without them
Pillow's built-in font is used. The app never downloads fonts; see
`backend/assets/fonts/README.md` for which files to add.

Without the PayPal variables the checkout page says payments aren't available
yet; everything else works. See `docs/paypal-payments-plan.md` for the PayPal
business-account settings card payments need.

Auth is Google SSO only right now (no password signup path) and uses a single
JWT with no refresh token — see `docs/PROGRESS.md`'s Milestone 6 notes.

`.env` is gitignored — never commit it. `.env.example` also documents each of
these inline.

### 2.3 Run database migrations

```powershell
cd "G:\Current Works\ReDoWebs\backend"
.\venv\Scripts\Activate.ps1        # Git Bash: source venv/Scripts/activate
python -m alembic upgrade head
```

Since Phase 2 this also applies the three additive Phase 2 migrations
(`2851f1f6b786` foundations, `f1eb28eeeedb` post-purchase image runs,
`ce82fdaaeb00` image cost per run); run it after pulling.

### 2.4 Start the API server

```powershell
cd "G:\Current Works\ReDoWebs\backend"
.\venv\Scripts\Activate.ps1        # Git Bash: source venv/Scripts/activate
python -m uvicorn app.main:app --host 0.0.0.0 --port 8123
```

Add `--reload` for auto-restart on code changes during development — but
note: if you ever run it *without* `--reload` (e.g. a plain background
session) and then edit `app/main.py`, you must restart the process manually;
edits won't take effect otherwise.

API docs: http://localhost:8123/docs

### 2.5 Start the queue worker(s)

Single worker (a second terminal):

```powershell
cd "G:\Current Works\ReDoWebs\backend"
.\venv\Scripts\Activate.ps1        # Git Bash: source venv/Scripts/activate
python -m app.workers.queue_worker
```

This polls the Postgres-backed `queued_jobs` table and dispatches
crawl/blueprint/generate pipeline stages — no separate broker process to
run, unlike the Celery+Redis setup this replaced.

**Multiple workers** (recommended once more than one user generates at a
time — see `docs/concurrency-scaling-plan.md`): claiming is already safe
for concurrent processes (`claim_next_job()`'s `SELECT ... FOR UPDATE SKIP
LOCKED`), so just run more of the same command in more terminals, or use
the helper script, which starts each in its own window with a distinct
`REDOWEBS_WORKER_ID` for log disambiguation:

```powershell
.\backend\scripts\start_workers.ps1 -Count 2
```

Start at 2 and only step up (`-Count 3`/`-Count 4`) after confirming no
OpenRouter rate-limit errors or DB pool timeouts under load — each
project's blueprint-review step can already burst to 16 concurrent
OpenRouter calls on its own, so total outbound connections scale with
worker count too.

### 2.6 Run the backend test suite

```powershell
cd "G:\Current Works\ReDoWebs\backend"
.\venv\Scripts\Activate.ps1        # Git Bash: source venv/Scripts/activate
python -m pytest
```

## 3. Frontend (Angular 20 + Tailwind v4)

```powershell
cd "G:\Current Works\ReDoWebs\frontend"
npm install
npm start        # ng serve, http://localhost:4200
```

`G:\Current Works\ReDoWebs\frontend\src\app\core\api-config.ts` hardcodes the
backend URL (`http://localhost:8123`) — no environment files yet, so edit
that file directly if it needs to change. The frontend has no Google config
of its own: Google sign-in is a full-page redirect to the backend, which is
the only side that talks to Google (see the `.env` table above).

To type-check or build without serving:

```powershell
cd "G:\Current Works\ReDoWebs\frontend"
npx tsc -p tsconfig.app.json --noEmit
ng build
```

## 4. Admin access

There's no separate admin login — the admin panel reuses the same Google
SSO session every regular user gets. Granting the *admin* role is a
one-time, CLI-only step (never exposed over HTTP, on purpose):

1. Sign in normally once at http://localhost:4200 with the Google account
   you want to make an admin, so a `User` row exists for that email.
2. Promote it:

   ```powershell
   cd "G:\Current Works\ReDoWebs\backend"
   .\venv\Scripts\Activate.ps1        # Git Bash: source venv/Scripts/activate
   python -m scripts.promote_admin you@example.com
   ```

3. Sign out and back in (or just refresh) so the frontend picks up the
   updated `is_admin` flag on the current session, then open
   http://localhost:4200/admin.

The `/admin` route is gated client-side by `adminGuard`
(`frontend/src/app/core/auth.guard.ts`) — a non-admin gets redirected to
`/app`, and a signed-out visitor to `/`. Every `/api/v1/admin/*` endpoint
is independently gated server-side by the `require_admin` dependency
(`backend/app/auth/dependencies.py`, checking `User.is_admin` off the same
JWT), so the client-side guard is a UX convenience, not the actual
security boundary.

To revoke admin access, run the same promotion query in reverse (there's
no `demote_admin` script yet — set `is_admin = false` directly via `psql`
or a one-off script, since this is a rare, deliberately-manual action).

## 5. Alternative: running the backend in Docker

Everything in section 2 above (venv + `uvicorn` + `queue_worker`) can
instead run as containers — see **[DOCKER.md](DOCKER.md)** for the
Dockerfile, the local compose file (connects to the same shared Postgres
this section uses), and a generic cloud/VPS compose file. The frontend
(section 3) isn't containerized — keep running it with `npm start` either
way.

## 5. Bringing everything up (typical dev session order)

1. `G:\Current Works\ReDoWebs\standalone`: `docker compose up -d`
2. `G:\Current Works\ReDoWebs\backend` (terminal 1): activate venv →
   `python -m uvicorn app.main:app --host 0.0.0.0 --port 8123`
3. `G:\Current Works\ReDoWebs\backend` (terminal 2): activate venv →
   `python -m app.workers.queue_worker`
4. `G:\Current Works\ReDoWebs\frontend` (terminal 3): `npm start`
5. Open http://localhost:4200 — you should land on the welcome/sign-in page.

## 6. Shutting everything down

```powershell
# Ctrl+C in the uvicorn, queue worker, and ng serve terminals, then:
cd "G:\Current Works\ReDoWebs\standalone"
docker compose down       # add -v only if you want to wipe the Postgres volume
```
