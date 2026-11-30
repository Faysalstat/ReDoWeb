import { NgTemplateOutlet } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, OnDestroy, OnInit, computed, signal } from '@angular/core';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  CheckCircle,
  Download,
  ExternalLink,
  FileSearch,
  Globe,
  Layers,
  Lock,
  Loader2,
  LucideAngularModule,
  Maximize2,
  Monitor,
  RotateCcw,
  Search,
  Smartphone,
  Sparkles,
  Wand2,
  X,
} from 'lucide-angular';
import { toast } from 'ngx-sonner';
import { Subscription, switchMap, takeWhile, timer } from 'rxjs';

import { PreviewService } from '../../core/preview.service';
import {
  Stage,
  TERMINAL_STATUSES,
  stageOf,
  stageOrderFor,
  statusLabel,
  tierLabel,
} from '../../core/project-status';
import {
  InsufficientCreditsDetail,
  JobProgress,
  ProjectGenerationSummary,
  ProjectKind,
  ProjectStatusResponse,
  ProjectTierActions,
  TierActionStatus,
} from '../../core/redowebs-api.models';
import { RedoWebsApiService } from '../../core/redowebs-api.service';
import { WalletService } from '../../core/wallet.service';
import { rememberLastProjectId } from '../../shared/design/last-project';
import { UiButton } from '../../shared/ui/button.directive';
import { BrandImagesPanelComponent } from './brand-images-panel.component';

type StepStatus = 'done' | 'active' | 'pending';
type Device = 'desktop' | 'phone';
type BuyState = 'idle' | 'buying' | 'failed' | 'needs-credits';
type DownloadState = 'idle' | 'downloading' | 'failed';
type TierAction = 'full_site' | 'seo';

const NO_TIER_ACTIONS: ProjectTierActions = {
  full_site_status: 'none',
  seo_available: false,
  seo_status: 'none',
};

const POLL_INTERVAL_MS = 3000;
const SUBSTEP_INTERVAL_MS = 2400;

const SUBSTEPS: Partial<Record<Stage, string[]>> = {
  crawling: [
    'Fetching your homepage…',
    'Following navigation links…',
    'Checking robots.txt…',
    'Downloading images and fonts…',
  ],
  extracting: [
    'Reading page content…',
    'Identifying your logo and colors…',
    'Detecting fonts and tone of voice…',
    'Writing your brand blueprint…',
  ],
  generating: [
    'Sketching the new layout…',
    'Writing HTML and CSS…',
    'Wiring up navigation…',
    'Polishing typography and spacing…',
    'Double-checking accessibility…',
  ],
};

/** kind === 'new': there's no crawl, the brief stage reads the wizard answers. */
const NEW_SITE_SUBSTEPS: Partial<Record<Stage, string[]>> = {
  extracting: [
    'Reading your answers…',
    'Planning your pages and sections…',
    'Matching your style and colours…',
    'Writing your site blueprint…',
  ],
  generating: SUBSTEPS.generating,
};

/** /projects/:id: live status for a single project, reached either right
 * after submitting from the hero or by deep link from a History row. Owns
 * the 3s status poll. The logic is frontend/'s GenerationProgressComponent,
 * copied as-is; only the template (blueprint §7.12 progress, §7.15 preview
 * frame) and a few toasts are new. */
