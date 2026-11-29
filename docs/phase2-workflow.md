# Phase 2 — Development Workflow & Task Board

This is the **single source of truth for Phase 2 build status**. It turns [phase2-implementation-plan.md](phase2-implementation-plan.md) into ordered tasks and defines the develop → test → review loop the agents follow. The requirements behind every task are in [PRD-phase2.md](PRD-phase2.md).

- **How to drive it:** run `/phase2-dev` in Claude Code (`.claude/skills/phase2-dev/SKILL.md`). Each run picks the next ready task, carries it through develop → test → review, updates this board, and stops at the next **USER GATE**.
- **Agents** (`.claude/agents/`):

  | Agent | Model | Job | Can edit code? |
  |---|---|---|---|
  | `phase2-developer` | inherits the session model | Implements one task and writes its unit tests | Yes |
  | `phase2-tester` | **haiku** (cheap) | Runs the offline test suite / Angular build, reports pass/fail against the baseline | No |
  | `phase2-reviewer` | **sonnet** (mid-cost) | Reviews the task's diff against the task's Done-when, PRD §10 and CLAUDE.md rules | No |

  The lead (the main session running `/phase2-dev`) only picks tasks, moves status and makes commits. It doesn't write feature code itself.

---

## Ground rules (every agent, every task)

1. **Paid AI calls never run automatically.** No agent calls OpenRouter, runs a generation, hits `/api/v1/debug/*`, or runs `scripts/image_trial.py --run`. Tests run with `REDOWEBS_OPENROUTER_API_KEY="disabled-for-tests"` (a dummy, NOT empty: in PowerShell 5.1 an empty value deletes the variable and pydantic falls back to the real key in `backend/.env`) so an accidental real call fails instead of costing money. Anything that needs a real AI call is a **USER GATE**: the lead hands over the exact command, and **the user** runs it.
2. **Cheap models for testing.**
   - Agent-side testing uses the haiku tester.
   - Every real test generation the user is asked to run uses `openai/gpt-4o-mini` (text and vision).
   - Image smoke tests use the cheapest image model, `google/gemini-2.5-flash-image`, until M0 picks the default. The model chosen in M0 is used only for quality checks.
   - Never change the production DB model config for a test.
3. **Redesign must not change** (PRD §10). Before a task touches code next to a redesign path, a pinning test for that path must already exist (task T4.0 and the "Pin first" notes below).
4. **Small diffs.** One task = one focused change + its tests. If a task grows past ~400 changed lines, the developer stops and proposes a split.
5. **Security checklist** (from the plan):
   - server-built filenames, paths checked to stay inside `projects/{id}/` or `drafts/{id}/`;
   - ownership + `deleted_at` checks on owner-facing routes;
   - rate limits on anything that costs money;
   - no client-supplied paths.
6. **Logging:** `extra={"event": ...}`, never `print()` in app code (see [LOGGING.md](LOGGING.md)).
7. **Commits:** the lead commits locally after a task is APPROVED (`Phase 2 Tn.m: <title>`, with the Co-Authored-By line). **Never push**; the user pushes.
8. **Loop limits:** at most 2 develop↔test rounds and 2 develop↔review rounds per task. After that the task is marked `blocked` with the reason, and the lead stops and asks the user.

## Test baseline (2026-11-27)

Command (from `backend/`, PowerShell):
```
$env:REDOWEBS_OPENROUTER_API_KEY="disabled-for-tests"; .\venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
```
Result at the start of Phase 2: **590 passed, 1 failed.** The current passed count is the latest row in the Log at the end of this file. Each task must match or beat it.

Known environment-only failure, not a regression: `tests/test_billing_router.py::test_billing_config_is_public_and_reports_disabled_without_credentials`. It reads the real PayPal credentials from `backend/.env`, so it reports `enabled: True`. A task passes when there are no failures beyond this one and the passed count only goes up.

Frontend (client-ng tasks only), from `client-ng/`: `npx ng build --configuration development`. It must succeed with no new errors.

Migrations can't be tested in the SQLite unit-test DB (Project uses Postgres-only types), so `alembic upgrade head` / `downgrade -1` on the local Postgres is a **USER GATE**.

## Task loop (per task)

```
lead: pick first task whose status is `todo` and whose deps are all `done` → set `in_progress`
  └─ phase2-developer: implement + unit tests (+ pin tests first if listed) → summary of files changed
       └─ phase2-tester (haiku): full offline suite (+ ng build if frontend) → PASS / FAIL vs baseline
            FAIL → back to developer (max 2)
       └─ phase2-reviewer (sonnet): diff vs Done-when, PRD §10, CLAUDE.md, security checklist → APPROVE / CHANGES
            CHANGES → developer → tester → reviewer (max 2)
lead: set `done`, record the test count, commit locally, update PROGRESS.md when a milestone completes
lead: if the next task is a USER GATE → stop and hand the user the exact steps
```

Status values: `todo` · `in_progress` · `done` · `blocked (reason)` · `user_gate` · `dropped (reason)`.

> **Re-plan R2 (2026-11-28, user decision):** AI images are a **post-purchase action** with instant switching (PRD R2, plan "R2"). M3, M4, M6 and M7 below are updated, and rows marked `dropped` were replaced. The trial (T0.2) now blocks only T0.3 → M2 → T3.12; everything else in M3/M4 can go ahead.

---

## Task board

### M0 — Image-model trial
| ID | Task | Deps | Status | Notes |
|---|---|---|---|---|
| T0.1 | Trial script + briefs fixture | — | done | commit `33f866c9` |
| T0.2 | **USER GATE:** run the trial (`scripts/image_trial.py`), score `report.html`, send back the scores CSV + `results.csv` + `response_shapes.json` | T0.1 | user_gate | Small run first with `google/gemini-2.5-flash-image` |
| T0.3 | Record the chosen `image_model` + prompt tweaks in PRD Appendix E #1; freeze the prompt wording | T0.2 | deferred (user 2026-11-29: build M2 now against OpenRouter's documented image response, `message.images[].image_url.url` data URLs, as drafted in `scripts/image_trial.py`; default `google/gemini-2.5-flash-image`; the trial runs before first real use, at T3.13) | Prompt wording starts from the trial script's drafts and can be tuned after the trial without code changes beyond the prompt constants |

