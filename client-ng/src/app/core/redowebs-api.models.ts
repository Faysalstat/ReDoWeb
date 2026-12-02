export interface PageRecord {
  url: string;
  http_status: number;
  storage_path: string;
}

export interface AssetRecord {
  original_url: string;
  asset_type: string;
  storage_path: string;
  content_type?: string | null;
}

export interface CrawlResponse {
  project_id: string;
  source_url: string;
  page_count: number;
  pages: PageRecord[];
  assets: AssetRecord[];
}

export interface ColorPalette {
  primary: string;
  secondary: string;
  accent: string;
}

export interface Fonts {
  heading: string;
  body: string;
}

export interface Frontmatter {
  site_name: string;
  colors: ColorPalette;
  logo?: string | null;
  fonts: Fonts;
  tone?: string | null;
}

export interface BlueprintResponse {
  project_id: string;
  design_md_path: string;
  frontmatter: Frontmatter;
  design_md: string;
}

export interface PostprocessReport {
  alt_text_added: string[];
  og_tags_added: string[];
  contrast_warnings: string[];
  sitemap_written: boolean;
}

export interface GenerationUsage {
  prompt_tokens: number;
  completion_tokens: number;
}

export interface GenerationResponse {
  project_id: string;
  tier: string;
  postprocess: PostprocessReport;
  template_used: string;
  output_dir: string;
  files: string[];
  summary: string;
  usage: GenerationUsage;
  iterations: number;
}

// --- Async job (Celery-backed) submission + polling ---

export interface ProjectSubmitResponse {
  project_id: string;
  status: string;
}

export interface ProjectBlueprintSummary {
  site_name?: string | null;
  colors?: ColorPalette | null;
  fonts?: Fonts | null;
  tone?: string | null;
}

export interface ProjectGenerationSummary {
  tier: string;
  template_used: string;
  preview_url_path: string;
  summary?: string | null;
  contrast_warnings: string[];
}

/** An enabled tier whose latest generation failed. Reported alongside any
 * tiers that succeeded -- one tier failing never fails the whole project,
 * and each failure is retryable at no extra credit cost. */
export interface ProjectTierFailure {
  tier: string;
  failure_reason?: string | null;
}

export interface TierRetryResponse {
  project_id: string;
  tier: string;
  status: string;
}

/** Only present while status === "awaiting_cost_approval" -- see
 * docs/generation-cost-gate-plan.md. */
export interface GenerationCostGateInfo {
  estimated_cost_usd: number;
  required_credits: number;
  current_balance: number;
  shortfall_credits: number;
}

export interface GenerationApprovalResponse {
  project_id: string;
  status: string;
  approved: boolean;
  estimated_cost_usd: number;
  required_credits: number;
  current_balance: number;
  shortfall_credits: number;
}

export interface ProjectStatusResponse {
  project_id: string;
  status: string;
  rejection_reason?: string | null;
  source_url: string;
  /** Phase 2: 'new' = built from a wizard brief. Optional, so responses
   * from before Phase 2 still type-check (absent means 'redesign'). */
  kind?: ProjectKind;
  blueprint?: ProjectBlueprintSummary | null;
  /** One entry per tier that has finished generating so far -- populated
   * progressively, not only once the whole project is "ready". */
  generations: ProjectGenerationSummary[];
  tiers_total: number;
  tiers_completed: number;
  /** Tiers now fan out and generate independently, so more than one can be
   * "running" at once -- plural, not just the tail of a chain. */
  current_tiers: string[];
  /** Populated whenever an enabled tier's latest generation failed,
   * including on an otherwise-"ready" project where other tiers succeeded. */
  tier_failures: ProjectTierFailure[];
  cost_gate?: GenerationCostGateInfo | null;
  /** Tiers already paid for -- re-downloading these is free. */
  purchased_tiers: string[];
  /** Past the storage retention window: unpurchased previews were deleted,
   * so `generations` lists purchased tiers only and Buy/Retry are gone. */
  previews_expired?: boolean;
  previews_expired_at?: string | null;
  /** Crawled page count -- "Generate all pages" is offered only when > 1. */
  page_count: number;
  /** Per finished tier: Generate all pages / Run SEO state. */
  tier_actions: Record<string, ProjectTierActions>;
}

export type TierActionStatus = 'none' | 'running' | 'succeeded' | 'failed';

/** Post-purchase action state for one tier (backend
 * services/tier_actions_service.py). `seo_available` is the single source
 * of truth for which tiers offer the SEO agent (Pro/Premium). */
export interface ProjectTierActions {
  full_site_status: TierActionStatus;
  full_site_failure_reason?: string | null;
  seo_available: boolean;
  seo_status: TierActionStatus;
  seo_failure_reason?: string | null;
  /** Live progress of the latest SEO run (user-facing slice; the full log
   * incl. debug entries is admin-only). */
  seo_progress?: JobProgress | null;
  /** Phase 2 R2: "Generate logo & hero" is offered on this purchased tier. */
  brand_images_available?: boolean;
  /** Phase 2 R2: the newest image run's status. */
  brand_images_status?: TierActionStatus;
}