@Component({
  selector: 'app-project-page',
  standalone: true,
  imports: [NgTemplateOutlet, RouterLink, LucideAngularModule, UiButton, BrandImagesPanelComponent],
  templateUrl: './project.page.html',
})
export default class ProjectPage implements OnInit, OnDestroy {
  protected readonly icons = {
    AlertTriangle,
    ArrowLeft,
    Check,
    CheckCircle,
    Download,
    ExternalLink,
    FileSearch,
    Globe,
    Layers,
    Lock,
    Loader2,
    Maximize2,
    Monitor,
    RotateCcw,
    Search,
    Smartphone,
    Sparkles,
    Wand2,
    X,
  };
  readonly stage = signal<Stage>('crawling');
  readonly errorMessage = signal('');
  readonly status = signal<ProjectStatusResponse | null>(null);
  /** `kind` from the wizard's router state (T9.3b), only used until the
   * first status poll returns. Null for every other way in. */
  private kindHint: ProjectKind | null = null;
  /** Authed preview URL per tier key, fetched once per tier as each one
   * finishes generating and cached here so switching tabs doesn't re-mint a
   * token every click. */
  readonly previewUrls = signal<Record<string, string>>({});
  readonly selectedTier = signal<string | null>(null);
  readonly elapsedSeconds = signal(0);
  readonly subStatus = signal('');
  readonly isFullscreenPreview = signal(false);
  readonly device = signal<Device>('desktop');
  readonly tierLabel = tierLabel;
  readonly changeList = [
    'Rebuilt with a responsive layout for desktop and mobile',
    'Meta tags and Open Graph data added for search & social',
    'Alt text added to any images that were missing it',
    'Sitemap generated for search engines',
  ];
  /** The three pipeline stages, for the processing-progress rows. */
  readonly stages: { key: Stage; label: string; desc: string; icon: typeof Globe }[] = [
    { key: 'crawling', label: 'Crawling', desc: 'Reading pages, content, and brand assets', icon: Globe },
    { key: 'extracting', label: 'Extracting', desc: 'Identifying your logo, colors, fonts, and tone', icon: FileSearch },
    { key: 'generating', label: 'Generating', desc: 'Writing HTML, CSS, and JS for your site', icon: Wand2 },
  ];

  /** Phase 2: a site built from a wizard brief (no crawl). Everything gated
   * on this leaves a redesign's page exactly as it was. */
  isNewSite(): boolean {
    return this.projectKind() === 'new';
  }

  /** The status response's kind; until the first poll returns, the kind
   * the wizard passed in router state (null otherwise, i.e. a redesign). */
  private projectKind(): ProjectKind | null | undefined {
    const s = this.status();
    return s ? s.kind : this.kindHint;
  }

  /** Progress rows: the redesign's three stages, or for a new site
   * "Understanding your brief -> Generating [tiers] -> Done" (PRD-phase2 §4.1). */
  progressStages(): { key: Stage; label: string; desc: string; icon: typeof Globe }[] {
    if (!this.isNewSite()) {
      return this.stages;
    }
    const s = this.status();
    const tiers = Array.from(
      new Set([
        ...(s?.generations ?? []).map((gen) => gen.tier),
        ...(s?.current_tiers ?? []),
        ...(s?.tier_failures ?? []).map((failure) => failure.tier),
      ]),
    );
    return [
      { key: 'extracting', label: 'Understanding your brief', desc: 'Turning your answers into a site plan', icon: FileSearch },
      {
        key: 'generating',
        label: tiers.length ? `Generating ${tiers.map(tierLabel).join(', ')}` : 'Generating',
        desc: 'Writing HTML, CSS, and JS for your site',
        icon: Wand2,
      },
      { key: 'ready', label: 'Done', desc: 'Preview your designs and pick one', icon: CheckCircle },
    ];
  }

  /** Name to show where a redesign shows its URL. A new site's source_url
   * is the backend's display value ("Bloom Bakery (new site)", or the chosen
   * domain), so the blueprint's site name comes first. */
  siteLabel(): string {
    const s = this.status();
    if (!s) {
      return '';
    }
    return s.kind === 'new' ? s.blueprint?.site_name || s.source_url : s.source_url;
  }

  /** First sentence of the "What's happening" bubble. */
  workingNote(): string {
    return this.isNewSite()
      ? "We're building your site from the answers you gave in the wizard."
      : "We never touch your live site during this — we're only reading it to build the replacement.";
  }

  /** "What changed" list; a new site wasn't rebuilt from anything. */
  changeLines(): string[] {
    if (!this.isNewSite()) {
      return this.changeList;
    }
    return ['Built with a responsive layout for desktop and mobile', ...this.changeList.slice(1)];
  }

