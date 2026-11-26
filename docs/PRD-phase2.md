# ReDoWebs — Product Requirements Document (Phase 2)

**Design a new website + AI logo/hero image agent**

- Status: **planned, not started**
- Written: 2026-11-26, from a requirements interview (2026-11-22) and a code-compatibility review (2026-11-24)
- Relationship to v1: this PRD *adds to* [PRD.md](PRD.md). Everything in PRD.md and in CLAUDE.md's "Settled decisions" still applies unless a section below names a change explicitly. Section 10 lists what must not break.

---

## 1. Problem & Goals

ReDoWebs today only **redesigns** an existing site: a user submits a URL, we crawl it, extract a structured blueprint (`scraped.json` → `blueprint.json` → `design.md`), and generate tiered previews. A business owner with **no website yet** has nothing to submit and can't use the product at all. Most of these owners also have no logo and no usable hero photo.

**Phase 2 goals**

1. Give owners without a website a path to the same output: tiered previews, purchase, "Generate all pages", SEO agent and ZIP download. Same quality and same price as a redesign.
2. Replace the crawl with a **guided wizard** that collects exactly the data the existing blueprint schema needs, so the rest of the pipeline is reused, not rebuilt.
3. Add an **AI image agent** that creates logo, hero and a few section images. It's available in the new flow **and** in the existing redesign flow's brand-assets pop-up.
4. Change nothing for existing redesign projects, existing data, or the `frontend/` and `frontend-playful/` apps.

## 2. Target Users

- **New businesses, small businesses and freelancers with no website**: they know what they do and who they serve, but have no site, often no logo, and no professional photos. Non-technical.
- **Existing redesign users** who want a fresh logo or hero image instead of the one on their current site.

## 3. Scope

### In scope (Phase 2)

- A **"Design a new" / "Redesign my website"** toggle on the client-ng home page.
- A **guided multi-step wizard** for "Design a new" (§4), with drafts saved on the server.
- A deterministic **brief → blueprint** mapping into the existing `BlueprintDocument` schema.
- An **AI image agent**:
  - logo: 3–4 candidates, user picks one;
  - hero: 3–4 candidates, user picks one;
  - 2–3 section images generated during the pipeline.
- **"Generate with AI"** for logo and hero in the existing redesign brand-assets pop-up.
- **Paid regenerations**: the first batch is free, then 2 credits per batch, with an abuse cap.
- **Placeholder handling**:
  - obvious placeholder contact details when the user picks "I'll change later";
  - empty "add your own" boxes for testimonials, pricing and team;
  - placeholders never reach structured data;
  - a "Replace before launch" checklist in the ZIP.
- The **image quality pipeline** (§6).
- **Moderation** of image prompts (§5.7).
- **Admin settings and views** for all of the above (§5.10).

### Out of scope (Phase 2)

- `frontend/` and `frontend-playful/`. They stay redesign-only and must keep working (§10).
- New design-template categories. Industries map onto the existing `business` / `service` / `portfolio` templates.
- An AI chat interview for intake. The wizard is a fixed form.
- Prompt-based image editing ("make it blue"). Only regenerate-a-batch.
- "Sites I like" inspiration from reference URLs.
- Multiple languages (English only, as in v1).
- SVG uploads (still rejected, same as today).
- AI-invented testimonials, prices, team members, stats or credentials, in either flow.
- People or faces in generated images by default (admin can enable).

## 4. Core User Journey

### 4.1 Design a new website