### M1 — Foundations (no visible change)
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T1.1 | Alembic migration `phase2_foundations` (down_revision `e7b1c4d9a2f6`), additive only. Adds: `projects.kind` default `'redesign'`, `projects.brand_draft_id`, `source_url` DROP NOT NULL, the `project_drafts` table (with a partial unique index on `(user_id, kind) WHERE submitted_project_id IS NULL`) and the `image_batches` table. New models `ProjectDraft` and `ImageBatch`, exported from `app/models/__init__.py`. `SubmissionLog.url` stays NOT NULL | — | done | Models import; downgrade reverses everything; suite green. Migration `2851f1f6b786`; adds `image_batches.user_id` (for the daily free-batch count). `status`/`is_free` have Python defaults only, so insert through the ORM |
| T1.2 | Settings. `config.py` defaults: `image_model`, `image_qc_model`, and the numeric settings from plan M1. `model_config_service.get_image_model` / `get_image_qc_model` (the QC model falls back to the vision model). `cost_settings_service` getters for the numeric keys | — | done | New unit tests: default and DB-override cases for every getter |
| T1.3 | `services/project_display.py::project_display_source()`, used in every response that has `source_url: str` (user list and status, admin projects/users/costs, `admin_analytics_service` dataclasses). Schemas gain `kind: str = "redesign"` | T1.1 | done | `test_project_display.py`. Redesign responses are byte-identical apart from the added `kind` field |
| T1.4 | Admin project search also matches the current blueprint's `site_name` | T1.1 | done | Unit test on the query builder or the service |
| T1.5 | **USER GATE:** run `alembic upgrade head`, then `downgrade -1`, then `upgrade head` again on the local DB; open the admin projects page and the history page in client-ng | T1.1–T1.4 | done (user confirmed 2026-11-27: migration ran fine) | Alembic targets `localhost:5432/redowebs` (checked). client-ng has `USE_PRODUCTION_API_LOCALLY = true` in `core/api-config.ts`; set it to `false` for local checks, and the same goes for every later UI gate |

### M2 — Image agent core (needs T0.3)
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T2.1 | `openrouter_client.generate_images()`, written against OpenRouter's documented response (data URLs under `message.images[]`, as the trial script parses it); keep the parser tolerant (also `content` parts with `image_url`) so the trial's real `response_shapes.json` can only add cases | — (T0.3 deferred) | done | Mocked-HTTP tests for every shape M0 saw, plus refusal / no-image |
| T2.2 | `app/ai/image_postprocess.py`: background removal, trim/square, light/dark variants, coverage/bbox checks, ratio crop/fit, `render_logo_full`, favicons | — | done | Fixture-image tests (independent of M0, can run early) |
| T2.3 | `app/ai/image_agent.py`: style block, prompt builder with fixed clauses, QC prompt, `qc_candidate`, `passes()` | — (T0.3 deferred) | done | Prompt-clause tests; `passes()` rejects text, watermark, low score and malformed QC |
| T2.4 | `image_agent.run_batch`: generate → postprocess → QC → regenerate failed slots once | T2.1–T2.3 | done | Fake client + fake QC tests (fewer than n candidates, regenerate-once). From the T2.2 review: (a) add a local-font resolver for `render_logo_full`, e.g. bundle a few OFL Google font TTFs, or it always uses Pillow's plain default font; (b) the light logo variant is the original unless the mark is very light; (c) disk writes still go through `process_generated_image` (T2.5). From the T2.1 review: (d) enforce a byte cap and Pillow `MAX_IMAGE_PIXELS` when re-encoding `GeneratedImage.data` (never store it raw); (e) keep n ≤ `IMAGE_MAX_CONCURRENCY` (4) per `generate_images` call or pass a smaller `timeout` (worst case ~6 min per request with retries), and fix the "~2 min" comment on `DEFAULT_IMAGE_TIMEOUT_SECONDS`; (f) only pass server-built, resolved paths as `reference_image`, and handle a missing file; (g) don't wrap `generate_images` in a second thread pool |
| T2.5 | `brand_assets_service.process_generated_image()`, a new function; `process_image_bytes` untouched | — | done | Tests; `test_brand_assets.py` unchanged and green |