  private stageOrder(): Stage[] {
    return stageOrderFor(this.projectKind());
  }
  /** Per-tier Buy state -- 'buying' while POST /purchase is in flight,
   * 'needs-credits' after a 402 (drives the top-up prompt). */
  readonly buyStatus = signal<Record<string, BuyState>>({});
  /** Per-tier ZIP download state (purchase already happened). */
  readonly downloadStatus = signal<Record<string, DownloadState>>({});
  /** Set per tier when POST /purchase answers 402 -- drives the "needs N
   * more credits" prompt and its exact Top Up amount. */
  readonly downloadShortfall = signal<Record<string, InsufficientCreditsDetail>>({});
  /** Generate all pages / Run SEO click in flight, per tier. */
  readonly actionStarting = signal<Record<string, TierAction | null>>({});
  /** Last error from starting an action, per tier (the job's own failure
   * reason comes from status().tier_actions instead). */
  readonly actionError = signal<Record<string, string>>({});
  /** Download credit cost per enabled tier, from the public GET /tiers. */
  readonly tierCosts = signal<Record<string, number>>({});
  /** Tiers paid for during this visit, on top of status().purchased_tiers
   * (which only refreshes on the next poll). */
  private readonly paidThisSession = signal<string[]>([]);
  /** ?download=<tier> -- History's "Download" link: downloads the ZIP
   * automatically, but only for a tier that's already purchased. */
  private pendingAutoDownload: string | null = null;
  /** ?buy=<tier> -- set by the Top Up return URL so the purchase the user
   * was trying to make resumes automatically after paying. */
  private pendingAutoBuy: string | null = null;
  /** State for the awaiting_cost_approval screen (see
   * docs/generation-cost-gate-plan.md) -- `approving` while the Continue
   * click's POST is in flight. */
  readonly approving = signal(false);
  readonly approveError = signal('');
  /** Tiers whose retry POST is in flight, so each failed tier's button can
   * show its own pending state independently. */
  readonly retryingTiers = signal<string[]>([]);
  readonly retryError = signal('');

  get frameWidth(): number {
    return this.device() === 'phone' ? 360 : 900;
  }

  private pollSubscription?: Subscription;
  private tickSubscription?: Subscription;
  private substepSubscription?: Subscription;
  /** Follows running Generate all pages / Run SEO jobs. Separate from
   * pollSubscription on purpose: that one stops at the terminal "ready"
   * project status, which a purchased project already has. */
  private actionPollSubscription?: Subscription;

  constructor(
    private readonly route: ActivatedRoute,
    private readonly router: Router,
    private readonly api: RedoWebsApiService,
    private readonly preview: PreviewService,
    private readonly sanitizer: DomSanitizer,
    readonly wallet: WalletService
  ) {}

  isPurchased(tier: string): boolean {
    return (this.status()?.purchased_tiers ?? []).includes(tier) || this.paidThisSession().includes(tier);
  }

  tierCost(tier: string): number | null {
    return this.tierCosts()[tier] ?? null;
  }

  tierActions(tier: string): ProjectTierActions {
    return this.status()?.tier_actions?.[tier] ?? NO_TIER_ACTIONS;
  }

  /** Phase 2 R2: "Generate logo & hero" panel. The backend sets
   * brand_images_available on purchased tiers; a purchase made during this
   * visit counts too (the status poll has already stopped by then). */
  brandImagesAvailable(tier: string): boolean {
    return (
      this.isPurchased(tier) &&
      (this.tierActions(tier).brand_images_available === true || this.paidThisSession().includes(tier))
    );
  }