1. The user signs in. The wizard requires login and a balance of at least 1 credit, the same as submitting today.
2. On the home page the user picks **"Design a new"** in the toggle. "Redesign my website" stays the default and shows today's URL form unchanged.
3. The wizard (one step per screen, progress bar, Back/Next, autosaved):

   | # | Step | Fields | Required? |
   |---|---|---|---|
   | 1 | Business basics | Business name, industry (friendly list), one-line description, who it serves, main goal (book / call / buy / visit / contact) + CTA text | Name, industry, description required |
   | 2 | Services / offerings | List of *title + short description*, 1–8 items | At least 1 |
   | 3 | Pages | Tick from Home (always on), About, Services, Contact, FAQ, Gallery, Pricing, Team, Testimonials, plus one custom page name | Home only |
   | 4 | Style | One style card (Modern / Minimal / Bold / Elegant / Playful), optional brand colors (up to 3), optional notes | Style card required |
   | 5 | Contact | Phone, email, address, hours, social links — or tick **"I'll change them later"** | Optional |
   | 6 | Logo | **Upload** (PNG/JPG/WEBP, ≤5 MB) or **Generate with AI** → pick 1 of 3–4 | One of the two |
   | 7 | Hero image | **Upload** or **Generate with AI** → pick 1 of 3–4 | One of the two |
   | 8 | Domain | "Do you already own a domain?", optional | Optional |
   | 9 | Review & consent | Summary of answers + consent checkbox (§5.11) | Consent required |

4. **Submit** spends 1 credit, the same initial-generation charge as redesign, and opens the progress page.
5. The progress page shows **Understanding your brief → Creating images → Generating [tiers] → Done**, polled every 3 s like today.
6. From here everything is the same as redesign: tiered home-page previews, Buy, Download ZIP, **Generate all pages** (when more than one page was ticked) and **Run SEO agent** (Premium/Pro).

### 4.2 Redesign (change only to the brand-assets pop-up)

The URL form, ToS checkbox, and "I'll change them later" behave exactly as today. Each slot (logo, hero) gains a third option next to *Upload*: **Generate with AI**. It uses the same candidate picker, quality checks, free-batch rules and prices as the wizard. A slot left empty with "later" ticked still falls back to the crawled site's image.

## 5. Functional Requirements

### 5.1 Toggle and wizard (client-ng)

- **FR-P2-1** — A segmented toggle *Design a new | Redesign my website* above the home-page form. "Redesign" is the default, and its UI, copy and behaviour are unchanged. Reuse the pill-toggle pattern already in `pages/project/project.page.html` (device switch).
- **FR-P2-2** — The wizard validates each step before Next, works at phone width, and keeps answers when the user goes Back.
- **FR-P2-3** — Answers autosave to the server draft after each step (§5.2). Text fields are also mirrored to `localStorage` for instant restore. Reopening the wizard resumes the user's existing draft.
- **FR-P2-4** — Industry options are friendly labels mapped in one place to a template category (`business` / `service` / `portfolio`). Examples: Restaurant / café → business, Clinic / salon / trades → service, Photographer / designer / freelancer → portfolio. That category is written to the blueprint's `meta.site_category`, so template selection (`prompt_template_service.get_active_template_filenames`) works unchanged.

### 5.2 Drafts

- **FR-P2-5** — New `project_drafts` table:
  - `id`, `user_id`, `kind` (`new` | `redesign_assets`), `answers` (JSON);
  - `free_batches_used`, `paid_batches_used`, `selected_logo`, `selected_hero`;
  - `created_at`, `updated_at`, `expires_at`, `submitted_project_id`.
- **FR-P2-6** — **One active draft per user per kind.** Starting the wizard again resumes it rather than creating another. This also closes the "many drafts → many free batches" loophole.
- **FR-P2-7** — Candidates are stored on disk at `drafts/{draft_id}/candidates/{logo|hero}-{batch}-{n}.png`, outside `projects/`.
- **FR-P2-8** — On submit, the chosen logo and hero are copied to the new project's `brand_assets/brand-logo.*` / `brand-hero.*`. Leftover candidates are deleted and `submitted_project_id` is set. From then on the pipeline can't tell an AI image from an upload.
- **FR-P2-9** — Unsubmitted drafts expire after 7 days (admin setting). A daily cleanup pass (same worker as `storage_cleanup_service`, separate function) deletes expired draft rows' folders. Draft rows are kept for audit.
- **FR-P2-10** — Every draft route is user-scoped: a user can only read, write or generate for their own draft.

### 5.3 Brief → blueprint