### M3 — Drafts API + post-purchase image runs (R2)
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T3.1 | `services/image_credit_service.py`: free / daily cap / 2-credit decision, charge only on success, key `image_regen:{draft}:{role}:{n}` | T1.1, T1.2 | done | Unit tests from plan M3, including the two-concurrent-requests case. Pass `db=` to the T1.2 getters (each opens its own session otherwise) |
| T3.2 | `app/ai/image_moderation.py` + `prompts/moderation/blocklist.txt` | — | done | Blocklist + fail-open tests. Known v1 false positive: "<ambiguous word> Style …" names (e.g. "Target Style Fitness") are refused; tune after launch from the refusal logs |
| T3.3 | `schemas/draft.py`, `ai/brief_industries.py`, `routers/drafts.py` (create/resume, get, patch, industries, select/upload, serve image) | T1.1 | done | `test_drafts_router.py`: ownership, resume, merge, cross-draft rejection |
| T3.4 | ~~Draft image-batch task + routes~~ | — | dropped (R2: replaced by T3.7–T3.12) | The T3.1/T3.4 review notes carry over to T3.8 and T3.12: honour the quote, 409 on a concurrent run, `InsufficientCreditsError` → failed and uncharged, never delete charged rows, `BrandAssetError` = failed candidate |
| T3.5 | `image_gen.*` log events | T3.12 | done | `test_logging`-style assertions on event names. Includes `image_gen.refused` (with the source: blocklist or llm), usage logged as `purpose="image_moderation"`, and enough fields to track the refusal rate for tuning the blocklist (from the T3.2 review). Fields: `project_id`, `tier`, `run_number`, `role`, `model`, `cost_usd`; plus `image_gen.applied` for switches Purposes: `image_generation`, `image_qc`, `image_moderation` (from the T2.3 review). |
| T3.7 | R2 migration (additive, `down_revision 2851f1f6b786`): `image_batches.tier`, `run_number`, `quoted_credits`; new table `brand_image_selections` (unique `project_id, tier, role`; `batch_id`, `candidate_id` null = Original, `original_ref`, `version`, timestamps) + model | T1.1 | done | Models import; a working downgrade; suite green. The user runs `alembic upgrade head` at T3.13 |
| T3.8 | Rework `image_credit_service` for runs: `decide_run_charge` (run 1 per purchased tier included, then `image_regen_credits`), `quote_run`, `settle_run` (lock the project, then the wallet; never above `quoted_credits`; 0 passed → no charge), key `image_regen:{project}:{tier}:{n}`. Remove the per-draft and daily-cap logic and its tests | T3.7, T3.1 | done | Unit tests: run 1 included, run 2 charged, refused/empty is free and doesn't use up the included run, quote honoured, insufficient balance → raises, nothing written. From the T3.7 review: compute `run_number` (max + 1) while holding the project row lock; the index is not unique |
| T3.9 | `services/brand_swap_service.py`: `apply_selection` / `restore_original` / `reapply_if_selected`, across `generated/{tier}/`, `full/` and `seo/`. Stable `images/brand-{role}.*`; references found by `original_ref` (redesign) or `data-rdw` anchors (new sites); updates width/height; deletes the cached ZIP; bumps `version` | T3.7, T4.9 | done | Fixture-site tests: apply → switch → Original restores byte-identical HTML/CSS; paths can't escape `projects/{id}/`; a nested `full/`/`seo/` copy is updated; a redesign fixture where the generator didn't use the hero → reported as `not_used`, no file change. From the T4.9 review: the light and dark logo `<img>` both carry `data-rdw="logo"`; tell them apart by `src` containing `brand-logo-dark.` and keep that distinction (or swap both with the right variant); guard the case of a dark logo file without a light one |
| T3.10 | Reapply hook: `tasks_full_site` and `tasks_seo` call `reapply_if_selected` at the end of a successful run | T3.9, T4.0 | done | **Pin first:** with no selection row the outputs and session calls are unchanged (extend the T4.0 pins); with a selection, the new `full/`/`seo/` output uses the chosen image From the T3.9 review (required): (a) the callers of `apply_selection` / `restore_original` / `reapply_if_selected` must hold a per-(project, tier) lock that works across the API and the worker (`SELECT … FOR UPDATE` on the project row or `pg_advisory_xact_lock`), and the service docstring should say so; (b) in the SEO-rewritten-copy `_undo` fallback, reset rewritten `<img>` width/height from the original file's real size (`_set_dims`); (c) make `apply_selection` crash-safe: save the journal in a `try/finally` around the file edits. |
| T3.11 | `routers/brand_images.py` GET (runs + candidates + selection + `next_run_credits` + `v`), serve candidate, POST select; `tier_actions[tier]` gains `brand_images_available` / `brand_images_status` (additive) | T3.8, T3.9 | done | Owner/`deleted_at`/purchase-gated tests; 409 while a full-site/SEO job for the tier is running; existing `tier_actions` fields unchanged (`test_downloads.py`) From the T3.9 review: (a) `preview_service.resolve_safe_path` must refuse a first path segment of `brand_candidates` or `brand_swap` (PRD FR-P2-55), with token-route tests for each folder; (b) the same per-tier lock as T3.10 around select; (c) the new-site ZIP's `brand/` folder (`new_site_zip.build_brand_files`) should follow the applied logo candidate, not only `brand_assets/` (FR-P2-49: the ZIP follows the choice); (d) fix the stale "/preview mount" wording in the `brand_swap_service` docstring (CLAUDE.md wording goes into T9.3). From the T3.10 review (required): take `brand_swap_service.tier_lock(db, project.id, tier)` **before** any selection or batch row lock, then commit; return 409 while `is_project_busy` or a full-site/SEO job for the tier is running; check `deleted_at`; tighten the `brand_swap_service` locking docstring to "no selection/batch row lock taken before it". |
| T3.12 | `workers/tasks_images.run_brand_images_task` (logo ×3 + hero ×3, + `section_image_count` sections for new sites, auto-applied) + registration in `queue_worker.py` + `POST …/brand-images` start route (quote, 402, 409 while a run is active) | T2.4, T3.2, T3.8, T3.11 | done | Fake-agent tests: success charges per the quote; refusal/empty doesn't; status transitions; candidates in `brand_candidates/{tier}/{run}/` via `process_generated_image`. From the T3.8 review: (a) a staleness rule so a crashed worker's `queued`/`running` rows don't 409 the tier forever (e.g. rows older than N min are marked failed before `has_active_run`); (b) make a repeat `settle_run` a true no-op when the run's ledger key already exists (today it re-stamps `charged_credits`, which could overwrite a real charge with 0 after a price change); (c) `InsufficientCreditsError` from `settle_run` → mark the run failed and uncharged. `sum(charged_credits)` over a run is its charge (T8.5) From the T3.9 review: write candidate `path` as `brand_candidates/{tier}/{run}/{file}`, relative to the project root (`resolve_candidate_path` relies on it). From the T3.10 review: never take `tier_lock` while holding an `image_batches` row lock (lock order: tier_lock first). From the T3.11 review: (a) candidate ids unique per (project, tier) across roles and runs (e.g. include role + run, or a uuid), because the serve route looks up by id only; (b) write only user-safe keys into `candidates[].qc` (no model names or raw provider errors); (c) optionally refresh the project after `tier_lock` in `switch_blocked` (`populate_existing`). From the T6.1 review: client-ng's `startBrandImageRun` expects an empty body and `{run_number, quoted_credits}`; match it or update the client. From the T2.3 review: log QC usage as `purpose="image_qc"` (generation as `image_generation`, moderation as `image_moderation`); consider dropping the description from `qc_user_text`, or add an adversarial-name QC test. From the T2.4 review: build `rel_dir` exactly as `brand_candidates/{tier}/{run}` and pass `id_prefix` like `r{run}`; bound section latency (cap the section count or pass a smaller `timeout`) to keep a run near PRD §7's ~2 min; check the logo QC wording on a real run. |
| T3.13 | **USER GATE:** run the small image trial first (`scripts/image_trial.py --briefs bakery --roles logo --n 2 --run`) and send `response_shapes.json`; then `alembic upgrade head`; on a purchased tier run Generate logo & hero through Swagger with `google/gemini-2.5-flash-image`, switch logo and hero, check the preview and the ZIP, run a 2nd (paid) run | T3.5 | user_gate | Also start two runs at once for the same tier, to check the real Postgres lock and the 409. Include `alembic downgrade -1` + `upgrade head` once, to check the R2 migration on real Postgres (T3.7 was round-tripped on SQLite only) Also watch for OpenRouter 429s (up to ~12 concurrent image calls per new-site run) and check the logo QC wording. |

