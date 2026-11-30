# Phase 2 — Implementation Plan

**Design a new website + AI image agent.** Requirements: [PRD-phase2.md](PRD-phase2.md). This doc covers *how*: milestones, schema, API, tasks, files and tests.

- Status: **in progress** (written 2026-11-26, **re-planned 2026-11-28 — see R2**). Update [PROGRESS.md](PROGRESS.md) as each milestone completes.
- Golden rule (PRD §10): every change is **additive or only applies when `kind == "new"`**. A milestone is not done until the existing test suite passes unchanged.
- Working preference: Claude writes the code and prepares test runs; **the user runs real generations and manual tests**. Claude's own debug generations use the cheap test model.

---

## 0. Build order at a glance

| # | Milestone | Depends on | Ships something usable? |
|---|---|---|---|
| M0 | Image-model trial (scripts only) | — | Decision: default `image_model` + prompt wording |
| M1 | Foundations: migration, `kind`, settings, API `source_url` display | — | No visible change (safety groundwork) |
| M2 | Image agent core (backend library, no routes) | M0, M1 | No |
| M3 | Drafts + candidate batches API (credits, moderation, polling) | M1, M2 | Backend usable via API |
| M4 | Brief → blueprint + `build_brief_blueprint` stage + `POST /projects/new-site` | M1, M2 | End-to-end new site via API |
| M5 | Placeholders, empty boxes, SEO/ZIP outputs | M4 | Launch-safe output |
| M6 | client-ng: toggle + wizard + candidate picker + progress/history copy | M3, M4 | **Feature live for users** |
| M7 | Redesign pop-up "Generate with AI" | M3, M6 (picker) | Image agent in both flows |
| M8 | Admin: settings, kind column, brief + candidates view, image costs | M1–M5 | Operable |
| M9 | Hardening: rate limits, draft cleanup, logs, docs, CLAUDE.md settled decision | all | Done |

M2 and M4's mapping code can be built in parallel once M1 lands. M8 can trail M6.

---

## R2 — Re-plan 2026-11-28: AI images after purchase