- **FR-P2-11** — Wizard answers map **deterministically** (no AI) into `BlueprintDocument` (`backend/app/ai/blueprint_schema.py`):
  - **meta:** `site_name` from business name. `tagline` from the one-line description, which Call A may polish. `colors` from the user's colors, else `extract_colors_from_image(logo)`, else the style card's palette. `fonts` from the style card's default pair, which Call A may refine. `tone` from the style card. `logo` = `brand_assets/brand-logo.*`. `site_category` from the industry mapping.
  - **navigation:** one link per ticked page.
  - **pages:** one per ticked page, each with a synthetic `page_url` (`https://<domain-or-placeholder>/<slug>`) so full-site file naming (`_page_output_filename`) works unchanged.
  - **home page:** `hero` (headline/subheadline seeds from name and description, CTA from the main goal, `background_image` = `brand_assets/brand-hero.*`), `services_features` from step 2, `about` and `cta_section` seeded from the description, audience and goal.
  - **Other pages:** seeded with the sections that page is about (e.g. About → `about`, Services → `services_features`, Contact → `contact`).
- **FR-P2-12** — `scraped.json` is written with **all** ticked pages. The preview review runs on **page 0 only** (`page_indices=[0]`), exactly as redesign does. "Generate all pages" later reviews the remaining pages through the existing full-site path (`tasks_full_site.py`), so a new site costs the same as a redesign.
- **FR-P2-13** — **Call A (meta)** is reused as-is. **Call B (content)** gets a *from-brief* prompt variant, selected by `metadata.json` `kind == "new"`. It may draft Mandatory sections (hero, about, services_features, faq, cta_section) **only from facts in the brief**. **FAQ entries may only restate facts the user gave**; if the brief has none, FAQ stays empty. The existing code-enforced merge (`_merge_content_review`) is unchanged. **Call C (gap-check)** needs no change: it already returns nothing when there's no crawled HTML.
- **FR-P2-14** — Colors are never chosen by AI (same as today).

### 5.4 Placeholders and empty boxes

- **FR-P2-15** — **Contact:** if the user ticks "I'll change them later" or leaves fields blank, the blueprint gets **obviously fake** values: `+1 (555) 000-0000`, `hello@yourbusiness.com`, `123 Your Street, Your City`, `Mon–Fri 9:00–17:00`. Each is flagged `placeholder: true`. Values that look real are never generated.
- **FR-P2-16** — **Testimonials, pricing, team:** if the user ticked those pages, or the template wants those sections, they render as **empty "add your own" boxes**. For example: a dashed card reading "Add your first testimonial here", "Add your plans and prices here", "Add a team member here". **No invented quotes, names, roles, prices or plan names, ever.** Stats, credentials and blog sections stay empty or are left out, as in v1.
- **FR-P2-17** — Placeholder and empty-box items carry `placeholder: true` in the blueprint (a new optional schema field, default `false`).
- **FR-P2-18** — `seo_postprocess.blueprint_facts` excludes every `placeholder: true` item, so placeholders **never** appear in JSON-LD or other structured data. The SEO agent prompt is told the same.
- **FR-P2-19** — Every ZIP of a new-site project includes `REPLACE-BEFORE-LAUNCH.md`, listing every placeholder and empty box by page and section. `SEO-NEXT-STEPS.md` points to it.

### 5.5 Pipeline

- **FR-P2-20** — New route `POST /api/v1/projects/new-site` (body: `draft_id`, `tos_accepted`). It reuses `_create_project`'s disk check, wallet fast-fail and enqueue logic through a small refactor that leaves `POST /projects` and `POST /projects/with-brand-assets` behaving exactly as today.
- **FR-P2-21** — New project column `kind` (`redesign` | `new`, default `redesign`). `source_url` becomes nullable in the database, and is set to the user's domain if they gave one.
- **FR-P2-22** — New first queue stage **`build_brief_blueprint`**, registered in `queue_worker.py`. In order, it:
  1. writes a stub `metadata.json`: `{project_id, kind: "new", source_url: <domain or null>, page_count, pages: [], assets: [...]}`;
  2. builds `scraped.json` (FR-P2-11);
  3. generates section images, best-effort (§5.6);
  4. runs `review_blueprint(page_indices=[0], include_meta=True)`;
  5. writes `blueprint.json` / `design.md` and a `Blueprint` DB row;
  6. runs the existing cost gate;
  7. fans out one `generate_tier` job per enabled tier, exactly like `extract_blueprint_task`.

  `run_crawl` and `extract_blueprint` are not used and not modified.