### M4 — Brief → blueprint + pipeline + submit
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T4.0 | **Pin first (no behaviour change):** tests that freeze `site_generator.TECH_CONSTRAINTS`, the Call B content prompt, `render_design_md_compat` output for an existing fixture, the `/projects` + `/with-brand-assets` responses and enqueued payloads, and `latest_page_count` with a snapshot | — | done | Pins pass on the current code |
| T4.1 | `ai/brief_blueprint.py`: `STYLE_CARDS`, `build_scraped_document`, `build_metadata_stub` | T3.3 | done | Mapping tests (page URLs, nav, color fallback chain, category) |
| T4.2 | `blueprint_review`: the `source_kind` kwarg, the `CONTENT_SYSTEM_PROMPT_FROM_BRIEF` constant, the `enforce_faq_from_brief` guard | T4.0 | done | Default prompt unchanged (pin); fabricated FAQ dropped. Minor guard gaps left for T9 hardening: strip U+00AD and zero-width characters, map U+2212 in `_normalize_claim_text`, add "moneyback". T4.6 should cap the `brief_text` length |
| T4.3 | `site_generator`: `TECH_CONSTRAINTS_NEW_SITE` + the dark-logo branch | T4.0 | done | Redesign pin unchanged; `kind == "new"` selects the variant. Optional later wording tweak: the addendum could say "use the filename given in the page list", to avoid ambiguity on nested paths; the full-site batch map already resolves them. From the T4.1 review: the new-site constraints should tell the model the page URLs are internal placeholders and that it must never write `example.invalid` into canonical or og:url (the preview skips the SEO finalize pass) |
| T4.4 | `cost_estimation_service`: `extra_fixed_usd` | — | done | Default 0 keeps the old result |
| T4.5 | `tier_actions_service.latest_page_count`: blueprint fallback for `kind == "new"` only | T4.0, T1.1 | done | Pin + new-site test |
| T4.6 | `workers/tasks_brief.build_brief_blueprint_task` (cost gate reused, same fan-out; R2: no images) + registration | T4.1–T4.4, T4.9 | done | **R2: no section images in this stage** (they come after purchase); pass `extra_fixed_usd=0`. Fan-out count equals enabled tiers. If `_apply_cost_gate` or shared code moves out of `tasks_blueprint`, the T4.0 `extract_blueprint_task` pins pin the full session call order: relax them only to the events redesign can see (pipeline kwargs, enqueue payloads, final status), consciously, never by blindly re-recording. From the T4.1 review: pass `domain=answers.domain` explicitly (the mapper ignores `answers.domain`), and add a test that a site without a domain gives `site_origin_from_url(stub["source_url"]) is None`. From the T4.5 review: (a) a guard test that every `latest_page_count(` call in `backend/app` passes `kind=`; (b) a test that a paid multi-page new site keeps `snapshot/` and `brand_assets/` in `plan_project_cleanup` until full-site succeeds. The metadata.json written here must contain `page_count` |
| T4.7 | `_create_project` refactor (same behaviour) + `POST /projects/new-site` + `credits_for_initial_generation` | T4.0, T4.6 | done | **R2:** logo and hero are optional (upload, or "after I buy" = no file); copy the draft's uploads to `brand_assets/`. From the T4.6 review: the `build_brief_blueprint` stage copies the draft's selected files with the idempotent `draft_service.copy_selection_to_project`, so **don't delete the draft's files at submit**. Leave them to T9.2's daily expiry, or copy at submit first. Enqueue payload: `{"project_id", "tier_keys"}`, with `kind="new"` and `brand_draft_id=draft.id` on the project. T4.0 pins still pass; new-site validation tests; route-level tests that a null-URL project renders in the user list, status and admin detail (from the T1.3 review). `Project.source_url` for a new site is either `https://{domain}/` or NULL, never `example.invalid` (`tasks_seo` falls back to it) |
| T4.8 | **USER GATE:** create one 3-page new site end to end via the API, with `openai/gpt-4o-mini` set on the tier and as the vision model **for the test only**; then buy a tier and run Generate all pages | T4.7, T4.10 | user_gate | — |
| T4.9 | New-site generator (R2, `kind == "new"` only): a text wordmark when there's no logo file, a palette-gradient hero when there's no hero file, styled section-image slots, and `data-rdw="logo\|hero\|section-N"` anchors on those elements | T4.3 | done | Redesign `TECH_CONSTRAINTS` pin unchanged; tests that the new-site constraints name the anchors, and pick the wordmark/gradient wording only when the file is missing |
| T4.10 | From-brief review for new-site inner pages: `tasks_full_site` passes `source_kind="new"` and `brief_text=build_brief_text(...)` (draft answers from the DB) when `project.kind == "new"` | T4.6 | done | From the T4.6 review: today new-site inner pages get the redesign Call B prompt and skip `enforce_faq_from_brief`. **Pin first:** the `generate_full_site_task` review call for redesign is unchanged. Test that a new site passes the from-brief kwargs, and that a missing draft falls back safely (no FAQ = empty, never fabricated) |

