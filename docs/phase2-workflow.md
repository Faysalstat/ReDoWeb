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

Status values: `todo` · `in_progress` · `done` · `blocked (reason)` · `user_gate`.

---

## Task board

### M0 — Image-model trial
| ID | Task | Deps | Status | Notes |
|---|---|---|---|---|
| T0.1 | Trial script + briefs fixture | — | done | commit `33f866c9` |
| T0.2 | **USER GATE:** run the trial (`scripts/image_trial.py`), score `report.html`, send back the scores CSV + `results.csv` + `response_shapes.json` | T0.1 | user_gate | Small run first with `google/gemini-2.5-flash-image` |
| T0.3 | Record the chosen `image_model` + prompt tweaks in PRD Appendix E #1; freeze the prompt wording | T0.2 | todo | Blocks M2 |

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
| T2.1 | `openrouter_client.generate_images()`, written against the real `response_shapes.json` | T0.3 | todo | Mocked-HTTP tests for every shape M0 saw, plus refusal / no-image |
| T2.2 | `app/ai/image_postprocess.py`: background removal, trim/square, light/dark variants, coverage/bbox checks, ratio crop/fit, `render_logo_full`, favicons | — | done | Fixture-image tests (independent of M0, can run early) |
| T2.3 | `app/ai/image_agent.py`: style block, prompt builder with fixed clauses, QC prompt, `qc_candidate`, `passes()` | T0.3 | todo | Prompt-clause tests; `passes()` rejects text, watermark, low score and malformed QC |
| T2.4 | `image_agent.run_batch`: generate → postprocess → QC → regenerate failed slots once | T2.1–T2.3 | todo | Fake client + fake QC tests (fewer than n candidates, regenerate-once). From the T2.2 review: (a) add a local-font resolver for `render_logo_full`, e.g. bundle a few OFL Google font TTFs, or it always uses Pillow's plain default font; (b) the light logo variant is the original unless the mark is very light; (c) disk writes still go through `process_generated_image` (T2.5) |
| T2.5 | `brand_assets_service.process_generated_image()`, a new function; `process_image_bytes` untouched | — | done | Tests; `test_brand_assets.py` unchanged and green |