- **FR-P2-23** — `tier_actions_service.latest_page_count` falls back to the current blueprint's page count **only when no `CrawlSnapshot` exists**, so "Generate all pages" works for new sites. Existing projects all have a snapshot and are unaffected. No fake `CrawlSnapshot` rows are created.
- **FR-P2-24** — A new-site variant of `site_generator.TECH_CONSTRAINTS` ("images are provided", not "downloaded from the original site") is selected by `kind`. The redesign prompt text stays byte-for-byte identical.
- **FR-P2-25** — Status values are reused: `pending` → `extracting_blueprint` → `blueprint_ready` → `generating` → `ready`, plus the existing failure states. The client-ng progress page maps them to the new step labels when `kind == "new"`.

### 5.6 AI image agent

- **FR-P2-26** — A new helper in `openrouter_client.py` calls `chat_completion` with `modalities: ["image","text"]` and decodes the returned `message.images[].image_url` data URLs. It has the same retry, deadline and logging behaviour as existing calls.
- **FR-P2-27** — The model comes from a new admin setting **`image_model`**, default a Google Gemini image model on OpenRouter. The exact model id is chosen by the trial in Appendix D.
- **FR-P2-28** — **Logo and hero candidates** are generated *in the wizard / pop-up, before submission*, as a batch of 3–4 per role. Logo and hero batches are separate, so regenerating one doesn't redo the other.
- **FR-P2-29** — **Section images**: during `build_brief_blueprint`, `section_image_count` images (default 3; 0 = off) are generated once per project and shared by every tier. They are saved to `snapshot/image/` and listed in `metadata.assets` with `asset_type: "image"`, so `_copy_images`, the full-site build and storage cleanup handle them with no changes.
- **FR-P2-30** — Section images are **best-effort**. If generation fails or every candidate fails the quality check, the project continues without them (icon or plain layouts), and the failure is logged and shown on the admin project page. It never fails the project.
- **FR-P2-31** — Generated images go through a new `process_generated_image(data, role)` (role ∈ `logo`, `hero`, `section`) with the same safety as uploads: Pillow re-encode, metadata stripped, size caps. The existing upload function `process_image_bytes` and its tests stay untouched.
- **FR-P2-32** — Candidates are returned by polling (no WebSockets). The batch request returns a batch id, and the client polls its status every ~2–3 s.

### 5.7 Moderation

- **FR-P2-33** — Before any image call, a pre-check (blocklist + one cheap text-model check) runs on the business name, description and style notes. It refuses requests that name well-known brands ("like Nike", "Apple-style logo") or contain hateful or sexual content.
- **FR-P2-34** — Every image prompt includes, in code: *original design, no existing brand marks, no text or letters, no real people's likeness, no watermarks*.
- **FR-P2-35** — When the model refuses or returns nothing, the user sees: *"We couldn't generate this. Try a different description or upload your own."* A refused or empty batch **does not count** toward free batches and **is never charged**.
- **FR-P2-36** — Every image request is logged as `image_gen.*` events (prompt, model, role, candidates returned, refused yes/no, cost), for abuse and DMCA response, alongside the existing submission log.

### 5.8 Credits and pricing

- **FR-P2-37** — The new-site initial generation costs **1 credit**, through admin setting `new_site_generation_credits` (default 1, applies only to `kind == "new"`). It reuses the `generation_spend:{project}` ledger key. Redesign keeps `GENERATION_SPEND_CREDITS`.
- **FR-P2-38** — Tier download prices, purchase flow, and the `download_spend:{project}:{tier}` key are unchanged.
- **FR-P2-39** — **Image batches:**
  - Requirements: the user is signed in and has a balance of at least 1.
  - The **first batch per role per draft is free**, capped by an admin daily limit of **free batches per user** (default 3).
  - After that, each batch costs **2 credits** (admin setting).
  - Charged via `wallet_service.spend()` with key `image_regen:{draft_id}:{role}:{n}`, and **only after at least one candidate has passed the quality check**.