export interface JobProgressStep {
  key: string;
  label: string;
  status: 'pending' | 'running' | 'done' | 'failed';
}

export interface JobActivityEntry {
  at: string;
  level: 'debug' | 'info' | 'warning' | 'error';
  message: string;
}

/** A long-running job's progress (backend services/job_progress.py). */
export interface JobProgress {
  status: 'running' | 'succeeded' | 'failed';
  step?: string | null;
  label: string;
  percent: number;
  detail: string;
  steps: JobProgressStep[];
  /** Last few user-facing entries (status response) -- or the full log as
   * `log` on the admin project page. */
  activity?: JobActivityEntry[];
  log?: JobActivityEntry[];
  seconds?: number;
  updated_at?: string;
}

export interface ProjectListItem {
  project_id: string;
  source_url: string;
  /** Phase 2: optional, absent means 'redesign'. */
  kind?: ProjectKind;
  status: string;
  created_at: string;
  tier?: string | null;
  purchased_tiers: string[];
  previews_expired?: boolean;
  /** Phase 2 (T9.3a): a new site's display name; null for a redesign and
   * for a new site without a blueprint yet. */
  site_name?: string | null;
}

// --- Auth (Google SSO) ---

export interface UserOut {
  id: string;
  email: string;
  is_admin: boolean;
}

export interface WalletResponse {
  balance: number;
}

// --- Preview (authed, owner-or-admin) ---

export interface PreviewTokenResponse {
  preview_token: string;
  expires_in: number;
}

// --- Buy a design, then Download / Generate all pages / Run SEO ---

export interface PurchaseResponse {
  purchased: boolean;
  project_id: string;
  tier: string;
}

/** POST /full-site and POST /seo -- the action is now running. */
export interface ActionStartResponse {
  status: 'running';
  project_id: string;
  tier: string;
  job_id: string;
}

/** Body of a 402 from POST /projects/{id}/purchase -- enough to offer an
 * exact top-up instead of a generic failure. */
export interface InsufficientCreditsDetail {
  message: string;
  required: number;
  balance: number;
  shortfall: number;
}

// --- Billing (PayPal credit packs) ---

export interface BillingConfigResponse {
  /** False until the backend has PayPal credentials configured. */
  enabled: boolean;
  /** 'mock' = local test mode: every payment succeeds, no PayPal involved. */
  mode: 'paypal' | 'mock';
  paypal_client_id: string;
  paypal_env: string;
  currency: string;
}

export interface CreditPack {
  id: string;
  name: string;
  credits: number;
  price_usd_cents: number;
}

export interface CreditPackListResponse {
  items: CreditPack[];
}

export interface CreateOrderResponse {
  order_id: string;
  purchase_id: string;
}

export interface CaptureResponse {
  status: 'completed' | 'pending' | 'failed' | 'refunded';
  credits_granted: number;
  balance: number;
  reason?: string | null;
}

export interface PurchaseHistoryItem {
  id: string;
  created_at: string;
  credits: number;
  amount_usd_cents: number;
  status: string;
  source: string;
}

export interface PurchaseHistoryResponse {
  items: PurchaseHistoryItem[];
}

export interface PublicTier {
  key: string;
  label: string;
  download_credit_cost: number;
}

export interface PublicTierListResponse {
  items: PublicTier[];
}

// --- Phase 2: project kind ---

/** 'redesign' = crawled from a live site, 'new' = built from a wizard brief. */
export type ProjectKind = 'redesign' | 'new';

// --- Phase 2: "Design a new website" drafts (backend schemas/draft.py) ---

export type DraftKind = 'new' | 'redesign_assets';
export type DraftImageRole = 'logo' | 'hero';
export type StyleCardKey = 'modern' | 'minimal' | 'bold' | 'elegant' | 'playful';
export type SiteGoal = 'book' | 'call' | 'buy' | 'visit' | 'contact';
export type DraftPageKey =
  | 'home'
  | 'about'
  | 'services'
  | 'contact'
  | 'faq'
  | 'gallery'
  | 'pricing'
  | 'team'
  | 'testimonials';

export interface DraftServiceItem {
  title: string;
  description?: string | null;
}

export interface DraftContactInfo {
  phone?: string | null;
  email?: string | null;
  address?: string | null;
  hours?: string | null;
  social_links?: string[] | null;
}

/** The wizard brief (backend NewSiteAnswers). Every field is optional while
 * drafting; unknown keys are rejected by the backend. */