### M5 — Placeholders, empty boxes, SEO/ZIP
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T5.1 | Schema: `placeholder_fields` / `placeholder` (optional, with defaults) | T4.0 | done | `test_blueprint_schema.py` still loads the old fixtures |
| T5.2 | Mapping: obvious-fake contact values; empty testimonial/pricing/team boxes (no invented content) | T5.1, T4.1 | done | No names, quotes or prices in empty boxes |
| T5.3 | `render_design_md_compat` placeholder lines, only when placeholders exist | T5.1 | done | Redesign `design.md` pin unchanged. From the T5.2 review (required): today the fake email/phone/address render as plain "Email: …" lines (`blueprint_legacy_compat.py:134-141`). Mark them as placeholders and tell the generator to show them as visibly sample text, **never as `mailto:`/`tel:` links**. Empty testimonial/pricing/team boxes render as visibly empty "add your own" boxes |
| T5.4 | `seo_postprocess.blueprint_facts` skips placeholders; one-line SEO prompt note | T5.1 | done | Placeholder phone/email absent from JSON-LD after `finalize_seo`. From the T5.2 review (required): `seo_postprocess.py:244-249` builds allowed facts from `sections.contact.*` and ignores `placeholder_fields`, so fakes currently pass the no-fabrication check. Exclude listed fields, and ignore `placeholder=True` items. Optional hardening: a code guard so `cta_href` from the new-site review can't introduce a `tel:`/`mailto:` that isn't in the user's answers |
| T5.5 | ZIP (new sites only): `REPLACE-BEFORE-LAUNCH.md`, `brand/` logo files, favicons | T5.2, T2.2 | done | Redesign ZIP file list unchanged (`test_download_service.py`). From the T5.4 review (required): run the placeholder `tel:`/`mailto:` unlink (move `seo_postprocess._unlink_placeholder_contacts` and its inputs into a shared helper) on the ZIP contents for `kind == "new"`, so tiers and downloads that skipped SEO are covered too |

### M6 — client-ng UI
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T6.1 | API service + models (drafts, brand-image runs/select, `submitNewSite`, optional `kind`) | T3.11, T4.7 | done | `ng build` passes |
| T6.2 | Home toggle (redesign branch markup moved unchanged) | T6.1 | done | `ng build`; redesign form identical |
| T6.3 | Wizard shell + steps 1–5, 8, 9 (autosave + `localStorage` mirror) | T6.2 | done | `ng build` |
| T6.4 | Wizard steps 6–7: Upload, or "Create with AI after I buy" (R2: no candidate picker in the wizard) | T6.3 | done | `ng build` |
| T6.5 | Submit + progress/history/project copy for `kind === 'new'` | T6.4 | done | `ng build`; redesign rendering untouched. From the T6.3 review: set `submitAvailable` and wire `submit()` (save any unsaved step → `submitNewSite` → `clearMirror(draftId)` → `wallet.refresh()` → `/projects/:id`); clear the wizard's localStorage mirror on sign-out (it holds contact details); in `services-step` mark the first title input `aria-invalid` and point `aria-describedby` at `nsw-services-error` so `focusFirstInvalid()` has a target; a plain click shouldn't count as an edit (`onEdited` `click` listener) |
| T6.8 | Remove an uploaded logo/hero in the wizard: small additive backend route (e.g. `DELETE /api/v1/drafts/{id}/selection/{role}`, owner-scoped, clears `selected_{role}`) + client-ng re-enables "Create with AI after I buy" after an upload | T6.4 | done | From the T6.4 review (contract gap: today an upload can be replaced but not removed). Router tests: ownership, submitted/expired drafts, idempotent clear; `ng build` |
| T6.7 | Project page post-purchase **Generate logo & hero** panel: button with an Included/2-credit badge, polled progress, Logo/Hero thumbnail rows (Original + candidates), click to apply, iframe reload with `v`, Generate 3 more, the "may resemble" note | T6.1, T3.12 | done | `ng build`; tiers without a purchase show nothing new. Candidate `image_url`s need the bearer token: fetch them as blobs (object URLs), not a plain `<img src>` `run_active` is false once a run is stale (T3.12), so the button comes back after a crashed worker. Update the stale "backend route lands in T3.12" comment in `redowebs-api.service.ts`. |
| T6.6 | **USER GATE:** manual QA (phone width, keyboard, resume after closing the tab, insufficient balance, a full new site with gpt-4o-mini) | T6.5, T6.7, T6.8 | user_gate | — |

### M7 — Redesign pop-up (R2: copy line only)
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T7.1 | ~~Optional `brand_draft_id` on `/with-brand-assets`~~ | — | dropped (R2: no AI in the pop-up; `projects.brand_draft_id` stays unused) | — |
| T7.2 | `brand-assets-dialog`: one copy line, "Want an AI logo? You can create one after you buy a design." | — | done | `ng build`; behaviour unchanged |
| T7.3 | **USER GATE:** redesign end to end (gpt-4o-mini): buy a tier, Generate logo & hero, switch both, Generate all pages + SEO keep the choice, the ZIP has it | T7.2, T6.7, T3.10 | user_gate | — |

### M8 — Admin
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T8.1 | Model config: `image_model`, `image_qc_model` | T1.2 | done | Admin permission test |
| T8.2 | Settings page: the numeric settings + people toggle | T1.2 | done | Admin permission test. Reject NaN/inf at the router (`_get_int` raises on NaN); warn in the UI when the regen or new-site credits are set to 0 |
| T8.3 | Projects list `kind` column/filter | T1.3 | done | Test |
| T8.4 | Project page: brief, image runs per tier (candidates, QC, charge, applied choice), image cost line | T3.12, T4.6 | in_progress | Test + `ng build`. Note: `ProjectDraft.created_at` means "start of the current draft lifecycle" (it is reset on expiry), not the first creation time. For new sites, `projects.estimated_generation_cost_usd` includes the section-image estimate, and `total ≠ sum(per_tier)`. If the view shows per-tier numbers, show images as their own line |
| T8.5 | Users page: image runs (included / paid) per user | T3.12 | todo | Test From the T3.12 review: sum `charged_credits` per run; only logo/hero roles decide whether the included run was used. |