- **FR-P2-40** — Image usage is logged as `purpose="image_generation"` and **excluded from the generation cost-gate calibration**, the same way `seo` is. The cost gate adds a fixed per-image amount for section images to a new site's estimate.

### 5.9 Quality and output

See §6 (image quality), which is a functional requirement in full.

### 5.10 Admin

- **FR-P2-41** — New settings: `image_model`, `image_qc_model` (default: the existing vision model), `image_qc_min_score` (default 3), `allow_people_in_images` (default off), image regeneration price (default 2), free batches per user per day (default 3), `section_image_count` (default 3), `new_site_generation_credits` (default 1), draft expiry days (default 7).
- **FR-P2-42** — The admin project list shows the project `kind`. Admin search also matches `site_name` (new sites may have no URL).
- **FR-P2-43** — The admin project page for a new site shows:
  - the wizard answers (the brief);
  - every generated candidate with its quality-check result, and which one was picked;
  - section-image outcomes;
  - image costs as their own line in the per-job cost breakdown.

### 5.11 Copy and consent

- **FR-P2-44** — Consent wording:
  - **Redesign (unchanged):** "I own this website or have permission to redesign it."
  - **Design a new:** "The business details, logo and images I provide are mine to use, and I'll review any placeholder content before publishing."
  - **Under every AI candidate picker:** a short note, not a checkbox: "AI-generated images may resemble existing designs. Check before using commercially."
  - **ToS:** add a line saying users must check a generated logo for trademark conflicts before commercial use.
- **FR-P2-45** — For `kind == "new"`, client-ng's progress page, history and project page hide "View original" / source-URL links, show "Designing your site" instead of "Redesigning your site", and use the site name where they show the URL today (`core/project-status.ts`, `pages/project/project.page.html`, `pages/history/history.page.html`).

## 6. Image Quality

The approach is to let the image model do only what it's good at, and let code handle text, transparency, sizing and checking.

1. **Logos are a symbol only, never text.**
   - The model is always asked for a mark with no letters: an icon, a monogram shape or an abstract symbol. Image models often misspell words.
   - The site generator places the business name next to the mark as real HTML text in the blueprint's heading font: crisp, searchable and editable.
   - For the ZIP, code renders symbol + name in the chosen Google Font with Pillow into `logo-full.png`.
2. **Transparent logos.**
   - The prompt always asks for *a flat vector-style mark, centered, on a solid pure-white background, no shadows, no gradients, no texture*.
   - Code removes the near-white background with a threshold plus edge softening. `rembg` is a fallback only if edges remain.
   - Code then trims empty margins and saves a transparent PNG.
   - It produces **light-background and dark-background variants** (the dark one recoloured white). The generator picks whichever contrasts with the header color.
3. **Simple marks.** 1–2 colors from the brand colors or the style card palette. `favicon.png` and `apple-touch-icon.png` are generated from the same mark.
4. **No text inside photos.** Every hero and section prompt includes *no text, no letters, no signage, no logos, no watermarks*. Headlines stay in HTML.
5. **Fixed sizes.**

   | Image | Ratio | Target |
   |---|---|---|
   | Hero | 16:9 | ~1920×1080 |
   | Section | 4:3 or 1:1 | ~1200 px |
   | Logo | 1:1 | 1024×1024 |

   Code center-crops images with the wrong ratio. Images too small to look good are upscaled once or rejected and regenerated. Hero prompts ask for empty space on one side for the headline.
6. **One shared style block per project**, built in code from the style card, colors and industry. Example: *"Modern minimal photography, soft natural light, muted palette with #1E3A8A accents, clean backgrounds"*. It is prepended to the hero and every section prompt so the images read as a set. If the model supports a reference image, the picked hero is passed as the reference for section images.
7. **Avoid what image models get wrong.** Prompts favour objects, workspaces, products and environments over close-up faces, hands or crowds. `allow_people_in_images` defaults to off.
8. **Automatic quality check before the user sees anything.**
   - One call to the existing vision model per candidate returns `{has_text, has_watermark, has_artifacts, matches_brief, background_is_plain (logos), score_1_5}`.
   - Candidates with text, watermarks or artifacts, or scoring below `image_qc_min_score`, are discarded and regenerated **once**, free.
   - For logos, code also checks transparency coverage after background removal, and that the mark isn't tiny or off-center after trimming.
   - The picker shows only the candidates that passed, so possibly fewer than 4.