### M3 — Drafts + image batches API
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T3.1 | `services/image_credit_service.py`: free / daily cap / 2-credit decision, charge only on success, key `image_regen:{draft}:{role}:{n}` | T1.1, T1.2 | done | Unit tests from plan M3, including the two-concurrent-requests case. Pass `db=` to the T1.2 getters (each opens its own session otherwise) |
| T3.2 | `app/ai/image_moderation.py` + `prompts/moderation/blocklist.txt` | — | done | Blocklist + fail-open tests. Known v1 false positive: "<ambiguous word> Style …" names (e.g. "Target Style Fitness") are refused; tune after launch from the refusal logs |
| T3.3 | `schemas/draft.py`, `ai/brief_industries.py`, `routers/drafts.py` (create/resume, get, patch, industries, select/upload, serve image) | T1.1 | done | `test_drafts_router.py`: ownership, resume, merge, cross-draft rejection |
| T3.4 | `workers/tasks_images.generate_image_batch_task` + registration in `queue_worker.py`; batch request/poll routes | T2.4, T3.1–T3.3 | todo | Fake agent: success charges, refusal/empty doesn't; status transitions. From the T2.5 review: a `BrandAssetError` from `process_generated_image` counts as a failed candidate, never charged; section images go to `snapshot/image/`, never through `brand_assets_service.save()`. **From the T3.1 review (required):** (a) reject a new batch for the same draft+role while one is queued or running (409); (b) **honour the quote**: store `quoted_credits` and `batch_number` on `image_batches` (additive migration), and `settle_batch` never charges more than the quoted price shown to the user; (c) if `settle_batch` raises `InsufficientCreditsError`, mark the batch failed and uncharged with a clear message; (d) never delete charged `image_batches` rows, because `n` is derived from the count of succeeded batches |
| T3.5 | `image_gen.*` log events | T3.4 | todo | `test_logging`-style assertions on event names. Includes `image_gen.refused` (with the source: blocklist or llm), usage logged as `purpose="image_moderation"`, and enough fields to track the refusal rate for tuning the blocklist (from the T3.2 review) |
| T3.6 | **USER GATE:** request one logo batch through Swagger with `google/gemini-2.5-flash-image` and confirm candidates + charging | T3.5 | user_gate | Also request two batches at once for the same role, to check the real Postgres lock and the 409 (the T3.1 tests can't exercise locks in SQLite) |

### M4 — Brief → blueprint + pipeline + submit
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T4.0 | **Pin first (no behaviour change):** tests that freeze `site_generator.TECH_CONSTRAINTS`, the Call B content prompt, `render_design_md_compat` output for an existing fixture, the `/projects` + `/with-brand-assets` responses and enqueued payloads, and `latest_page_count` with a snapshot | — | done | Pins pass on the current code |
| T4.1 | `ai/brief_blueprint.py`: `STYLE_CARDS`, `build_scraped_document`, `build_metadata_stub` | T3.3 | done | Mapping tests (page URLs, nav, color fallback chain, category) |
| T4.2 | `blueprint_review`: the `source_kind` kwarg, the `CONTENT_SYSTEM_PROMPT_FROM_BRIEF` constant, the `enforce_faq_from_brief` guard | T4.0 | done | Default prompt unchanged (pin); fabricated FAQ dropped. Minor guard gaps left for T9 hardening: strip U+00AD and zero-width characters, map U+2212 in `_normalize_claim_text`, add "moneyback". T4.6 should cap the `brief_text` length |
| T4.3 | `site_generator`: `TECH_CONSTRAINTS_NEW_SITE` + the dark-logo branch | T4.0 | done | Redesign pin unchanged; `kind == "new"` selects the variant. Optional later wording tweak: the addendum could say "use the filename given in the page list", to avoid ambiguity on nested paths; the full-site batch map already resolves them. From the T4.1 review: the new-site constraints should tell the model the page URLs are internal placeholders and that it must never write `example.invalid` into canonical or og:url (the preview skips the SEO finalize pass) |
| T4.4 | `cost_estimation_service`: `extra_fixed_usd` | — | done | Default 0 keeps the old result |
| T4.5 | `tier_actions_service.latest_page_count`: blueprint fallback for `kind == "new"` only | T4.0, T1.1 | done | Pin + new-site test |
| T4.6 | `workers/tasks_brief.build_brief_blueprint_task` (section images best-effort, cost gate reused, same fan-out) + registration | T2.4, T4.1–T4.4 | todo | Section-image failure still reaches `blueprint_ready`; fan-out count. If `_apply_cost_gate` or shared code moves out of `tasks_blueprint`, the T4.0 `extract_blueprint_task` pins pin the full session call order: relax them only to the events redesign can see (pipeline kwargs, enqueue payloads, final status), consciously, never by blindly re-recording. From the T4.1 review: pass `domain=answers.domain` explicitly (the mapper ignores `answers.domain`), and add a test that a site without a domain gives `site_origin_from_url(stub["source_url"]) is None`. From the T4.4 review: pass `extra_fixed_usd = section_image_count × get_image_cost_estimate_usd(db=db)`, which is 0.0 when the count is 0. From the T4.5 review: (a) a guard test that every `latest_page_count(` call in `backend/app` passes `kind=`; (b) a test that a paid multi-page new site keeps `snapshot/` and `brand_assets/` in `plan_project_cleanup` until full-site succeeds. The metadata.json written here must contain `page_count` |
| T4.7 | `_create_project` refactor (same behaviour) + `POST /projects/new-site` + `credits_for_initial_generation` | T4.0, T4.6 | todo | T4.0 pins still pass; new-site validation tests; route-level tests that a null-URL project renders in the user list, status and admin detail (from the T1.3 review). `Project.source_url` for a new site is either `https://{domain}/` or NULL, never `example.invalid` (`tasks_seo` falls back to it) |
| T4.8 | **USER GATE:** create one 3-page new site end to end via the API, with `openai/gpt-4o-mini` set on the tier and as the vision model **for the test only**; then buy a tier and run Generate all pages | T4.7 | user_gate | — |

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
| T6.1 | API service + models (drafts, batches, `submitNewSite`, optional `kind`) | T3.4, T4.7 | todo | `ng build` passes |
| T6.2 | Home toggle (redesign branch markup moved unchanged) | T6.1 | todo | `ng build`; redesign form identical |
| T6.3 | Wizard shell + steps 1–5, 8, 9 (autosave + `localStorage` mirror) | T6.2 | todo | `ng build` |
| T6.4 | `image-candidate-picker` component (upload / generate, polling, price badge, refusal message) + steps 6–7 | T6.3 | todo | `ng build` |
| T6.5 | Submit + progress/history/project copy for `kind === 'new'` | T6.4 | todo | `ng build`; redesign rendering untouched |
| T6.6 | **USER GATE:** manual QA (phone width, keyboard, resume after closing the tab, insufficient balance, a full new site with gpt-4o-mini) | T6.5 | user_gate | — |

### M7 — Redesign pop-up AI
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T7.1 | Backend: optional `brand_draft_id` on `/with-brand-assets` | T4.7 | todo | Absent = T4.0 pin unchanged; another user's draft → 404; an upload overrides the AI pick |
| T7.2 | `brand-assets-dialog` uses the picker per slot | T6.4, T7.1 | todo | `ng build` |
| T7.3 | **USER GATE:** redesign with one AI logo + one uploaded hero (gpt-4o-mini) | T7.2 | user_gate | — |

### M8 — Admin
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T8.1 | Model config: `image_model`, `image_qc_model` | T1.2 | done | Admin permission test |
| T8.2 | Settings page: the numeric settings + people toggle | T1.2 | done | Admin permission test. Reject NaN/inf at the router (`_get_int` raises on NaN); warn in the UI when the regen or new-site credits are set to 0 |
| T8.3 | Projects list `kind` column/filter | T1.3 | done | Test |
| T8.4 | Project page: brief, image batches, section-image outcome, image cost line | T3.4, T4.6 | todo | Test + `ng build`. Note: `ProjectDraft.created_at` means "start of the current draft lifecycle" (it is reset on expiry), not the first creation time. For new sites, `projects.estimated_generation_cost_usd` includes the section-image estimate, and `total ≠ sum(per_tier)`. If the view shows per-tier numbers, show images as their own line |
| T8.5 | Users page: free/paid batch counts | T3.4 | todo | Test |

### M9 — Hardening & docs
| ID | Task | Deps | Status | Done when |
|---|---|---|---|---|
| T9.1 | Rate limits on image-batch + new-site routes | T3.4, T4.7 | todo | Tests. **Also check `get_remote_address` behind Railway's proxy** (from the T3.3 review): if it sees the proxy IP, every user shares one bucket on every limited route. This predates Phase 2; fix it with a trusted forwarded-for key function |
| T9.2 | `storage_cleanup_service.cleanup_expired_drafts` (new function, same daily hook) | T3.3 | done | Unit tests; `plan_project_cleanup` untouched |
| T9.3 | Docs: INSTALLATION (env vars), LOGGING (events), RAILWAY (`drafts/` on the volume), PROGRESS | all | todo | Small cleanups collected from reviews: `new_site_zip.render_checklist(None)` should say the checklist "could not be generated", not "nothing to replace"; make `site_generator._page_output_filenames` public to drop the lazy-import workaround; give `AdminVisionModelUpdateRequest` the same max_length 128 + strip as the image models (pre-existing: over 128 chars gives a 500); optionally log `admin.model_config.changed` on the model-config PUTs; the old `/cost-gate/threshold` and `/usd-per-credit` PUTs still give a 500 on NaN/Infinity (reuse `_phase2_update_body`'s parsing); show the server's 422 detail on the admin cost-gate page; a test that a failure partway through the phase2-settings write loop commits nothing; admin projects list search label → "Search by URL or site name" (client-ng `admin-projects-list.component.html`); a kind + status/tier combination test for the admin list; add `storage.draft_cleanup` and `storage.cleanup_pass_failed` to LOGGING.md; consider an index on `project_drafts.expires_at` if the table grows |
| T9.4 | **USER GATE:** sign off the placeholder exception → the lead adds the Phase 2 settled-decision bullet to CLAUDE.md with the date | T9.3 | user_gate | — |
| T9.5 | **USER GATE:** final regression: one real redesign compared against a pre-Phase-2 run; one new site; `frontend/` against the new backend | T9.4 | user_gate | — |

## Parallel-safe tasks while M0 waits

T2.2, T2.5, T3.2, T4.0 and T4.4 don't depend on the M0 trial, and neither does all of M1, so the loop can keep moving while the user runs the trial. The lead runs one task at a time, because the agents share one working tree.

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