PRD [R2](PRD-phase2.md#r2--revision-2026-11-28-ai-images-after-purchase) moves the image agent from "before submission" to a **post-purchase action**. These parts stay as they are: M0, M1, M2, M5 and M8. M3, M4, M6 and M7 change as described here. Where the older text below conflicts with this section, this section wins.

### Build order (R2)
| # | Milestone | Depends on | Notes |
|---|---|---|---|
| M4 | New-site pipeline **without** images + `POST /projects/new-site` | M1 | Ready now: T4.9 → T4.6 → T4.7 → gate T4.8 |
| M3 | **Post-purchase image runs + switching** | M1, M2 (only the run task needs M2) | The swap service, schema and routes can be built before the trial; the run task waits for T0.3 → M2 |
| M6 | client-ng: toggle + wizard (upload or "after I buy") + post-purchase panel | M3, M4 | |
| M7 | Redesign pop-up: one copy line | — | Tiny |

### M3 (R2) — Post-purchase image runs + switching

**Schema (additive migration):**
- `image_batches` gains:
  - `tier` (String 32, nullable);
  - `run_number` (Integer, nullable);
  - `quoted_credits` (Integer, nullable).

  One **run** is a set of rows (logo, hero, + section for new sites) that share `project_id`, `tier` and `run_number`. `draft_id` stays nullable and is unused from now on.
- New table `brand_image_selections`, unique on (`project_id`, `tier`, `role`), with:
  - `project_id`, `tier`, `role` (`logo` | `hero`);
  - `batch_id` (nullable);
  - `candidate_id` (nullable; null means Original);
  - `original_ref` (the filename the pages used before the first switch);
  - `applied_at`, `updated_at`.

**Credits (`image_credit_service`, reworked):**
- Pure `decide_run_charge(succeeded_runs_for_tier, regen_price) -> (included, credits)`. Run 1 is included; later runs cost `image_regen_credits`.
- Key `image_regen:{project}:{tier}:{n}`.
- `settle_run` locks the project row, then the wallet row. It re-decides from committed rows, never charges more than `quoted_credits`, and charges nothing when 0 candidates passed.
- The daily free cap and per-draft free batches are removed. `free_batches_per_day` stays in settings, unused, and the admin UI hides it later.

**Swap (`services/brand_swap_service.py`, no AI):**
- Output dirs for a tier: `generated/{tier}/`, plus `full/` and `seo/` if they exist.
- **Finding what to replace.** Redesign pages reference the logo or hero by the filename `_copy_images` gave it (from `blueprint.meta.logo`, or the home hero's `background_image`). New sites use the `data-rdw="logo|hero|section-N"` anchors (T4.9).
- **First apply:**
  1. store `original_ref`;
  2. copy the candidate to `images/brand-{role}.{ext}`;
  3. rewrite every reference in `.html`/`.css` from `original_ref` to the stable name;
  4. for new sites, insert or replace the `<img>` inside the anchor (BeautifulSoup);
  5. update `width`/`height`.
- **Later applies** only overwrite the stable file. **Original** reverses the rewrite back to `original_ref`.
- **After every apply:** delete the tier's cached ZIP and bump a `?v=` token in the selection row, which the preview URL uses.
- **Safety:** every path is resolved and must stay inside `projects/{id}/`. Candidate ids are looked up from DB rows, never taken as paths. While a full-site or SEO job for the tier is running, the apply returns 409.
- **Re-apply hook:** `tasks_full_site` and `tasks_seo` call `brand_swap_service.reapply_if_selected(project, tier, out_dir)` at the end. With no selection row it returns at once, so the T4.0 pins and the redesign output are unchanged.

**Run task (`workers/tasks_images.run_brand_images_task`, needs M2):**
1. load the project, tier and blueprint;
2. moderation pre-check;
3. `image_agent.run_batch` for logo ×3 and hero ×3, plus section ×N for new sites;
4. write the files to `projects/{id}/brand_candidates/{tier}/{run}/` through `process_generated_image`;
5. `settle_run`;
6. for new sites, auto-apply the section images.

A `BrandAssetError` counts as a failed candidate. Usage is logged as `purpose="image_generation"`.

**Routes (`routers/brand_images.py`)** all require the owner, check `deleted_at`, and require the tier to be purchased:

| Method & path | Purpose |
|---|---|
| `POST /api/v1/projects/{id}/tiers/{tier}/brand-images` | Quote and start a run → `{run_number, quoted_credits}`. 402 when the balance is too low for a paid run; 409 while a run is active |
| `GET /api/v1/projects/{id}/tiers/{tier}/brand-images` | Runs, candidates (with QC result), current selection, `next_run_credits`, preview `v` token |
| `GET /api/v1/projects/{id}/tiers/{tier}/brand-images/{candidate_id}` | Serve a candidate (owner only, not under `/preview`) |
| `POST /api/v1/projects/{id}/tiers/{tier}/brand-images/select` `{role, candidate_id \| null}` | Apply a candidate, or Original |

`tier_actions[tier]` gains `brand_images_available` and `brand_images_status`. These are additive fields; the existing fields don't change.

### M4 changes (R2)
- `build_brief_blueprint_task`: **drop step 3** (section images). The cost gate passes `extra_fixed_usd=0`.
- **New task T4.9**, new-site generator only: a text wordmark when there's no logo file, a palette-gradient hero when there's no hero file, section image slots as styled blocks, and the `data-rdw` anchors. The redesign `TECH_CONSTRAINTS` pin stays unchanged.
- `POST /projects/new-site`: logo and hero are optional. The draft's uploads are copied to `brand_assets/`, and "after I buy" means no file.

### M6 changes (R2)
- Wizard steps 6–7: Upload, or "Create with AI after I buy". This needs no batch polling in the wizard.
- New **post-purchase panel** on the project page, per purchased tier:
  - a **Generate logo & hero** button, with an "Included" or "2 credits" badge;
  - a polled progress line;
  - Logo and Hero thumbnail rows (Original + candidates) where a click applies the image;
  - the preview iframe reloads with the new `v` token;
  - **Generate 3 more**;
  - the "may resemble existing designs" note.
- The old pre-submission candidate picker is not built.

### M7 changes (R2)
- The brand-assets pop-up gets one copy line (PRD FR-P2-53). No backend change, and `brand_draft_id` is not added.

---

## M0 — Image-model trial (before building the agent)

**Goal:** choose the default `image_model` and fix the prompt wording on evidence, not guesswork (PRD Appendix D).

- `backend/scripts/image_trial.py` (new, not imported by the app). It:
  - takes ~10 made-up business briefs across `business` / `service` / `portfolio` (a JSON fixture in `backend/scripts/fixtures/image_trial_briefs.json`);
  - takes 2–3 OpenRouter image model ids as arguments;
  - for each brief × model, generates 4 logos, 4 heroes and 2 section images with the draft prompts from M2;
  - writes them to `scratch/image_trial/{model}/{brief}/`, together with a `report.html` contact sheet and a CSV of latency + cost per call.
- First, check that OpenRouter's response shape for `modalities: ["image","text"]` (data URLs under `message.images[]`) matches what M2 expects. Record the real shape in the helper's docstring.
- **The user runs the trial and scores it.** The output is the chosen model id + any prompt tweaks, recorded in PRD Appendix E #1.

**Done when:** the default model id is chosen and the prompt templates in `image_agent.py` are final.

---

## M1 — Foundations (no visible change)

### Migration `<rev>_phase2_foundations` (down_revision `e7b1c4d9a2f6`)
Additive only:
- `projects.kind` `String(16)` NOT NULL, server default `'redesign'` (backfills every existing row).
- `projects.source_url`: drop NOT NULL.
- `projects.brand_draft_id` UUID NULL (audit: which draft supplied the images).
- New table `project_drafts`:
  - `id` UUID PK, `user_id` FK users NOT NULL, `kind` `String(24)` (`new` | `redesign_assets`)
  - `answers` JSONB NOT NULL default `{}`
  - `free_batches_used` int default 0, `paid_batches_used` int default 0
  - `selected_logo` Text NULL, `selected_hero` Text NULL (draft-relative paths)
  - `created_at`, `updated_at`, `expires_at` NOT NULL
  - `submitted_project_id` FK projects NULL
  - Partial unique index `(user_id, kind) WHERE submitted_project_id IS NULL`: one active draft per user per kind (PRD FR-P2-6).
- New table `image_batches`:
  - `id` UUID PK, `draft_id` FK NULL, `project_id` FK NULL
  - `role` (`logo` | `hero` | `section`), `status` (`queued` | `running` | `succeeded` | `failed` | `refused`)
  - `is_free` bool, `charged_credits` int default 0
  - `candidates` JSONB (list of `{id, path, qc: {...}, passed}`)
  - `error` Text NULL, `created_at`, `finished_at`

  This gives polling a row to read and gives the admin view its history.
- `SubmissionLog.url` **stays NOT NULL** (new sites log `new-site:<project_id>`).

### Models
- `app/models/project.py`: add `kind`, `brand_draft_id`; `source_url: Mapped[str | None]`.
- `app/models/project_draft.py`, `app/models/image_batch.py` (new); export them in `app/models/__init__.py`.

### Settings (reuse the existing override tables, no new settings table)
- **Model ids** go in `ai_model_settings` through `model_config_service`: add `get_image_model(db)` and `get_image_qc_model(db)` (the latter falls back to `get_vision_model`), with defaults in `config.py` (`image_model`, `image_qc_model=None`).
- **Numbers** go in `cost_settings` through `cost_settings_service`, with `config.py` defaults:
  - `image_regen_credits=2`, `image_free_batches_per_day=3`, `image_qc_min_score=3`
  - `section_image_count=3`, `new_site_generation_credits=1`, `draft_expiry_days=7`
  - `allow_people_in_images=0` (0/1)
  - `image_cost_estimate_usd=0.05` (per image, for the cost gate)

  A missing row means the `config.py` default; this is the established pattern.

### API `source_url` display (PRD §10 row 1)
- Add one helper, `project_display_source(project, site_name) -> str` in `app/services/project_display.py`: returns `project.source_url` if set, else `"<site name> (new site)"`, else `"New site"`.
- Use it everywhere a response schema has `source_url: str`:
  - `routers/projects.py` (list + status)
  - `routers/admin/projects.py`, `routers/admin/users.py`, `routers/admin/costs.py`
  - `admin_analytics_service` dataclasses (`:105`, `:178`, `:324-358`)
- Response schemas **keep `source_url: str`** and gain `kind: str = "redesign"`.
- `admin_analytics_service` search: `OR` match on the current blueprint's `site_name` as well as `source_url`.

### Tests (M1)
- `test_project_display.py`: redesign returns the URL unchanged; new returns the site name; a missing site name returns "New site".
- Existing suites pass unchanged (the whole of `backend/tests/`).

**Done when:** the migration runs up and down cleanly on a copy of the local DB, every endpoint still returns a non-null `source_url`, and the test suite passes.

---

## M2 — Image agent core (library, no routes)

New module `app/ai/image_agent.py`. Pure functions where possible so they can be unit-tested.

### Generation
- `openrouter_client.generate_images(prompt, model, n, *, size_hint, reference_image=None) -> list[bytes]`. It:
  - uses `chat_completion` with `modalities: ["image","text"]` and the existing `_post_with_retry` / `_post_with_hard_deadline`;
  - decodes `data:` URLs;
  - logs each call with `purpose="image_generation"` and the real cost from the response usage.
- Calls per candidate run concurrently (`ThreadPoolExecutor`, like `blueprint_review`). The cap is a module constant (4).

### Prompt building
- `build_style_block(style_card, colors, industry) -> str` (PRD §6.6).
- `build_prompt(role, brief, style_block, allow_people) -> str`. The fixed clauses are added in code:
  - every role: *original design, no existing brand marks, no text/letters, no watermarks, no real people's likeness*;
  - logo: *flat vector-style symbol, centered, solid pure-white background, no shadows/gradients/texture, 1–2 colors from {palette}*;
  - hero / section: *no text, signage or logos, empty space for headline (hero)*, plus objects/environments over faces unless `allow_people`.

### Post-processing (`app/ai/image_postprocess.py`, Pillow only)
- `remove_flat_background(img) -> RGBA`: near-white threshold + 1–2 px edge feather. `rembg` is **not** added unless the M0 trial shows the threshold fails. If it is needed, add it as an optional extra and document it in INSTALLATION.md.
- `trim_and_square(img, size=1024)`, `logo_variants(img, palette) -> (light, dark)` (dark = recoloured white), `transparency_coverage(img) -> float`, `mark_bbox_ok(img) -> bool` (not tiny, roughly centered).
- `crop_to_ratio(img, ratio)` and `fit_size(img, target, min_side)` (upscale once if slightly small; reject if below `min_side`).
- `render_logo_full(mark, site_name, font_name) -> PNG`: uses the font file already resolved by `font_library`; if it can't be resolved, falls back to a bundled font.
- `make_favicons(mark) -> {favicon.png 32/48, apple-touch-icon.png 180}`.

### Quality check
- `qc_candidate(image_path, role, brief_digest, model) -> QCResult`. Uses `vision_json_chat` (existing) and returns `{has_text, has_watermark, has_artifacts, matches_brief, background_is_plain, score_1_5}`. The merge is code-enforced: missing or invalid fields count as failures. For logos, `transparency_coverage` and `mark_bbox_ok` run in code after background removal.
- `passes(qc, role, min_score) -> bool`, a pure function.
- `run_batch(role, brief, settings, out_dir) -> BatchResult`:
  1. generate n;
  2. post-process;
  3. QC;
  4. regenerate **once** for the failed slots;
  5. return the passed candidates (may be fewer than n) plus usage.

### Safety re-encode
- `brand_assets_service.process_generated_image(data, role)`: role ∈ `logo`/`hero`/`section`, same Pillow re-encode and metadata stripping as uploads. It's a separate function, so **`process_image_bytes` and `ROLES` stay untouched**. Logos are saved as PNG (alpha kept); heroes and sections as WEBP q82.

### Tests (M2) — `tests/test_image_postprocess.py`, `tests/test_image_agent.py`
- Background removal on fixture PNGs (white background → transparent; coloured mark preserved); coverage and bbox checks.
- Ratio crop / fit / reject-too-small; light/dark variants; `render_logo_full` output size and mode; favicon sizes.
- `build_prompt` always contains the fixed safety clauses, and omits people unless allowed.
- `passes()`: `has_text: true` → fail; score 2 → fail; malformed QC JSON → fail.
- `run_batch` with a fake image client + fake QC: the regen-once behaviour, and returning fewer than n.
- `generate_images` with a mocked HTTP response in the real OpenRouter shape (from M0).

---

## M3 — Drafts + candidate batches API

> **R2:** the draft router is kept; the candidate-batch routes and the free/daily-cap credit rules below are superseded by **M3 (R2)** above.

### Router `app/routers/drafts.py` (new, all routes `get_current_user`, user-scoped)
| Method & path | Purpose |
|---|---|
| `POST /api/v1/drafts` `{kind}` | Create, or **resume** the user's active draft of that kind (unique index) |
| `GET /api/v1/drafts/{id}` | Answers, selected images, batches summary, free batches left today |
| `PATCH /api/v1/drafts/{id}` `{answers: partial}` | Save a wizard step (merge into `answers`), validate per-step schema |
| `POST /api/v1/drafts/{id}/image-batches` `{role: logo\|hero}` | Request a batch → `{batch_id, will_charge: 0\|2}`, enqueues `generate_image_batch` |
| `GET /api/v1/drafts/{id}/image-batches/{batch_id}` | Poll: status + passed candidates (URLs via a draft-scoped token route) |
| `POST /api/v1/drafts/{id}/select` `{role, candidate_id}` or multipart upload | Pick a candidate, or upload instead (upload goes through `process_image_bytes`) |
| `GET /api/v1/drafts/{id}/images/{candidate_id}` | Serve a candidate image (owner only; **not** under the public `/preview` mount) |

- Validation schemas live in `app/schemas/draft.py`. Step answers are a Pydantic model (`NewSiteAnswers`) with every field optional while drafting; a strict "complete" check runs at submit.
- Industry list + category map: `app/ai/brief_industries.py` (one source of truth, also served via `GET /api/v1/drafts/industries` so client-ng doesn't hardcode it).

### Queue task `app/workers/tasks_images.generate_image_batch_task`
- Registered in `queue_worker.py`. Image calls take ~10–60 s, too long for a request; the queue keeps polling consistent with the rest of the app.
- Flow:
  1. load the batch + draft;
  2. moderation pre-check;
  3. `image_agent.run_batch`;
  4. move files to `drafts/{draft_id}/candidates/`;
  5. **then** charge.
- Charging rule (`app/services/image_credit_service.py`, pure decisions + one spend call):
  - `decide_batch_charge(is_first_for_role_in_draft, free_used_today, daily_cap, regen_price) -> (is_free, credits)`.
  - Charge only if at least one candidate passed: `wallet_service.spend(user, credits, idempotency_key=f"image_regen:{draft_id}:{role}:{n}")`.
  - On `refused`, `failed`, or 0 passed: no charge, and the free counter is not incremented.
  - "Free batches used today" is counted from `image_batches` (`is_free` and `status = succeeded` in the last 24 h for the user), not from a separate counter.
  - Request-time fast-fail: the balance must be ≥1, plus ≥ price if the batch would be paid (same style as `_create_project`'s 402).
  - Race safety: `spend()`'s existing `FOR UPDATE` lock + the idempotency key; free-batch counting is re-checked inside the task under a row lock on the draft.

### Moderation — `app/ai/image_moderation.py`
- `blocklist_hit(text) -> str | None`: a small curated list of well-known brands + offensive terms, kept in `backend/prompts/moderation/blocklist.txt` (a subdirectory, so it's never picked as a design template).
- `llm_precheck(name, description, notes, model) -> {allowed, reason}`: one cheap `vision_json_chat` text-only call. If the call itself fails, the request is *allowed* (fail-open), but the blocklist still applies. This choice is documented.
- Refusal → batch `status="refused"` and a user message (PRD FR-P2-35).

### Logging
`image_gen.requested`, `image_gen.refused`, `image_gen.candidate_failed_qc`, `image_gen.succeeded`, `image_gen.failed`, `image_gen.charged`, each with `user_id`, `draft_id`, `role`, `model`, `cost_usd`. All via `extra={"event": ...}` (see [LOGGING.md](LOGGING.md)).

### Tests (M3)
- `test_image_credit_service.py`:
  - first batch free;
  - daily cap reached → paid;
  - refused/0-passed → no charge and the counter is unchanged;
  - idempotency key format;
  - two concurrent requests don't both get the free batch.
- `test_drafts_router.py`: resume returns the same draft; another user gets 404; PATCH merges; select-candidate rejects an id from another draft; serving an image needs the owner.
- `test_image_moderation.py`: blocklist hits; LLM-precheck fail-open.

---

## M4 — Brief → blueprint + pipeline stage + submit route

### Mapping — `app/ai/brief_blueprint.py` (deterministic, no AI)
- `build_scraped_document(answers, *, logo_path, hero_path, section_images, domain) -> BlueprintDocument`, implementing PRD FR-P2-11:
  - synthetic `page_url` = `https://{domain or "example.invalid"}/{slug}`, home = `/`;
  - navigation in page order;
  - colors: user colors → `extract_colors_from_image(logo)` → the style card palette (`STYLE_CARDS` dict in the same module: palette, default font pair, tone string);
  - `meta.site_category` from `brief_industries`.
- `build_metadata_stub(project, answers, section_assets) -> dict`: `{project_id, kind: "new", source_url, page_count, pages: [], assets: [...]}`.

### Call B "from brief" variant — `app/ai/blueprint_review.py`
- Add `CONTENT_SYSTEM_PROMPT_FROM_BRIEF` as a new constant. **The existing prompt constant is not edited.**
- `review_blueprint(..., source_kind="redesign")` is a new keyword argument with a default, so every existing caller is unchanged. `"new"` selects the variant.
- **FAQ guard** in code: `_merge_content_review` stays the same. A new post-merge filter `enforce_faq_from_brief(faq, brief_text)` runs only for `source_kind == "new"` and drops any FAQ answer containing a number, price, time, guarantee or claim term not found in the brief text. It reuses the verbatim/claim-check style of the existing anti-fabrication checks.

### Stage — `app/workers/tasks_brief.build_brief_blueprint_task`

> **R2:** step 3 (section images) is dropped; see **M4 changes (R2)**.
Registered in `queue_worker.py`. Steps (each updates `JobProgress`-style status for the progress page):
1. status `extracting_blueprint`;
2. write `brand_assets/` from the draft's selected images;
3. **section images**: `image_agent.run_batch(role="section", n=section_image_count)`, best-effort, wrapped in its own `try/except`. On failure, log `brief.section_images_skipped` and continue. Images go to `snapshot/image/` and their asset entries to `metadata.assets` (`asset_type: "image"`). Usage is logged as `purpose="image_generation"` against the project;
4. write `metadata.json`, then `blueprint/scraped.json`;
5. `review_blueprint(page_indices=[0], include_meta=True, source_kind="new")`, then `blueprint.json` + `design.md` via `render_design_md_compat`;
6. create the `Blueprint` row via `blueprint_service.build_blueprint_row`;
7. status `blueprint_ready`;
8. run `_apply_cost_gate`, reused from `tasks_blueprint` (move it to a shared module or import it; no behaviour change), then enqueue `generate_tier` per enabled tier. **Same fan-out code path as `extract_blueprint_task`.**

Failure policy is the same as other stages: a broad `except` marks the project `failed`, except for section images, which never fail it.

### Cost gate
- `cost_estimation_service.estimate_generation_cost(...)` gains an optional `extra_fixed_usd=0.0`. The brief stage passes `section_image_count × image_cost_estimate_usd`. Calibration already filters on `purpose == "generation"` (`cost_estimation_service.py:85`), so image usage can't skew it, and that needs no code change.

### Generator variant — `app/ai/site_generator.py`
- Add a `TECH_CONSTRAINTS_NEW_SITE` constant. It is chosen when `metadata.get("kind") == "new"`, and the redesign constant is untouched.
- The new-site variant also says: *the logo image is a symbol; render the business name next to it as HTML text in the heading font; use `brand-logo-dark.png` on dark headers*.
- `_brand_images_block` gains a branch for the dark-logo file when it exists. For redesign projects no such file exists, so output is unchanged.

### Page count — `app/services/tier_actions_service.latest_page_count`
- Today, with no snapshot, it returns 1. The new fallback: if the project's `kind == "new"`, return `len(current_blueprint.pages)` from `scraped.json` (all ticked pages). Redesign behaviour is unchanged. `storage_cleanup_service` reads page count through the same function, so cleanup automatically keeps `snapshot/` (section images) while a paid multi-page full site is still pending.

### Submit route — `app/routers/projects.py`
- Refactor `_create_project` into `_check_can_submit(db, user, credits_needed)` (disk + wallet fast-fail) + `_insert_project(...)` + `_enqueue_first_stage(...)`. **`POST /projects` and `/with-brand-assets` call them in the same order with the same arguments.** Pin this with a regression test before refactoring.
- `POST /api/v1/projects/new-site` `{draft_id, tos_accepted}`:
  1. load the draft (owner, not submitted, not expired);
  2. run the strict `NewSiteAnswers` completeness check, plus a logo and hero selected (or uploaded);
  3. `_check_can_submit(credits=new_site_generation_credits)`;
  4. insert `Project(kind="new", source_url=domain_or_None, status="pending", brand_draft_id=draft.id)` and `SubmissionLog(url=f"new-site:{project.id}")`;
  5. enqueue `build_brief_blueprint`;
  6. mark the draft submitted;
  7. delete the leftover candidates after commit.
- **Initial spend for new sites**: `generate_tier_task` spends `GENERATION_SPEND_CREDITS` with key `generation_spend:{project_id}`. Add `credits_for_initial_generation(project, db)`, which returns the `new_site_generation_credits` setting for `kind == "new"` and the existing constant otherwise. It's called at that one spend site; key unchanged.

### Tests (M4)
- `test_brief_blueprint.py`:
  - fixed answers → expected document (page URLs, nav, sections, colors fallback chain, category);
  - the metadata stub shape;
  - every field the generator/SEO readers `.get()` is present.
- `test_blueprint_review.py` (extend): the default `source_kind` gives the exact old prompt (string equality); the FAQ guard drops a fabricated "Free delivery within 2 hours" and keeps brief-backed answers.
- `test_tasks_brief.py`: section-image failure → project still reaches `blueprint_ready` and enqueues tiers; fan-out count equals enabled tiers.
- `test_tier_actions_service` / `test_downloads.py` (extend): with a snapshot the count is unchanged; a new project with no snapshot returns the blueprint page count.
- `test_projects_router.py` (new):
  - **regression:** `/projects` and `/with-brand-assets` responses + enqueued payload identical before/after the refactor;
  - `/new-site` rejects an incomplete draft, another user's draft, and an already-submitted draft.
- `test_site_generator.py` (extend): the redesign `TECH_CONSTRAINTS` string is unchanged; `kind == "new"` selects the variant.

**Done when:** a new site can be created end to end through the API (the user runs it with the cheap test model), produces previews for every enabled tier, and "Generate all pages" works for a 3-page brief.

---

## M5 — Placeholders, empty boxes, SEO / ZIP outputs

- **Schema** (`app/ai/blueprint_schema.py`): add `placeholder: bool = False` on contact fields (as a sibling, e.g. `ContactBlock.placeholder_fields: list[str] = []`) and on testimonial, pricing and team items. Defaults keep every existing file valid (`test_blueprint_schema.py` loads old fixtures).
- **Mapping** (`brief_blueprint.py`):
  - contact "later" or blank → the obvious fake values (PRD FR-P2-15), with field names added to `placeholder_fields`;
  - ticked Testimonials/Pricing/Team pages → one `placeholder: true` item each, with **empty** quote/name/price strings plus a `label` "Add your first testimonial here". No invented content.
- **Rendering**: `blueprint_legacy_compat.render_design_md_compat` emits placeholder items as `### Testimonials (empty — show an "add your own" box)` style lines, **only when** any placeholder exists, so redesign `design.md` output is byte-identical (covered by the existing `test_blueprint_legacy_compat.py`). The new-site `TECH_CONSTRAINTS` tells the generator how to style them: a dashed card + a muted "sample" label.
- **SEO**:
  - `seo_postprocess.blueprint_facts` skips `placeholder_fields` and `placeholder: true` items;
  - `finalize_seo`'s existing JSON-LD stripping then removes any placeholder phone/email that slipped in;
  - the SEO agent prompt gets one added sentence, only when placeholders exist.
- **ZIP** (`app/services/download_service.py`), for `kind == "new"` only:
  - add `REPLACE-BEFORE-LAUNCH.md` (generated from the blueprint: page → section → placeholder);
  - add `brand/logo-full.png`, `brand/logo-light.png`, `brand/logo-dark.png`, `favicon.png`, `apple-touch-icon.png`;
  - `SEO-NEXT-STEPS.md` links the checklist.
- **Tests:**
  - placeholder contact never appears in JSON-LD after `finalize_seo` (fake site fixture);
  - empty boxes contain no names, quotes or prices;
  - checklist lists every placeholder;
  - redesign ZIP file list unchanged (`test_download_service.py`).

---

## M6 — client-ng: toggle, wizard, picker, copy

> **R2:** the candidate picker moves to the post-purchase panel; see **M6 changes (R2)** above.

All in `client-ng/src/app/`. **Nothing in `frontend/` or `frontend-playful/`.**

- **API layer** (`core/redowebs-api.service.ts`, `.models.ts`):
  - `createOrResumeDraft`, `getDraft`, `saveDraftStep`, `requestImageBatch`, `getImageBatch`, `selectCandidate`, `uploadDraftImage`, `getIndustries`, `submitNewSite`;
  - add `kind?: 'redesign' | 'new'` to `ProjectStatusResponse` / `ProjectListItem` (optional, so old responses still type-check).
- **Toggle** (`pages/home/home.page.html`): a segmented control (pill-group pattern from `project.page.html:469-479`). "Redesign" is the default; its markup and logic move unchanged into the redesign branch.
- **Wizard** (`pages/home/new-site/`):
  - `new-site-wizard.component.ts`: step state, progress bar, Back/Next, autosave on Next (`saveDraftStep`) + `localStorage` mirror (try/catch);
  - one component per step: `basics`, `services`, `pages`, `style`, `contact`, `logo`, `hero`, `domain`, `review`;
  - style cards are static data (`style-cards.ts`, same keys as backend `STYLE_CARDS`).
- **Candidate picker** (`shared/components/image-candidate-picker.component.ts`, reused in M7):
  - Upload | Generate with AI tabs;
  - "Generate" shows the price badge ("Free" / "2 credits");
  - polls the batch every 2.5 s with RxJS `timer`/`switchMap`/`takeWhile`, the same pattern as the project page;
  - a 2×2 grid of passed candidates, select, and "Regenerate (2 credits)";
  - shows the refusal message and the "may resemble existing designs" note;
  - calls `wallet.refresh()` after a paid batch.
- **Submit**: `submitNewSite` → `wallet.refresh()` → navigate to `/projects/:id`.
- **Progress / history / project page** (`core/project-status.ts`, `pages/project/`, `pages/history/`):
  - when `kind === 'new'`: step labels "Understanding your brief → Creating images → Generating";
  - new-site substeps (no "Fetching your homepage…");
  - heading "Designing your site";
  - hide "View original" and the Globe/source link; site name instead of URL;
  - the retry copy has no "re-crawl" wording.
  - Redesign rendering is unchanged.
- Manual QA (user): phone width, keyboard navigation, resume after closing the tab, insufficient balance for a paid batch.

---

## M7 — Redesign pop-up "Generate with AI"

> **R2:** superseded; only a copy line remains (see **M7 changes (R2)** above).

- `shared/components/brand-assets-dialog.component.ts`: each slot uses the picker from M6 with three choices (Upload / Generate with AI / leave empty when "later" is ticked).
  - Generating creates or resumes a `redesign_assets` draft (`answers`: the URL + optional business name/notes the dialog asks for when AI is chosen; the brief is otherwise thin, so the dialog asks for 1 line about the business).
  - `BrandAssetsChoice` gains `draftId?: string`.
- Backend, `POST /projects/with-brand-assets`:
  - new **optional** form field `brand_draft_id`;
  - when present and owned, the selected candidates fill any role not uploaded directly;
  - when absent, the code path is identical to today (pinned by the M4 regression test);
  - the draft is marked submitted.
- Tests: with and without `brand_draft_id`; another user's draft id → 404; an upload in the same role overrides the AI pick.

---

## M8 — Admin

Backend (`routers/admin/`) and client-ng `admin/` only:
- **Model config page**: `image_model`, `image_qc_model` (extends `routers/admin/model_config.py`).
- **Cost gate / settings page**: the numeric settings from M1 (extends `routers/admin/cost_gate_config.py`; `allow_people_in_images` shown as a toggle).
- **Projects list**: `kind` column + filter; search by site name (from M1).
- **Project page** for `kind == "new"`:
  - the brief (draft `answers`);
  - every `image_batches` row with candidates, QC results, which one was picked, free/paid, cost;
  - the section-image outcome.
- **Per-job cost breakdown** (`admin_analytics_service.get_token_usage_by_job`): `image_generation` usage as its own line. It's already keyed by `purpose`; check it renders.
- **Users page**: free batches used today / paid batches (read from `image_batches`).
- Tests: `test_admin_router_permissions.py` covers the new admin routes (non-admin → 403).
- *As built (T8.4, T8.5, T3.14):* the brief and image runs come from `GET /api/v1/admin/projects/{id}/brand-images` (candidate images via `.../tiers/{tier}/brand-images/{candidate_id}`) and `GET /api/v1/admin/users/{id}/image-runs`. Image usage rows have `job_id` null, so image cost is **separate from generation cost**: it shows per run and as a project total on the images panel (OpenRouter's reported cost), never in a job's breakdown. On a purchased redesign tier the image panel's **Original** is the crawled logo/hero (FR-P2-49); that is expected.

---

## M9 — Hardening & docs

- **Rate limits** (slowapi, existing): `POST /drafts/{id}/image-batches` limited per user (e.g. 10/hour); `POST /projects/new-site` uses the same limit as `/projects`.
- **Draft cleanup**: `storage_cleanup_service.cleanup_expired_drafts(db, now)` is a **new** function called from the same daily worker hook. It deletes `drafts/{id}/` for expired, unsubmitted drafts and keeps the rows. `plan_project_cleanup` is not modified. Unit-tested like the existing cleanup functions.
- **Project deletion**: `project_deletion_service` already removes the whole project folder, which covers section images and brand assets. Drafts aren't project data, so nothing changes. Confirm new owner-facing routes check `deleted_at`.
- **Docs**:
  - `PROGRESS.md` per milestone;
  - `CLAUDE.md`: a settled-decision bullet for Phase 2 (kind, drafts, image agent, credit rules, the placeholder exception to no-fabrication **with the user's sign-off date**);
  - `INSTALLATION.md`: any new env vars (`REDOWEBS_IMAGE_MODEL`, …);
  - `LOGGING.md`: `image_gen.*` / `brief.*` events;
  - `RAILWAY.md`: the `drafts/` folder lives on the same volume.
- **Final regression pass** (user-run):
  1. one real redesign end to end (submit → previews → buy → full site → SEO → ZIP), compared against a pre-Phase-2 run of the same site;
  2. one new site end to end;
  3. `frontend/` started against the new backend: history/admin/project pages render a new-site project without errors.

---

## Cross-cutting checklists

**Every new owner-facing route:** ownership check, `deleted_at` check (projects), user-scoped (drafts), rate limited when it costs money.

**Every new file write:** server-built filename, path resolved and checked to stay inside `drafts/{id}/` or `projects/{id}/`. The repo has a history of path-traversal bugs, so never build a path from client input.

**Every AI call:** goes through `openrouter_client` (retries/deadlines/logging), logs usage with the right `purpose` (`image_generation`, `image_qc`, `image_moderation`, `blueprint_extraction`), and has a code-enforced merge or validation that a fake/adversarial response is tested against.

**Redesign must stay byte-identical** for:
- `TECH_CONSTRAINTS`
- the Call B prompt
- `design.md` rendering
- the ZIP file list
- the `/projects` and `/with-brand-assets` behaviour

Each has a pinning test added *before* the code near it is touched.

## File map (summary)

| New | Changed (additive) |
|---|---|
| `models/project_draft.py`, `models/image_batch.py` | `models/project.py` (`kind`, `brand_draft_id`, nullable `source_url`) |
| `routers/drafts.py`, `schemas/draft.py` | `routers/projects.py` (refactor + `/new-site` + `brand_draft_id`) |
| `ai/image_agent.py`, `ai/image_postprocess.py`, `ai/image_moderation.py` | `ai/openrouter_client.py` (`generate_images`) |
| `ai/brief_blueprint.py`, `ai/brief_industries.py` | `ai/blueprint_review.py` (`source_kind`, new prompt constant, FAQ guard) |
| `workers/tasks_brief.py`, `workers/tasks_images.py` | `workers/queue_worker.py` (register 2 tasks) |
| `services/image_credit_service.py`, `services/project_display.py` | `ai/site_generator.py` (new-site constraints, dark logo) |
| `prompts/moderation/blocklist.txt` | `ai/blueprint_schema.py`, `ai/blueprint_legacy_compat.py` (placeholders) |
| `scripts/image_trial.py` + fixture | `ai/seo_postprocess.py`, `services/download_service.py` |
| Alembic `phase2_foundations` | `services/tier_actions_service.py`, `services/cost_estimation_service.py`, `services/model_config_service.py`, `services/cost_settings_service.py`, `services/brand_assets_service.py` (+ `process_generated_image`), `services/admin_analytics_service.py`, `services/storage_cleanup_service.py` (+ new function), `config.py` |
| client-ng `pages/home/new-site/*`, `shared/components/image-candidate-picker.component.ts` | client-ng `home.page.*`, `brand-assets-dialog.component.ts`, `core/*`, `pages/project/*`, `pages/history/*`, `admin/*` |

## Risks to watch during the build

- **The OpenRouter image response shape** may differ by model. M0 settles it before M2 depends on it.
- **Image calls are slow.** Keep the queue worker count in mind: a batch occupies a worker for up to ~60 s. If the worker count is 2, a burst of batches delays pipeline jobs, so consider a priority (pipeline stages before image batches) in `claim_next_job` if that shows up in testing.
- **Refactoring `_create_project`**: pin it with the regression test first; it's the most-used route.
- **Settings sprawl in `cost_settings`**: acceptable for now (a float key/value table). If non-cost settings keep growing, a later `app_settings` table is a separate decision.