9. **Final encode.** Logos are saved as PNG with transparency. Heroes and section images are saved as WEBP at quality ~82. The SEO step's existing compression, dimensions and lazy-loading still apply.

## 7. Non-Functional Requirements

- **Latency:**
  - a candidate batch (generation + quality check) should finish in under ~60 s, with a hard per-call deadline;
  - section images add at most ~90 s to the pipeline and are skipped on timeout.
- **Cost ceiling:** image spend per new-site project (excluding paid regenerations) is tracked, and an admin alert threshold is configurable. See Appendix B for the budget.
- **Safety:** every generated or uploaded image is re-encoded server-side; SVG is never accepted or produced as an upload; filenames are always server-built.
- **Rate limiting:** image-batch endpoints are rate-limited per user, in addition to credit and daily caps.
- **Storage:** drafts and candidates are cleaned on expiry. Project images follow the existing retention rules (`storage_cleanup_service`), unchanged.
- **No WebSockets:** everything is polled, as in v1.
- **Observability:** new log lines use `extra={"event": ...}` with the `image_gen.*` and `brief.*` event names (see [LOGGING.md](LOGGING.md)).

## 8. Success Metrics (Phase 2)

- Share of all submissions that are "Design a new".
- Wizard completion rate (started → submitted), and drop-off by step.
- Candidate pick rate on the first batch vs. paid regenerations per draft.
- Quality-check rejection rate per image model.
- Purchase conversion for new sites vs. redesigns.
- Image cost per new-site project vs. the Appendix B budget.
- Share of new-site ZIPs where the user had placeholders: a proxy for how often contact details are skipped.

## 9. Assumptions & Open Risks

### Assumptions

- OpenRouter image models return PNG/WEBP as data URLs through the chat-completions API with `modalities`.
- The three existing template categories cover the industries offered in the wizard.
- A short brief plus Call B can produce copy as good as a crawled site's cleaned-up copy. To be checked in the Appendix D trial.

### Open risks

| Risk | Mitigation |
|---|---|
| Placeholder contact details published live | Obviously fake values, `REPLACE-BEFORE-LAUNCH.md`, excluded from structured data, consent wording |
| Logo quality and misspellings | Symbol-only logos, name in HTML, quality check, user picks |
| Trademark look-alike logos | Brand-name pre-check, "original design" prompt clause, user notice + ToS line |
| Regeneration cost overrun | Free first batch only, 2-credit regenerations, daily cap, charge only on success |
| Free-batch abuse via many accounts | Login + balance ≥1 + one draft per user + daily cap + rate limit; watch `image_gen.*` logs |
| Thin briefs → generic copy or invented FAQ facts | From-brief prompt, FAQ guard, adversarial unit test |
| The no-fabrication rule is relaxed | Only for contact-detail placeholders in new sites; flagged as a settled-rule change in CLAUDE.md, needs user sign-off at implementation time |
| Image model outages | Logo/hero: user can upload instead. Section images: best-effort, project continues |

## 10. Must Not Break (compatibility)

Rule: every Phase 2 change is **an addition, or only applies when `kind == "new"`**. Redesign projects, all existing rows and files, and `frontend/` / `frontend-playful/` must behave exactly as today. Checked against the code on 2026-11-24.