### M9 — Hardening & docs
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T9.1 | Rate limits on Phase 2 routes (plan agreed 2026-11-29): (1) new key function `user_or_ip` (user id from the bearer token when signed in, else the T9.1a client IP) for signed-in routes, so users behind one office NAT don't share a bucket; (2) `POST …/brand-images` (start a run): `rate_limit_image_run` default `"5/minute;30/day"`, keyed per user; (3) `POST …/brand-images/select`: `rate_limit_image_select` `"60/minute"`; (4) `GET …/brand-images/{candidate_id}` and `GET /drafts/{id}/images/…`: `rate_limit_image_serve` `"240/minute"`; (5) `PATCH /drafts/{id}` (autosave): `rate_limit_draft_save` `"60/minute"`; (6) `/projects/new-site` keeps `rate_limit_submit` (already on it since T4.7); upload/clear keep `rate_limit_draft_upload`. All values env settings in `config.py`, documented in INSTALLATION/RAILWAY. Existing routes' limits and keys unchanged | T9.1a, T3.12 | done | Tests: each new limit returns 429 at N+1; a second user isn't affected (user key); signed-out routes still key by IP; existing limit tests unchanged. client-ng shows a friendly 429 message on the image panel and autosave |
| T9.1a | Rate-limit key behind Railway's proxy (split from T9.1, user OK 2026-11-29): a trusted client-IP key function for the slowapi `limiter` (forwarded-for honoured only from trusted proxy hops; plain `get_remote_address` locally), plus whatever uvicorn/start-script settings are needed | — | done | Tests: direct client, one trusted proxy hop, a spoofed `X-Forwarded-For` from an untrusted peer, multiple hops; config documented in RAILWAY.md. Existing limits and their values unchanged |
| T9.2 | `storage_cleanup_service.cleanup_expired_drafts` (new function, same daily hook) | T3.3 | done | Unit tests; `plan_project_cleanup` untouched |
| T9.3 | Docs: INSTALLATION (env vars), LOGGING (events), RAILWAY (`drafts/` on the volume), PROGRESS | all | todo | Small cleanups collected from reviews: `new_site_zip.render_checklist(None)` should say the checklist "could not be generated", not "nothing to replace"; make `site_generator._page_output_filenames` public to drop the lazy-import workaround; from the T4.7 review: a small test that `generate_tier_task` spends `credits_for_initial_generation(...)`, and note that a failed enqueue commit after `/new-site` leaves a `pending` project with a consumed draft (same pattern as redesign); CLAUDE.md says "/preview static-file mount", but it's a token route (`routers/preview.py`); correct it (from the T3.9 review); from the T6.5 review: History can't show a new site's name when a domain is set (`ProjectListItem` has no `site_name`; add a display name to the list schema), and a new project's page briefly shows redesign wording before the first poll; from the T4.10 review: make `tasks_brief._load_draft` + the brief-building a public shared helper (e.g. in `draft_service`) used by both the brief stage and full-site; R2: hide the unused "free batches per day" field on the admin cost-gate page and in docs; give `AdminVisionModelUpdateRequest` the same max_length 128 + strip as the image models (pre-existing: over 128 chars gives a 500); optionally log `admin.model_config.changed` on the model-config PUTs; the old `/cost-gate/threshold` and `/usd-per-credit` PUTs still give a 500 on NaN/Infinity (reuse `_phase2_update_body`'s parsing); show the server's 422 detail on the admin cost-gate page; a test that a failure partway through the phase2-settings write loop commits nothing; admin projects list search label → "Search by URL or site name" (client-ng `admin-projects-list.component.html`); a kind + status/tier combination test for the admin list; decide (user) whether the pre-existing generic `ai.call.failed` line (up to 500 chars of the provider error, all AI calls) should also be trimmed (from the T3.5 review); switch `routers/crawl.py` `submitted_ip`/audit IP to `rate_limit.client_ip` (from the T9.1a review); add `storage.draft_cleanup` and `storage.cleanup_pass_failed` to LOGGING.md; consider an index on `project_drafts.expires_at` if the table grows |
| T9.3a | Backend cleanups from reviews (split from T9.3, user OK 2026-11-29): `new_site_zip.render_checklist(None)` says the checklist "could not be generated"; make `site_generator._page_output_filenames` public (drop the lazy-import workaround); a test that `generate_tier_task` spends `credits_for_initial_generation(...)`; public shared draft-load + brief-building helper in `draft_service` used by `tasks_brief` and `tasks_full_site`; `AdminVisionModelUpdateRequest` max_length 128 + strip; the old `/cost-gate/threshold` and `/usd-per-credit` PUTs give 422 (not 500) on NaN/Infinity; a test that a failure partway through the phase2-settings write loop commits nothing; a kind + status/tier combination test for the admin list; additive `site_name` (display name) on `ProjectListItem`; from the T6.7 review: expose whether section images were placed (e.g. `sections_applied` on the run, or bump `preview_version` when they are) and an owner-only Original thumbnail URL for logo/hero | T9.1a | todo | Suite green, redesign pins unchanged; every response change is additive |
| T9.3b | client-ng cleanups from reviews (split from T9.3): hide the unused "free batches per day" field on the admin cost-gate page; show the server's 422 detail there; admin projects search label → "Search by URL or site name"; History shows the new `site_name` for new sites; avoid the redesign-wording flash on a new project's page (e.g. pass `kind` in router state from the wizard submit) | T9.3a | todo | `ng build`; redesign rendering unchanged |
| T9.3c | Docs now (split from T9.3): CLAUDE.md `/preview` wording (it's a token route, `routers/preview.py`, not a static mount) and a pointer to Phase 2 R2; LOGGING.md: the Phase 2 events that already exist (`storage.draft_cleanup`, `storage.cleanup_pass_failed`, `brief.*`, `brand_swap.*`, `image_gen.run_started`/`charged`, `full_site.brief_missing`, `admin.phase2_settings_updated`); RAILWAY.md: `drafts/` and `brand_candidates/` live on the volume; RAILWAY.md one line: rate-limit counts are per API process (from the T9.1 review) | T9.3b | todo | Docs only. The settled-decision bullet for placeholders stays for T9.4 |
| T9.4 | **USER GATE:** sign off the placeholder exception → the lead adds the Phase 2 settled-decision bullet to CLAUDE.md with the date | T9.3 | user_gate | — |
| T9.5 | **USER GATE:** final regression: one real redesign compared against a pre-Phase-2 run; one new site; `frontend/` against the new backend | T9.4 | user_gate | — |

## Parallel-safe tasks while M0 waits

Order from 2026-11-29 (user: build image generation now): **T9.1a → T2.1 → T2.3 → T2.4 → T3.12 → T3.5 → T6.7 → T9.1 → T8.4 → T8.5 → T9.3a → T9.3b → T9.3c**, then gates T4.8, T3.13, T6.6, T7.3. Earlier R2 order without the trial: **T4.9 → T4.6 → T4.7 → T4.10** (then gate T4.8), **T3.7 → T3.8 → T3.9 → T3.10 → T3.11**, **T7.2**, then the M6 wizard tasks. Only T0.3 → T2.1/T2.3/T2.4 → T3.12 → T3.5 → T3.13 and T6.7 wait for the trial. The lead runs one task at a time, because the agents share one working tree.

## Log

| Date | Task | Result | Tests | Commit |
|---|---|---|---|---|
| 2026-11-26 | T0.1 | done | 590 passed / 1 env-failure | `33f866c9` |
| 2026-11-27 | T1.1 | done (tester PASS, reviewer APPROVE, 1 round) | 596 passed / 1 env-failure | `96a19d14` |
| 2026-11-27 | T1.2 | done (tester PASS, reviewer APPROVE, 1 round) | 633 passed / 1 env-failure | `94dac6b8` |
| 2026-11-27 | T1.3 | done (tester PASS, reviewer APPROVE, 1 round) | 648 passed / 1 env-failure | `d8cc35bc` |
| 2026-11-27 | T1.4 | done (tester PASS, reviewer APPROVE, 1 round) | 654 passed / 1 env-failure | `47d1f29b` |
| 2026-11-27 | T2.2 | done (tester PASS, reviewer APPROVE, 1 round) | 681 passed / 1 env-failure | `f4072e04` |
| 2026-11-27 | T2.5 | done (tester PASS, reviewer APPROVE, 1 round) | 722 passed / 1 env-failure | `311544e7` |
| 2026-11-27 | T1.5 | done (user ran the migration on the local DB) | — | — |
| 2026-11-27 | T3.1 | done (tester PASS, reviewer APPROVE, 1 round) | 754 passed / 1 env-failure | `083212bf` |
| 2026-11-27 | T3.2 | done (tester PASS ×2, reviewer CHANGES → APPROVE, 2 rounds: fixed false positives on repair shops, resellers and names) | 820 passed / 1 env-failure | `e6fc9eff` |
| 2026-11-27 | T3.3 | done (tester PASS ×2, reviewer CHANGES → APPROVE, 2 rounds: upload rate limit, hide pre-reset batches, JSONB hook moved to conftest). ~865 non-test lines, accepted as one task | 856 passed / 1 env-failure | `1582cdf5` |
| 2026-11-27 | T4.0 | done (tester PASS ×2, reviewer APPROVE ×2; the extra pins the reviewer asked for were added in the same task) | 880 passed / 1 env-failure | `1c5ab5fb` |
| 2026-11-27 | T4.1 | done (tester PASS, reviewer APPROVE, 1 round) | 917 passed / 1 env-failure | `cbb562ab` |
| 2026-11-27 | T4.2 | done (tester PASS ×2, reviewer APPROVE ×2; word-bounded stems and fallback logging added after the first review) | 963 passed / 1 env-failure | `385e843f` |
| 2026-11-27 | T4.3 | done (tester PASS, reviewer APPROVE, 1 round) | 977 passed / 1 env-failure | `094c2331` |
| 2026-11-27 | T4.4 | done (tester PASS, reviewer APPROVE, 1 round) | 985 passed / 1 env-failure | `7c7d8d24` |
| 2026-11-27 | T4.5 | done (tester PASS, reviewer APPROVE, 1 round) | 998 passed / 1 env-failure | `ec3a57a8` |
| 2026-11-27 | T5.1 | done (tester PASS, reviewer APPROVE, 1 round) | 1006 passed / 1 env-failure | `e0a90a6a` |
| 2026-11-27 | T5.2 | done (tester PASS, reviewer APPROVE, 1 round). Every new site's home page shows the fake contact block until the user fills it in (interview decision) | 1020 passed / 1 env-failure | `47f62798` |
| 2026-11-27 | T5.3 | done (tester PASS, reviewer APPROVE, 1 round). Hours-only fake contact is dropped on purpose (the Contact section needs email, phone or address) | 1028 passed / 1 env-failure | `d14486f0` |
| 2026-11-27 | T5.4 | done (tester PASS, reviewer APPROVE, 1 round) | 1042 passed / 1 env-failure | `21d9965d` |
| 2026-11-27 | T5.5 | done (tester PASS, reviewer APPROVE, 1 round). **M5 code complete** | 1057 passed / 1 env-failure | `ebb45c35` |
| 2026-11-27 | T8.1 | done (tester PASS ×3, reviewer CHANGES → APPROVE, 2 rounds: length/strip validation; a stray validator on the vision response was caught by the tester and reverted) | 1084 passed / 1 env-failure | `5b314559` |
| 2026-11-27 | T8.2 | done (tester PASS, reviewer APPROVE, 1 round) | 1118 passed / 1 env-failure | `5b16ea74` |
| 2026-11-27 | T8.3 | done (tester PASS, reviewer APPROVE, 1 round) | 1128 passed / 1 env-failure | `f5b8b8f3` |
| 2026-11-27 | T9.2 | done (tester PASS, reviewer APPROVE, 1 round). **Every task that doesn't need the M0 trial is now done** | 1142 passed / 1 env-failure | see git log |
| 2026-11-28 | R2 re-plan | AI images move to after purchase (user decision); PRD/plan/board updated | — | `a41b2433` |
| 2026-11-28 | T4.9 | done (tester PASS, reviewer APPROVE, 1 round) | 1159 passed / 1 env-failure | see git log |
| 2026-11-28 | T4.6 | done (tester PASS ×2, reviewer CHANGES → APPROVE, 2 rounds: the user's business name now always wins over Call A). Follow-ups added: T4.7 note, new T4.10 | 1189 passed / 1 env-failure | see git log |
| 2026-11-28 | T4.7 | done (tester PASS, reviewer APPROVE, 1 round). The draft's images are copied at submit as well as in the stage; draft files are left to the T9.2 expiry | 1214 passed / 1 env-failure | see git log |
| 2026-11-28 | T4.10 | done (tester PASS, reviewer APPROVE, 1 round). New-site inner pages are reviewed from the brief; a missing draft gives a no-facts brief, never the redesign prompt. **M4 code complete** (T4.8 gate open) | 1225 passed / 1 env-failure | see git log |
| 2026-11-28 | T3.7 | done (tester PASS, reviewer APPROVE, 1 round). Migration `f1eb28eeeedb` (not yet run on Postgres: T3.13) | 1230 passed / 1 env-failure | see git log |
| 2026-11-28 | T3.8 | done (tester PASS, reviewer APPROVE, 1 round). Scope widened by the lead: the Phase 2-only `free_batches_left_today` was removed from the draft response. The count drop is the 9 removed daily-cap test cases | 1221 passed / 1 env-failure | see git log |
| 2026-11-28 | T3.9 | done (tester PASS, reviewer APPROVE, 1 round). Follow-ups (lock, SEO-copy width/height, crash-safe journal, `/preview` deny-list, ZIP `brand/` follows the choice) added to T3.10 and T3.11 | 1231 passed / 1 env-failure | see git log |
| 2026-11-29 | T3.10 | done (tester PASS, reviewer APPROVE, 1 round). Full-site and SEO keep the applied choice; per-tier advisory lock; crash-safe journal; SEO-copy width/height restore | 1245 passed / 1 env-failure | see git log |
| 2026-11-29 | T3.11 | done (tester PASS, reviewer APPROVE, 1 round). Brand-images list/serve/select routes, `tier_actions` additive fields, `/preview` deny-list, ZIP `brand/` follows the applied logo | 1280 passed / 1 env-failure | see git log |
| 2026-11-29 | T7.2 | done (tester PASS, reviewer APPROVE, 1 round). One copy line in the client-ng brand-assets pop-up | ng build ok | see git log |
| 2026-11-29 | T6.1 | done (tester PASS, reviewer APPROVE, 1 round). Client API + models, additions only | ng build ok | see git log |
| 2026-11-29 | T6.2 | done (tester PASS, reviewer APPROVE; round 2 by the lead's call: the mode isn't remembered, so Redesign stays the default; `?mode=new` deep link kept) | ng build ok | see git log |
| 2026-11-29 | T6.3 | done (tester PASS, reviewer APPROVE, 1 round). Wizard shell + steps 1–5, 8, 9; submit stays disabled until T6.5 | ng build ok | see git log |
| 2026-11-29 | T6.4 | done (tester PASS, reviewer APPROVE, 1 round). Logo/hero steps: Upload or "after I buy" (the default); removing an upload is the new T6.8 | ng build ok | see git log |
| 2026-11-29 | T6.5 | done (tester PASS, reviewer APPROVE, 1 round). Wizard submit wired; new-site wording on progress/project/history, redesign rendering unchanged; mirrors cleared on sign-out | ng build ok | see git log |
| 2026-11-29 | T6.8 | done (tester PASS, reviewer APPROVE, 1 round; resumed twice after a usage limit and a stall). `DELETE /drafts/{id}/selection/{role}` (also deletes the uploaded file) + the wizard can switch back to "after I buy". **Every task that doesn't need the trial or a user gate is now done** | 1285 passed / 1 env-failure; ng build ok | see git log |
| 2026-11-29 | T9.1a | done (tester PASS, reviewer APPROVE, 1 round). Rate-limit key and `submitted_ip` use `REDOWEBS_TRUSTED_PROXY_HOPS` (rightmost-N `X-Forwarded-For`); default unchanged. **User: set `REDOWEBS_TRUSTED_PROXY_HOPS=1` on Railway** | 1308 passed / 1 env-failure | see git log |
| 2026-11-29 | T2.1 | done (tester PASS, reviewer APPROVE, 1 round). `generate_images()` against the documented response; never fetches remote URLs; refused vs transport error | 1332 passed / 1 env-failure | see git log |
| 2026-11-29 | T2.3 | done (tester PASS, reviewer APPROVE, 1 round). Image brief from the blueprint, fixed prompt clauses in code, fail-closed QC, `user_safe_qc` | 1376 passed / 1 env-failure | see git log |
| 2026-11-29 | T2.4 | done (tester PASS, reviewer APPROVE; round 2 by the lead: logo QC sees the mark on white). `run_batch` with regenerate-once, safe re-encode, unique ids, local font resolver (`backend/assets/fonts/`) | 1413 passed / 1 env-failure | see git log |
| 2026-11-29 | T3.12 | done (tester FAIL → PASS, reviewer CHANGES → APPROVE, 2 rounds: section-only runs are free and keep the included run; usage kept on failure paths; GET shows stale runs as failed; flaky threaded tests fixed, 5× green) | 1450 passed / 1 env-failure | see git log |
| 2026-11-29 | T3.5 | done (tester PASS, reviewer CHANGES → APPROVE-equivalent fix, 2 rounds: `precheck_failed` logs only the failure kind, never user text). Thread log context kept; `moderation_checked` for the refusal rate; `image_gen.applied` per switch; LOGGING.md Phase 2 catalogue | 1467 passed / 1 env-failure | see git log |
| 2026-11-29 | T6.7 | done (tester PASS, reviewer APPROVE; round 2 by the lead: polling survives transient errors). Post-purchase Generate logo & hero panel; preview reloads with a fresh token after a switch | ng build ok | see git log |
| 2026-11-29 | T9.1 | done (tester PASS, reviewer APPROVE, 1 round). Phase 2 limits per user (`user_or_ip`, verified JWT, no DB lookup); old limits unchanged; client-ng 429 messages | 1487 passed / 1 env-failure; ng build ok | see git log |