export interface NewSiteAnswers {
  business_name?: string | null;
  industry?: string | null;
  description?: string | null;
  audience?: string | null;
  goal?: SiteGoal | null;
  cta_text?: string | null;
  services?: DraftServiceItem[] | null;
  pages?: DraftPageKey[] | null;
  custom_page?: string | null;
  style_card?: StyleCardKey | null;
  colors?: string[] | null;
  style_notes?: string | null;
  contact?: DraftContactInfo | null;
  contact_later?: boolean | null;
  domain?: string | null;
}

export interface DraftBatchSummary {
  batch_id: string;
  role: string;
  status: string;
  is_free: boolean;
  charged_credits: number;
  passed_count: number;
  created_at?: string | null;
}

export interface DraftResponse {
  draft_id: string;
  kind: DraftKind;
  /** NewSiteAnswers for kind 'new'. */
  answers: NewSiteAnswers;
  selected_logo?: string | null;
  selected_hero?: string | null;
  /** candidate_id of the selection, for getDraftImageBlob(). */
  selected_logo_id?: string | null;
  selected_hero_id?: string | null;
  batches: DraftBatchSummary[];
  expires_at: string;
  submitted_project_id?: string | null;
  missing_fields: string[];
}

export interface IndustryItem {
  key: string;
  label: string;
  category: string;
}

export interface IndustriesResponse {
  industries: IndustryItem[];
}

// --- Phase 2 R2: post-purchase "Generate logo & hero" (schemas/brand_images.py) ---

export type BrandImageRole = 'logo' | 'hero';

export interface BrandImageCandidate {
  candidate_id: string;
  batch_id: string;
  role: string;
  passed: boolean;
  qc?: Record<string, unknown> | null;
  /** Owner-only API path (needs the bearer token): fetch it with
   * getBrandImageBlob() and show an object URL, not a plain <img src>. */
  image_url?: string | null;
}

export interface BrandImageRun {
  run_number: number;
  status: TierActionStatus;
  /** role -> that role's batch status (queued | running | succeeded | failed | refused). */
  roles: Record<string, string>;
  included: boolean;
  quoted_credits?: number | null;
  charged_credits: number;
  created_at?: string | null;
  finished_at?: string | null;
  candidates: BrandImageCandidate[];
  /** New sites: this run's section images were placed automatically (T9.3a). */
  sections_applied?: boolean;
}

export interface BrandImageSelectionState {
  role: string;
  /** null = Original (also before the first switch). */
  candidate_id?: string | null;
  batch_id?: string | null;
  version: number;
  applied_at?: string | null;
  /** Per output dir (preview / full / seo): applied | not_used | original. */
  dirs: Record<string, string>;
  /** Owner-only API path of the tier's Original image for this role (needs
   * the bearer token: getBrandOriginalBlob()); null when there is none,
   * e.g. a text wordmark logo (T9.3a). */
  original_image_url?: string | null;
}

export interface BrandImagesResponse {
  project_id: string;
  tier: string;
  status: TierActionStatus;
  run_active: boolean;
  next_run_credits: number;
  next_run_included: boolean;
  /** Preview cache-busting token (?v=); grows on every switch of the tier. */
  v: number;
  selections: BrandImageSelectionState[];
  /** Newest first. */
  runs: BrandImageRun[];
  /** T10.7: the logo's "Show name in logo" / Auto-Light-Dark prefs. */
  logo_display?: LogoDisplayState | null;
  /** T10.5: false while the admin has hero generation off -- runs make
   * logos only. Missing (older backend) counts as on. */
  hero_enabled?: boolean;
}

export type LogoTheme = 'auto' | 'light' | 'dark';

export interface LogoDisplayState {
  /** null = the smart default (`show_name_default`). */
  show_name?: boolean | null;
  show_name_default: boolean;
  theme: LogoTheme;
  /** What `auto` resolves to for this tier right now. */
  theme_resolved: 'light' | 'dark';
}

/** PUT .../brand-images/logo-display body. */
export interface LogoDisplayRequest {
  show_name: boolean | null;
  theme: LogoTheme;
}

/** GET/PUT /projects/{id}/logo-brief (per project, any purchased tier). */
export interface LogoBriefResponse {
  brand_name: string;
  logo_idea?: string | null;
  /** False while nothing is saved: the fields are the blueprint pre-fill. */
  saved: boolean;
  suggested_brand_name: string;
  suggested_logo_idea?: string | null;
}

export interface LogoBriefRequest {
  brand_name: string;
  logo_idea: string | null;
}

/** POST .../brand-images (start a run): `quoted_credits` is 0 for the
 * included run. Poll GET .../brand-images for progress. */
export interface BrandImageRunStartResponse {
  run_number: number;
  quoted_credits: number;
}

/** Public -- one logo in the footer's "Trusted by leading companies" strip
 * (admin-managed). logo_url is a path on the API origin. */
export interface PublicTrustedCompany {
  id: string;
  name: string;
  logo_url: string;
}

export interface PublicTrustedCompanyListResponse {
  items: PublicTrustedCompany[];
}