| Area | Risk | Requirement |
|---|---|---|
| `Project.source_url` (`models/project.py`) | Used in ~15 backend places (admin schemas typed `source_url: str`, analytics search/group-by, SEO origin fallback) and 27 files across all three frontends (`[href]="s.source_url"`, history, admin lists, delete confirm). A `null` would break or blank them | Nullable **in the database only**. Every API response keeps `source_url: str` non-null: the user's domain if given, else `"<site name> (new site)"`. Responses also gain `kind`. Only client-ng reads `kind` |
| `SubmissionLog.url` (NOT NULL) | A new site has no URL | Keep NOT NULL. Store `new-site:<project_id>` |
| `POST /projects`, `POST /projects/with-brand-assets` | Must not change | Behaviour identical. The pop-up's AI images arrive through one **optional** new form field `brand_draft_id`; absent means today's behaviour |
| Pipeline stages `run_crawl`, `extract_blueprint` | Must not change | Not modified. New stage `build_brief_blueprint` is separate |
| Full-site re-review (`tasks_full_site.py`) | Reviews `pages[1:]` from `scraped.json` when the blueprint is shorter | New sites write all pages to `scraped.json` and review only page 0, so this path runs unchanged |
| `metadata.json` readers (`site_generator.py`, `tasks_seo.py`) | Read the file without guards | The stub always exists and has `source_url` (may be null), `pages`, `assets`, `kind`. Readers already use `.get()` and handle a null origin (`PLACEHOLDER_ORIGIN`) |
| Section image storage | Affects `_copy_images` and cleanup | Saved in `snapshot/image/` + `metadata.assets`, so `_copy_images`, the full-site build and `plan_project_cleanup` stay unchanged |
| `brand_assets_service.process_image_bytes` | Upload validation and its tests | Untouched. Generated images use `process_generated_image` |
| `latest_page_count` | Used by tier actions and cleanup | The blueprint fallback applies only when no `CrawlSnapshot` exists, which never happens for existing projects |
| Prompts (`TECH_CONSTRAINTS`, Call B) | Calibration and output drift | Redesign text stays byte-for-byte identical; variants are picked by `kind` |
| Blueprint schema | Existing `scraped.json` / `blueprint.json` on disk | Only optional fields with defaults are added (`placeholder: false`); nothing renamed or removed |
| `seo_postprocess.blueprint_facts` | JSON-LD for redesigns | The placeholder filter does nothing for redesign blueprints (no placeholders exist) |
| Credit ledger keys | Exactly-once spending | `generation_spend:` and `download_spend:` are reused unchanged; only the `image_regen:` prefix is new |
| Cost gate calibration | Skew from image calls | `purpose="image_generation"` is excluded, like `seo` |
| Storage cleanup | New folders | `drafts/` lives outside `projects/` with its own expiry pass. `plan_project_cleanup` is not modified |
| Owner-facing routes | `deleted_at` rule (CLAUDE.md) | `POST /projects/new-site` and every new project route check ownership and `deleted_at`. Draft routes are user-scoped |
| Database migrations | Existing data | Additive only: `projects.kind` (default `redesign`), `source_url` drops NOT NULL, new `project_drafts` table, new settings rows. No data rewrite |
| Tests | Regressions | All existing suites pass unchanged (`tests/test_downloads.py`, wallet, PayPal, blueprint safety nets). New tests also cover the redesign path explicitly (Appendix D) |

---

## Appendix A — Technical touch-list

**Backend**

- `app/models/project.py`: `kind` column; `source_url` nullable.
- `app/models/project_draft.py` (new), plus an Alembic migration (additive).
- `app/routers/projects.py`:
  - `POST /projects/new-site`;
  - refactor `_create_project` (behaviour unchanged for existing routes);
  - optional `brand_draft_id` on `/with-brand-assets`;
  - response serialisers produce a non-null `source_url` + `kind`.
- `app/routers/drafts.py` (new): create/resume draft, save step, request image batch, poll batch, pick candidate.
- `app/workers/tasks_brief.py` (new): `build_brief_blueprint`. Registered in `app/workers/queue_worker.py`.
- `app/ai/brief_blueprint.py` (new): the deterministic wizard → `BlueprintDocument` mapping and the industry → category map.
- `app/ai/blueprint_schema.py`: optional `placeholder` field.
- `app/ai/blueprint_review.py`: a from-brief Call B prompt variant with the FAQ guard, selected by `kind`.
- `app/ai/site_generator.py`: new-site `TECH_CONSTRAINTS` variant, light/dark logo choice.
- `app/ai/image_agent.py` (new): prompts, shared style block, batch generation, quality check, background removal, crop/resize, variants, favicons, `logo-full.png`.
- `app/ai/openrouter_client.py`: image-generation helper.
- `app/services/brand_assets_service.py`: add `process_generated_image`.
- `app/services/tier_actions_service.py`: `latest_page_count` blueprint fallback.
- `app/ai/seo_postprocess.py`: placeholder exclusion in `blueprint_facts`; `REPLACE-BEFORE-LAUNCH.md`.
- ZIP builder: include logo variants, favicons and the checklist.
- `app/services/wallet_service.py`: no change (reuse `spend()`).
- Admin routers and services for the settings, project-kind column, brief view and candidates view.
- `app/services/storage_cleanup_service.py`: a separate draft-expiry pass (existing functions untouched).