  /** A logo/hero switch (or auto-placed section images) changed the tier's
   * pages: mint a fresh preview token -- every rewritten sub-resource URL
   * carries it, so the swapped images aren't served from cache -- and add
   * the `v` token to the page URL, which reloads the iframe. */
  onBrandPreviewChanged(tier: string, version: number): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    const gen = this.status()?.generations.find((g) => g.tier === tier);
    if (!projectId || !gen) {
      return;
    }
    this.preview.getAuthedPreviewUrl(projectId, gen.preview_url_path).subscribe({
      next: (url) => {
        const separator = url.includes('?') ? '&' : '?';
        this.previewUrls.set({ ...this.previewUrls(), [tier]: `${url}${separator}v=${encodeURIComponent(version)}` });
      },
      error: () => {},
    });
  }

  /** "Generate all pages" only exists for multi-page sites. */
  hasMorePages(): boolean {
    return (this.status()?.page_count ?? 1) > 1;
  }

  pageCount(): number {
    return this.status()?.page_count ?? 1;
  }

  fullSiteStatus(tier: string): TierActionStatus {
    return this.tierActions(tier).full_site_status;
  }

  seoStatus(tier: string): TierActionStatus {
    return this.tierActions(tier).seo_status;
  }

  /** Run SEO waits for "Generate all pages" on a multi-page site, so SEO
   * always runs on the final site. A single-page site is already complete. */
  seoNeedsAllPages(tier: string): boolean {
    return this.hasMorePages() && this.fullSiteStatus(tier) !== 'succeeded';
  }

  canGenerateAllPages(tier: string): boolean {
    const status = this.fullSiteStatus(tier);
    return this.isPurchased(tier) && !this.actionStarting()[tier] && (status === 'none' || status === 'failed');
  }

  canRunSeo(tier: string): boolean {
    const status = this.seoStatus(tier);
    return (
      this.isPurchased(tier) &&
      this.tierActions(tier).seo_available &&
      !this.seoNeedsAllPages(tier) &&
      !this.actionStarting()[tier] &&
      (status === 'none' || status === 'failed')
    );
  }

  /** "3 of 6" for the running step of a job's progress checklist. */
  stepPosition(progress: JobProgress): string {
    const index = progress.steps.findIndex((step) => step.key === progress.step);
    return `${index < 0 ? 1 : index + 1} of ${progress.steps.length}`;
  }

  /** What the ZIP holds right now -- mirrors the backend's download
   * preference (SEO version, then all pages, then the home page). */
  zipContents(tier: string): string {
    const pages = this.hasMorePages() && this.fullSiteStatus(tier) === 'succeeded';
    const seo = this.seoStatus(tier) === 'succeeded';
    if (seo) {
      return pages || !this.hasMorePages() ? 'Full site, SEO optimized' : 'Home page, SEO optimized';
    }
    if (!this.hasMorePages()) {
      return 'Full site (1 page)';
    }
    return pages ? `All ${this.pageCount()} pages` : 'Home page only';
  }

  get isBusy(): boolean {
    return this.stageOrder().includes(this.stage());
  }

  get progressPercent(): number {
    const stage = this.stage();
    const order = this.stageOrder();
    const idx = order.indexOf(stage);
    if (idx < 0) {
      return 0;
    }
    const stageWidth = 100 / order.length;
    const completedWidth = idx * stageWidth;
    // "Generating" now covers every enabled tier run sequentially (could be
    // 3x as long as a single tier), so fill that last band proportionally
    // to tiers finished so far instead of jumping straight to 100% the
    // moment tier 1 of 3 starts.
    if (stage === 'generating') {
      const s = this.status();
      const fraction = s && s.tiers_total > 0 ? s.tiers_completed / s.tiers_total : 0;
      return Math.round(completedWidth + stageWidth * fraction);
    }
    return Math.round(completedWidth + stageWidth);
  }

  get formattedElapsed(): string {
    const total = this.elapsedSeconds();
    const minutes = Math.floor(total / 60);
    const seconds = total % 60;
    return minutes > 0 ? `${minutes}:${seconds.toString().padStart(2, '0')}` : `${seconds}s`;
  }

  statusLabelFor(stage: Stage): string {
    const order = this.stageOrder();
    const kind = this.projectKind();
    const idx = order.indexOf(stage);
    if (idx < 0) {
      return statusLabel(this.status()?.status ?? '', kind);
    }
    let label = `Step ${idx + 1} of ${order.length} — ${statusLabel(this.status()?.status ?? '', kind)}`;
    const s = this.status();
    if (stage === 'generating' && s && s.tiers_total > 1) {
      // Tiers now fan out and can run concurrently, so there's no single
      // "current tier" position -- list whichever ones are actually running.
      const runningLabels = s.current_tiers.map(tierLabel).join(', ');
      const suffix = runningLabels ? `: ${runningLabels}` : '';
      label += ` (${s.tiers_completed} of ${s.tiers_total} done${suffix})`;
    }
    return label;
  }

  /** Turns a prompt-file slug like "business_simpleweb_prompt" into a
   * readable label ("Business Simpleweb") for the results summary tile. */
  templateName(raw: string): string {
    return raw
      .replace(/_prompt$/i, '')
      .split(/[_-]+/)
      .filter(Boolean)
      .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
      .join(' ');
  }

  activeGeneration(): ProjectGenerationSummary | null {
    const tier = this.selectedTier();
    return this.status()?.generations.find((gen) => gen.tier === tier) ?? null;
  }

  activePreviewUrl(): string {
    const tier = this.selectedTier();
    return tier ? this.previewUrls()[tier] ?? '' : '';
  }

  selectTier(tier: string): void {
    this.selectedTier.set(tier);
  }

  stepStatus(step: Stage): StepStatus {
    // Only a new site's progress list has a "Done" row.
    if (step === 'ready') {
      return this.stage() === 'ready' ? 'done' : 'pending';
    }
    const order = this.stageOrder();
    if (order.indexOf(step) < order.indexOf(this.stage())) {
      return 'done';
    }
    if (this.stage() === step) {
      return 'active';
    }
    return 'pending';
  }

  /** Memoized on purpose: the iframe's [src] is compared by reference, and
   * bypassSecurityTrustResourceUrl() returns a new object on every call --
   * as a plain method, every change-detection pass (timers, the status
   * polls, mouse events) handed the iframe a "new" URL and reloaded the
   * preview. As a computed it only changes when the URL itself does
   * (tier switch, preview token fetched). */
  private readonly activePreviewUrlValue = computed(() => this.activePreviewUrl());
  readonly safePreviewUrl = computed<SafeResourceUrl>(() =>
    // Reads the string computed above, which only notifies when the URL
    // string really changes -- not when another tier's token lands in the
    // previewUrls map.
    this.sanitizer.bypassSecurityTrustResourceUrl(this.activePreviewUrlValue())
  );

  toggleFullscreenPreview(): void {
    this.isFullscreenPreview.set(!this.isFullscreenPreview());
  }

  openPreviewInNewTab(): void {
    window.open(this.activePreviewUrl(), '_blank', 'noopener');
  }

  tryAgain(): void {
    this.router.navigate(['/']);
  }

  /** "rejected" means the site itself is out of scope (too many pages,
   * blocks crawling, requires login) -- distinct from "failed", a system
   * error on our end. Same visual treatment either way, just different
   * framing so a site-side limitation doesn't read as "we broke". */
  errorHeading(): string {
    return this.status()?.status === 'rejected' ? "We couldn't process this site" : 'Something went wrong';
  }

  isRetrying(tier: string): boolean {
    return this.retryingTiers().includes(tier);
  }

  /** Re-runs one failed tier. The other tiers' finished previews stay
   * exactly as they are; only this tier rebuilds, against the blueprint
   * already on disk and at no extra credit cost. Polling has usually
   * already stopped by now (the project sits at the terminal "ready" or
   * "failed"), so it's restarted to follow the new attempt. */
  retryTier(tier: string): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    if (!projectId || this.isRetrying(tier)) {
      return;
    }
    this.retryError.set('');
    this.retryingTiers.set([...this.retryingTiers(), tier]);
    this.api.retryTier(projectId, tier).subscribe({
      next: () => {
        this.retryingTiers.set(this.retryingTiers().filter((key) => key !== tier));
        this.errorMessage.set('');
        this.stage.set('generating');
        this.startTicking();
        this.startSubstepCycling();
        this.startPolling(projectId);
      },
      error: () => {
        this.retryingTiers.set(this.retryingTiers().filter((key) => key !== tier));
        this.retryError.set(`Couldn't restart the ${tierLabel(tier)} tier — please try again.`);
      },
    });
  }

  /** Continue click on the awaiting_cost_approval screen -- a 200 with
   * approved: false (insufficient balance) is a normal outcome, not an
   * error; the next 3s poll tick picks up whatever project.status/cost_gate
   * is current either way, so there's nothing else to react to here. */
  approveGeneration(): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    if (!projectId) {
      return;
    }
    this.approving.set(true);
    this.approveError.set('');
    this.api.approveGeneration(projectId).subscribe({
      next: () => this.approving.set(false),
      error: () => {
        this.approving.set(false);
        this.approveError.set('Something went wrong — please try again.');
      },
    });
  }

  /** Top Up click when the wallet balance is short -- routes into the
   * existing (unwired) checkout page with the shortfall threaded through,
   * so wiring a real payment gateway later doesn't need this seam
   * re-plumbed. */
  goToTopUp(): void {
    const shortfall = this.status()?.cost_gate?.shortfall_credits;
    this.navigateToCheckout(shortfall ?? null, null);
  }

  /** Top Up from the Buy prompt -- comes back to this project with
   * ?buy=<tier> so the purchase resumes on return. */
  topUpForBuy(tier: string): void {
    this.navigateToCheckout(this.downloadShortfall()[tier]?.shortfall ?? null, tier);
  }

  private navigateToCheckout(credits: number | null, resumeBuyTier: string | null): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    const returnUrl = resumeBuyTier
      ? `/projects/${projectId}?buy=${encodeURIComponent(resumeBuyTier)}`
      : `/projects/${projectId}`;
    const queryParams: Record<string, string | number> = { returnUrl };
    if (credits) {
      queryParams['credits'] = credits;
    }
    this.router.navigate(['/checkout'], { queryParams });
  }

  ngOnInit(): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    if (!projectId) {
      this.router.navigate(['/']);
      return;
    }
    rememberLastProjectId(projectId);
    const navState: unknown = typeof history !== 'undefined' ? history.state : null;
    if (navState && typeof navState === 'object' && (navState as { kind?: unknown }).kind === 'new') {
      this.kindHint = 'new';
      // A new site has no crawl step: start on its first stage.
      this.stage.set(stageOf('', 'new'));
    }
    this.pendingAutoDownload = this.route.snapshot.queryParamMap.get('download');
    this.pendingAutoBuy = this.route.snapshot.queryParamMap.get('buy');
    this.api.getTiers().subscribe({
      next: (res) =>
        this.tierCosts.set(Object.fromEntries(res.items.map((t) => [t.key, t.download_credit_cost]))),
      error: () => {},
    });
    this.startTicking();
    this.startSubstepCycling();
    this.startPolling(projectId);
  }

  ngOnDestroy(): void {
    this.pollSubscription?.unsubscribe();
    this.tickSubscription?.unsubscribe();
    this.substepSubscription?.unsubscribe();
    this.actionPollSubscription?.unsubscribe();
  }

  /** Buy a tier's design -- the only charge (idempotent per project+tier,
   * so buying again costs nothing). Unlocks Download ZIP, Generate all
   * pages and (Pro/Premium) Run SEO; starts nothing by itself. */
  buy(tier: string): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    if (!projectId || this.buyStatus()[tier] === 'buying') {
      return;
    }
    this.setBuyStatus(tier, 'buying');
    this.api.purchaseTier(projectId, tier).subscribe({
      next: () => {
        if (!this.paidThisSession().includes(tier)) {
          this.paidThisSession.set([...this.paidThisSession(), tier]);
        }
        this.wallet.refresh();
        this.setBuyStatus(tier, 'idle');
        toast.success(`${tierLabel(tier)} design purchased`, {
          description: 'Download it any time, free. More actions are unlocked below.',
        });
      },
      error: (err: HttpErrorResponse) => {
        const detail = err.error?.detail;
        if (err.status === 402 && detail && typeof detail === 'object') {
          const short = detail as InsufficientCreditsDetail;
          this.downloadShortfall.set({ ...this.downloadShortfall(), [tier]: short });
          this.wallet.set(short.balance);
          this.setBuyStatus(tier, 'needs-credits');
        } else {
          this.setBuyStatus(tier, 'failed');
        }
      },
    });
  }

  /** Downloads the best finished output right now (SEO version, then all
   * pages, then the home page) -- no charge, the tier is already bought. */
  download(tier: string): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    if (!projectId || !this.isPurchased(tier)) {
      return;
    }
    this.setDownloadStatus(tier, 'downloading');
    this.api.downloadFile(projectId, tier).subscribe({
      next: (blob) => {
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = `${projectId}-${tier}.zip`;
        anchor.click();
        URL.revokeObjectURL(url);
        this.setDownloadStatus(tier, 'idle');
      },
      error: () => {
        this.setDownloadStatus(tier, 'failed');
        toast.error('Something went wrong preparing your download — try again.');
      },
    });
  }

  generateAllPages(tier: string): void {
    if (this.canGenerateAllPages(tier)) {
      this.startAction(tier, 'full_site');
    }
  }

  runSeo(tier: string): void {
    if (this.canRunSeo(tier)) {
      this.startAction(tier, 'seo');
    }
  }

  private startAction(tier: string, action: TierAction): void {
    const projectId = this.route.snapshot.paramMap.get('id');
    if (!projectId) {
      return;
    }
    this.actionStarting.set({ ...this.actionStarting(), [tier]: action });
    this.actionError.set({ ...this.actionError(), [tier]: '' });
    const request =
      action === 'full_site' ? this.api.startFullSite(projectId, tier) : this.api.startSeo(projectId, tier);
    request.subscribe({
      next: () => {
        this.actionStarting.set({ ...this.actionStarting(), [tier]: null });
        this.startActionPolling(projectId, true);
        toast.success(action === 'full_site' ? 'Generating all pages' : 'SEO agent started', {
          description: 'This runs in the background. You can leave this page and come back.',
        });
      },
      error: (err: HttpErrorResponse) => {
        this.actionStarting.set({ ...this.actionStarting(), [tier]: null });
        const detail = err.error?.detail;
        this.actionError.set({
          ...this.actionError(),
          [tier]: typeof detail === 'string' ? detail : 'Something went wrong — please try again.',
        });
        // A 409 usually means the state moved on (already running/done) --
        // refresh so the buttons reflect it.
        this.startActionPolling(projectId, true);
      },
    });
  }

  /** Polls the project while any tier's Generate all pages / Run SEO job is
   * running. `force` polls at least once even if nothing looks running yet
   * (right after a start click, before the next status shows the job). */
  private startActionPolling(projectId: string, force = false): void {
    if (!force && this.actionPollSubscription && !this.actionPollSubscription.closed) {
      return;
    }
    this.actionPollSubscription?.unsubscribe();
    this.actionPollSubscription = timer(0, POLL_INTERVAL_MS)
      .pipe(
        switchMap(() => this.api.getProjectStatus(projectId)),
        takeWhile((res) => anyTierActionRunning(res), true)
      )
      .subscribe({
        next: (res) => this.handleStatus(projectId, res),
        error: () => {},
      });
  }

  private setBuyStatus(tier: string, value: BuyState): void {
    this.buyStatus.set({ ...this.buyStatus(), [tier]: value });
  }

  private setDownloadStatus(tier: string, value: DownloadState): void {
    this.downloadStatus.set({ ...this.downloadStatus(), [tier]: value });
  }

  // The three start* methods below unsubscribe first so they're safe to
  // call again mid-session -- retryTier() restarts all three after the
  // poll has already terminated on a previous terminal status.
  private startTicking(): void {
    this.tickSubscription?.unsubscribe();
    this.tickSubscription = timer(1000, 1000).subscribe(() => {
      this.elapsedSeconds.set(this.elapsedSeconds() + 1);
    });
  }

  private startSubstepCycling(): void {
    this.substepSubscription?.unsubscribe();
    let lastStage: Stage | null = null;
    let index = -1;
    this.substepSubscription = timer(0, SUBSTEP_INTERVAL_MS).subscribe(() => {
      const currentStage = this.stage();
      const list = (this.isNewSite() ? NEW_SITE_SUBSTEPS : SUBSTEPS)[currentStage] ?? [];
      if (list.length === 0) {
        this.subStatus.set('');
        return;
      }
      if (currentStage !== lastStage) {
        lastStage = currentStage;
        index = 0;
      } else {
        index = (index + 1) % list.length;
      }
      this.subStatus.set(list[index]);
    });
  }

  private stopLiveIndicators(): void {
    this.tickSubscription?.unsubscribe();
    this.substepSubscription?.unsubscribe();
  }

  private startPolling(projectId: string): void {
    this.pollSubscription?.unsubscribe();
    this.pollSubscription = timer(0, POLL_INTERVAL_MS)
      .pipe(
        switchMap(() => this.api.getProjectStatus(projectId)),
        takeWhile((res) => !TERMINAL_STATUSES.has(res.status), true)
      )
      .subscribe({
        next: (res) => this.handleStatus(projectId, res),
        error: (err: HttpErrorResponse) => this.fail(err),
      });
  }

  private handleStatus(projectId: string, res: ProjectStatusResponse): void {
    this.status.set(res);
    const stage = stageOf(res.status, res.kind);

    if (stage === 'error') {
      this.errorMessage.set(res.rejection_reason || 'Something went wrong. Please try again.');
      this.stage.set('error');
      this.stopLiveIndicators();
      return;
    }

    this.stage.set(stage);

    for (const gen of res.generations) {
      this.ensurePreviewUrl(projectId, gen);
    }
    if (this.selectedTier() === null && res.generations.length > 0) {
      this.selectedTier.set(res.generations[0].tier);
    }

    if (stage === 'ready') {
      this.stopLiveIndicators();
      // A reload (or another tab) while Generate all pages / Run SEO runs:
      // keep following it.
      if (anyTierActionRunning(res)) {
        this.startActionPolling(projectId);
      }
    }
    this.resumePendingActions(res);
  }

  /** ?buy=<tier> (Top Up return) resumes the purchase; ?download=<tier>
   * (History link) downloads the ZIP, but only for a tier already bought --
   * otherwise it just selects the tier so its Buy button is in view. The
   * param is dropped afterwards so a refresh doesn't repeat it. */
  private resumePendingActions(res: ProjectStatusResponse): void {
    const buyTier = this.pendingAutoBuy;
    if (buyTier && res.generations.some((gen) => gen.tier === buyTier)) {
      this.pendingAutoBuy = null;
      this.selectedTier.set(buyTier);
      this.router.navigate([], { relativeTo: this.route, queryParams: {}, replaceUrl: true });
      this.buy(buyTier);
    }
    const downloadTier = this.pendingAutoDownload;
    if (downloadTier && res.generations.some((gen) => gen.tier === downloadTier)) {
      this.pendingAutoDownload = null;
      this.selectedTier.set(downloadTier);
      this.router.navigate([], { relativeTo: this.route, queryParams: {}, replaceUrl: true });
      if (this.isPurchased(downloadTier)) {
        this.download(downloadTier);
      }
    }
  }

  /** Mints (once) and caches the authed iframe-loadable preview URL for one
   * tier's already-finished output, so re-polling or switching tabs never
   * re-requests a token for a tier already fetched. */
  private ensurePreviewUrl(projectId: string, gen: ProjectGenerationSummary): void {
    if (this.previewUrls()[gen.tier]) {
      return;
    }
    this.preview.getAuthedPreviewUrl(projectId, gen.preview_url_path).subscribe({
      next: (url) => this.previewUrls.set({ ...this.previewUrls(), [gen.tier]: url }),
      error: () => this.previewUrls.set({ ...this.previewUrls(), [gen.tier]: '' }),
    });
  }

  /** Called when the status-poll request itself fails (as opposed to the
   * project reaching a terminal failed/rejected status normally) -- e.g.
   * the backend is unreachable, or the project id doesn't exist/isn't the
   * caller's. Distinguished from handleStatus()'s rejection_reason path so
   * a dropped connection doesn't get mistaken for a site-crawl failure. */
  private fail(err: HttpErrorResponse): void {
    const detail = err.error?.detail;
    if (typeof detail === 'string') {
      this.errorMessage.set(detail);
    } else if (err.status === 0) {
      this.errorMessage.set("Couldn't reach the server. Check your connection and try again.");
    } else {
      this.errorMessage.set('Something went wrong. Please try again.');
    }
    this.stage.set('error');
    this.stopLiveIndicators();
  }
}

function anyTierActionRunning(res: ProjectStatusResponse): boolean {
  return Object.values(res.tier_actions ?? {}).some(
    (actions) => actions.full_site_status === 'running' || actions.seo_status === 'running'
  );
}