**Frontend (client-ng only)**

- `pages/home/`: toggle; the wizard as its own component set under `pages/home/new-site/`.
- `shared/components/brand-assets-dialog.component.ts`: "Generate with AI" option per slot.
- `shared/components/`: a reusable candidate-picker component.
- `core/redowebs-api.service.ts` / `.models.ts`: draft and batch endpoints, `kind`.
- `core/project-status.ts`, `pages/project/`, `pages/history/`: labels and links that change by kind.
- `admin/`: the new settings and views. Copied by hand to other frontends only if wanted later.

## Appendix B — Cost budget (estimates, check in the trial)

| Item | Count | Est. unit cost | Est. cost |
|---|---|---|---|
| Logo batch | 4 images + 4 quality checks | ~$0.03–0.05 + ~$0.002 | ~$0.13–0.21 |
| Hero batch | 4 images + 4 quality checks | same | ~$0.13–0.21 |
| Quality-check regeneration (worst case) | +1 batch each | same | ~$0.26–0.42 |
| Section images | 3 + checks | same | ~$0.10–0.16 |
| **Typical new-site image cost** (free batches, no retries) | | | **~$0.35–0.60** |

Notes:
- The initial generation stays at 1 credit (≈ $1), so a new site costs more to run than a redesign. That's accepted for launch.
- `new_site_generation_credits` and `section_image_count` let the admin adjust this without a deploy.
- Paid regenerations (2 credits ≈ $2 per batch) are well above their cost.

## Appendix C — Settings defaults

| Setting | Default |
|---|---|
| `image_model` | Gemini image model on OpenRouter (id from the trial) |
| `image_qc_model` | existing vision model |
| `image_qc_min_score` | 3 |
| `allow_people_in_images` | off |
| Image regeneration price | 2 credits per batch |
| Free batches per user per day | 3 |
| `section_image_count` | 3 |
| `new_site_generation_credits` | 1 |
| Draft expiry | 7 days |

## Appendix D — Testing

**Unit tests** (following the project's testing bar: deterministic code and safety nets around AI calls, not the AI's taste):

- brief → blueprint mapping for fixed wizard answers, including synthetic `page_url`s and the industry → category map;
- FAQ guard: a fake Call B response inventing a fact is rejected;
- placeholders: flagged correctly and excluded from `blueprint_facts`/JSON-LD; `REPLACE-BEFORE-LAUNCH.md` lists them;
- empty-box sections never contain invented names, quotes or prices;
- image pipeline: background removal on fixture images, aspect-ratio crop, light/dark variants, `logo-full.png` render, favicon sizes;
- quality-check merge: a fake vision response with `has_text: true` or score 2 is discarded;
- credits: free-batch counting, daily cap, `image_regen:` idempotency, no charge on refused/empty/all-failed batches;
- `latest_page_count`: unchanged with a snapshot, blueprint fallback without one;
- **redesign regression:** redesign prompt text unchanged, `/projects` and `/with-brand-assets` behave as before, API `source_url` never null.

**Manual trial before launch** (the user runs it; Claude prepares it):

- About 10 made-up businesses across the three categories × 2–3 candidate image models, scored for logo, hero and section quality, and for copy quality from a brief.
- This picks the default `image_model` and tunes the prompts.
- Use the cheap model for any of Claude's own debug runs.

## Appendix E — Open questions

1. The exact Gemini image model id (decided by the trial).
2. Whether the free-batches-per-day default of 3 is right after looking at real usage.
3. The visual style of placeholder values and empty boxes in generated sites (a dashed outline plus a muted "sample" label is the proposal).
4. Whether to offer the image agent in `frontend/` later (out of scope now).
