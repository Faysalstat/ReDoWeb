import { HttpErrorResponse } from '@angular/common/http';
import {
  Component,
  Directive,
  ElementRef,
  OnDestroy,
  computed,
  effect,
  input,
  output,
  signal,
  untracked,
} from '@angular/core';
import { RouterLink } from '@angular/router';
import { Check, Image as ImageIcon, Loader2, LucideAngularModule, Sparkles } from 'lucide-angular';
import { Observable, Subscription, map, of, retry, switchMap, takeWhile, throwError, timer } from 'rxjs';

import {
  BrandImageCandidate,
  BrandImageRole,
  BrandImagesResponse,
  InsufficientCreditsDetail,
  LogoBriefResponse,
  LogoTheme,
  ProjectKind,
} from '../../core/redowebs-api.models';
import { RedoWebsApiService } from '../../core/redowebs-api.service';
import { WalletService } from '../../core/wallet.service';
import { UiButton } from '../../shared/ui/button.directive';
import { UiInput, UiLabel, UiTextarea } from '../../shared/ui/primitives';

const POLL_INTERVAL_MS = 3000;
/** Consecutive transient poll failures before giving up. */
const MAX_POLL_RETRIES = 5;

/** Offline, a server error or rate limiting: worth retrying the poll. */
function isTransient(err: unknown): boolean {
  const status = err instanceof HttpErrorResponse ? err.status : 0;
  return status === 0 || status === 429 || status >= 500;
}

/** Start / switch answered 429 (backend rate limit). */
const RATE_LIMITED_MESSAGE = "You're doing that a lot — please wait a minute and try again.";

const ROLES: { role: BrandImageRole; label: string }[] = [
  { role: 'logo', label: 'Logo' },
  { role: 'hero', label: 'Hero' },
];

type StartError = { kind: 'credits'; detail: InsufficientCreditsDetail } | { kind: 'message'; text: string };

const LOGO_THEMES: { value: LogoTheme; label: string }[] = [
  { value: 'auto', label: 'Auto' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
];

const BRAND_NAME_MAX = 80;
const LOGO_IDEA_MAX = 300;

/** The first message of a FastAPI 422 (`detail: [{msg}]`), without
 * pydantic's "Value error, " prefix. */
function validationMessage(err: HttpErrorResponse): string {
  const detail = err.error?.detail;
  const first = Array.isArray(detail) ? detail[0]?.msg : typeof detail === 'string' ? detail : '';
  return typeof first === 'string' && first ? first.replace(/^Value error, /, '') : '';
}

/** Emits once when the host element first scrolls into view, so a
 * thumbnail's blob is only fetched when it's about to be seen. */
@Directive({ selector: '[appInView]', standalone: true })
export class InViewDirective implements OnDestroy {
  readonly appInView = output<void>();
  private readonly observer?: IntersectionObserver;

  constructor(el: ElementRef<HTMLElement>) {
    if (typeof IntersectionObserver === 'undefined') {
      queueMicrotask(() => this.appInView.emit());
      return;
    }
    this.observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        this.observer?.disconnect();
        this.appInView.emit();
      }
    }, { rootMargin: '200px' });
    this.observer.observe(el.nativeElement);
  }

  ngOnDestroy(): void {
    this.observer?.disconnect();
  }
}

/** Post-purchase "Generate logo & hero" (PRD-phase2 R2 FR-P2-46..52):
 * start a run (first one included, later ones cost credits), poll it while
 * it runs, then pick Original or a candidate per role. Candidate images
 * need the bearer token, so they're fetched as blobs and shown through
 * object URLs (revoked on reset and destroy). Only rendered by the project
 * page for a purchased tier. */
@Component({
  selector: 'app-brand-images-panel',
  standalone: true,
  imports: [RouterLink, LucideAngularModule, UiButton, UiInput, UiLabel, UiTextarea, InViewDirective],
  template: `
    <div class="mt-5 p-4 rounded-xl border border-border/40 bg-card/30" role="group" aria-labelledby="brand-images-title">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="min-w-0">
          <h3 id="brand-images-title" class="text-sm font-semibold">{{ heroEnabled() ? 'Logo & hero image' : 'Logo' }}</h3>
          <p class="text-xs text-muted-foreground mt-0.5">Let AI create new options for this design, then pick the ones you like.</p>
        </div>
        @if (data(); as d) {
          @if (!d.run_active && !confirming()) {
            <button
              uiButton
              variant="outline"
              type="button"
              class="rounded-xl border-primary/40 text-primary hover:bg-primary/10"
              [disabled]="starting() || briefSaving()"
              (click)="onStartClick()"
            >
              @if (starting()) {
                <lucide-icon [img]="icons.Loader2" class="w-4 h-4 animate-spin" /> Starting…
              } @else {
                <lucide-icon [img]="icons.Sparkles" class="w-4 h-4" /> {{ startLabel() }}
                <span class="ml-1 text-[11px] px-2 py-0.5 rounded-full border font-semibold"
                  [class]="d.next_run_included ? 'border-green-500/30 bg-green-500/10 text-green-400' : 'border-yellow-400/30 bg-yellow-400/10 text-yellow-300'">
                  {{ d.next_run_included ? 'Included' : d.next_run_credits + ' credits' }}
                </span>
              }
            </button>
          }
        }
      </div>

      @if (brief() && data() && !data()!.run_active) {
        <form class="mt-4 p-3 rounded-lg border border-border/40 bg-background/40" aria-labelledby="logo-brief-title" (submit)="$event.preventDefault(); saveBrief()">
          <p id="logo-brief-title" class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Logo brief</p>
          <p class="text-xs text-muted-foreground mt-0.5">The exact name is added next to the AI's symbol. Editing is free.</p>
          <div class="mt-3 grid gap-3 sm:grid-cols-2">
            <div class="grid gap-1.5">
              <label uiLabel for="logo-brief-name" class="text-xs">Brand name</label>
              <input uiInput id="logo-brief-name" type="text" maxlength="80" required autocomplete="organization"
                [value]="briefName()" (input)="onBriefName($event)" [attr.aria-invalid]="briefNameInvalid()"
                aria-describedby="logo-brief-error" [disabled]="briefSaving() || starting()" />
            </div>
            <div class="grid gap-1.5">
              <label uiLabel for="logo-brief-idea" class="text-xs">Logo idea <span class="text-muted-foreground font-normal">(optional)</span></label>
              <textarea uiTextarea id="logo-brief-idea" rows="2" maxlength="300"
                [placeholder]="brief()!.suggested_logo_idea || 'e.g. a simple leaf in a circle'"
                [value]="briefIdea()" (input)="onBriefIdea($event)"
                aria-describedby="logo-brief-error" [disabled]="briefSaving() || starting()"></textarea>
            </div>
          </div>
          <div class="mt-3 flex flex-wrap items-center gap-3">
            <button uiButton size="sm" variant="outline" type="submit" [disabled]="!briefDirty() || briefSaving() || starting()">
              @if (briefSaving()) {
                <lucide-icon [img]="icons.Loader2" class="w-4 h-4 animate-spin" /> Saving…
              } @else {
                Save
              }
            </button>
            <p id="logo-brief-error" class="text-xs" aria-live="polite"
              [class]="briefError() ? 'text-red-400' : 'text-muted-foreground'">
              {{ briefError() || (briefDirty() ? 'Unsaved changes are saved when you generate.' : '') }}
            </p>
          </div>
        </form>
      }

      @if (confirming(); as cost) {
        <div class="mt-4 flex flex-col sm:flex-row sm:items-center gap-3 p-3 rounded-lg border border-yellow-400/30 bg-yellow-400/5 text-sm" role="alert">
          <p class="flex-1">{{ heroEnabled() ? 'Generate 3 more of each' : 'Generate 3 more logos' }} for <b>{{ cost }} credits</b>? You're only charged if new images are created.</p>
          <div class="flex gap-2">
            <button uiButton size="sm" type="button" (click)="start()">Generate for {{ cost }} credits</button>
            <button uiButton size="sm" variant="ghost" type="button" (click)="confirming.set(null)">Cancel</button>
          </div>
        </div>
      }

      @if (startError(); as err) {
        @if (err.kind === 'credits') {
          <div class="mt-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3 rounded-lg border border-yellow-400/30 bg-yellow-400/5 text-yellow-300 text-sm" role="alert">
            <p>More images need <b>{{ err.detail.required }} credits</b>; you have {{ err.detail.balance }}.</p>
            <a uiButton size="sm" routerLink="/pricing" class="rounded-lg">Buy credits</a>
          </div>
        } @else {
          <div class="mt-4 p-3 rounded-lg bg-destructive/10 text-destructive text-sm" role="alert">{{ err.text }}</div>
        }
      }

      <div aria-live="polite">
        @if (data()?.run_active) {
          <p class="mt-4 flex items-center gap-2 text-sm text-primary">
            <lucide-icon [img]="icons.Loader2" class="w-4 h-4 animate-spin" /> {{ heroEnabled() ? 'Creating your logo and hero images…' : 'Creating your logos…' }}
          </p>
        } @else if (latestFailure(); as message) {
          <p class="mt-4 text-sm text-yellow-300">{{ message }}</p>
        }
        @if (reconnecting()) {
          <p class="mt-2 text-xs text-muted-foreground">Reconnecting…</p>
        }
      </div>

      @if (loadError()) {
        <p class="mt-4 text-sm text-muted-foreground" role="alert">{{ loadError() }}</p>
      }

      @if (sectionsApplied()) {
        <p class="mt-4 text-xs text-muted-foreground">Section images were placed automatically.</p>
      }

      @if (hasResults()) {
        @for (row of visibleRoles(); track row.role) {
          <div class="mt-4">
            <p class="text-xs font-semibold uppercase tracking-wide text-muted-foreground mb-2">{{ row.label }}</p>
            <div class="flex flex-wrap gap-2">
              <button
                type="button"
                class="relative w-20 h-20 sm:w-24 sm:h-24 rounded-lg border-2 flex flex-col items-center justify-center gap-1 text-xs bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
                [class]="isSelected(row.role, null) ? 'border-primary' : 'border-border/40 hover:border-primary/50'"
                [attr.aria-pressed]="isSelected(row.role, null)"
                [attr.aria-label]="row.label + ': use the original'"
                [disabled]="selecting() !== null"
                (appInView)="onOriginalInView(row.role)"
                (click)="select(row.role, null)"
              >
                @if (originalThumbs()[row.role]; as src) {
                  <img [src]="src" alt="" class="absolute inset-0 w-full h-full rounded-md" [class]="row.role === 'logo' ? 'object-contain p-1 bg-white' : 'object-cover'" />
                  <span class="absolute inset-x-0 bottom-0 rounded-b-md bg-background/80 py-0.5 text-[10px] text-center">Original</span>
                } @else {
                  <lucide-icon [img]="icons.ImageIcon" class="w-5 h-5 text-muted-foreground" />
                  Original
                }
                @if (selecting() === key(row.role, null)) {
                  <lucide-icon [img]="icons.Loader2" class="absolute top-1 right-1 w-4 h-4 animate-spin text-primary" />
                } @else if (isSelected(row.role, null)) {
                  <lucide-icon [img]="icons.Check" class="absolute top-1 right-1 w-4 h-4 text-primary" />
                }
              </button>
              @for (c of candidatesFor(row.role); track c.candidate_id; let i = $index) {
                <button
                  type="button"
                  class="relative w-20 h-20 sm:w-24 sm:h-24 rounded-lg border-2 overflow-hidden bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
                  [class]="isSelected(row.role, c.candidate_id) ? 'border-primary' : 'border-border/40 hover:border-primary/50'"
                  [attr.aria-pressed]="isSelected(row.role, c.candidate_id)"
                  [attr.aria-label]="row.label + ' option ' + (i + 1)"
                  [disabled]="selecting() !== null"
                  (appInView)="loadThumb(c)"
                  (click)="select(row.role, c.candidate_id)"
                >
                  @if (thumbs()[c.candidate_id]; as src) {
                    <img [src]="src" alt="" loading="lazy" class="w-full h-full" [class]="row.role === 'logo' ? 'object-contain p-1 bg-white' : 'object-cover'" />
                  } @else {
                    <lucide-icon [img]="icons.Loader2" class="w-4 h-4 animate-spin text-muted-foreground" />
                  }
                  @if (selecting() === key(row.role, c.candidate_id)) {
                    <lucide-icon [img]="icons.Loader2" class="absolute top-1 right-1 w-4 h-4 animate-spin text-primary" />
                  } @else if (isSelected(row.role, c.candidate_id)) {
                    <lucide-icon [img]="icons.Check" class="absolute top-1 right-1 w-4 h-4 rounded-full bg-primary text-primary-foreground" />
                  }
                </button>
              }
            </div>
            @if (selectError()[row.role]; as message) {
              <p class="mt-2 text-xs text-red-400" role="alert">{{ message }}</p>
            }
            @if (row.role === 'logo' && data()?.logo_display; as ld) {
              <div class="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs">
                <div class="flex items-center gap-2">
                  <button
                    type="button"
                    role="switch"
                    id="logo-show-name"
                    class="relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border border-border/40 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
                    [class]="showName() ? 'bg-primary' : 'bg-muted'"
                    [attr.aria-checked]="showName()"
                    aria-labelledby="logo-show-name-label"
                    [disabled]="displayBusy()"
                    (click)="setDisplay(!showName(), ld.theme)"
                  >
                    <span class="inline-block h-4 w-4 rounded-full bg-background shadow transition-transform"
                      [class]="showName() ? 'translate-x-4' : 'translate-x-0.5'"></span>
                  </button>
                  <span id="logo-show-name-label">Show name in logo</span>
                  @if (ld.show_name === null || ld.show_name === undefined) {
                    <span class="px-1.5 py-0.5 rounded-full border border-border/40 text-[10px] text-muted-foreground">Default</span>
                  } @else {
                    <button type="button" class="text-[11px] underline text-muted-foreground hover:text-foreground disabled:opacity-60"
                      [disabled]="displayBusy()" (click)="setDisplay(null, ld.theme)">Use default</button>
                  }
                </div>
                <div class="flex items-center gap-2" role="group" aria-label="Logo colours">
                  <span class="text-muted-foreground">Colours</span>
                  <div class="inline-flex rounded-lg border border-border/40 p-0.5">
                    @for (t of themes; track t.value) {
                      <button type="button"
                        class="px-2.5 py-1 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
                        [class]="ld.theme === t.value ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'"
                        [attr.aria-pressed]="ld.theme === t.value"
                        [disabled]="displayBusy()"
                        (click)="setDisplay(ld.show_name ?? null, t.value)"
                      >{{ t.value === 'auto' && ld.theme === 'auto' ? 'Auto (' + ld.theme_resolved + ')' : t.label }}</button>
                    }
                  </div>
                </div>
                @if (displaySaving()) {
                  <lucide-icon [img]="icons.Loader2" class="w-4 h-4 animate-spin text-primary" aria-hidden="true" />
                }
              </div>
              <p class="mt-1 text-xs text-red-400" aria-live="polite">{{ displayError() }}</p>
              @if (kind() !== 'new' && !isSelected('logo', null)) {
                <p class="mt-2 text-xs text-muted-foreground">
                  Your ZIP's <code>brand/</code> folder has the logo files and favicons. Move the favicon and icon files to your site's root folder so the paths in <code>brand/head-snippet.html</code> work.
                </p>
              }
            }
          </div>
        }
        <p class="mt-4 text-xs text-muted-foreground">AI-generated images may resemble existing designs. Check before using commercially.</p>
      }
    </div>
  `,
})
export class BrandImagesPanelComponent implements OnDestroy {
  readonly projectId = input.required<string>();
  readonly tier = input.required<string>();
  /** Project kind; only used for the redesign ZIP's favicon note. */
  readonly kind = input<ProjectKind | null | undefined>(null);
  /** The tier's pages changed (a switch, or a finished run that placed
   * section images): carries the preview's `v` token. */
  readonly previewChanged = output<{ tier: string; v: number }>();

  protected readonly icons = { Check, ImageIcon, Loader2, Sparkles };
  protected readonly themes = LOGO_THEMES;
  readonly data = signal<BrandImagesResponse | null>(null);

  /** Logo brief (FR-P2-56): per project; null until loaded (or when it
   * couldn't be loaded -- the card then stays hidden and runs use the
   * server-side brief as before). */
  readonly brief = signal<LogoBriefResponse | null>(null);
  readonly briefName = signal('');
  readonly briefIdea = signal('');
  readonly briefSaving = signal(false);
  readonly briefError = signal('');
  readonly briefNameInvalid = computed(() => {
    const name = this.briefName().trim();
    return name.length === 0 || name.length > BRAND_NAME_MAX;
  });
  /** The form differs from what the server has. */
  readonly briefDirty = computed(() => {
    const b = this.brief();
    if (!b) {
      return false;
    }
    return this.briefName().trim() !== b.brand_name || (this.briefIdea().trim() || null) !== (b.logo_idea ?? null);
  });

  /** "Show name in logo" / Auto-Light-Dark change in flight. */
  readonly displaySaving = signal(false);
  readonly displayError = signal('');
  readonly showName = computed(() => {
    const ld = this.data()?.logo_display;
    return ld ? (ld.show_name ?? ld.show_name_default) : false;
  });
  readonly displayBusy = computed(() => this.displaySaving() || this.selecting() !== null || !!this.data()?.run_active);

  /** FR-P2-59: false while the admin has hero generation off (missing = on). */
  readonly heroEnabled = computed(() => this.data()?.hero_enabled !== false);
  /** The Hero row is hidden while the hero is off, unless earlier runs left
   * hero options or a hero is applied (so it can still be switched back). */
  readonly visibleRoles = computed(() => {
    if (this.heroEnabled()) {
      return ROLES;
    }
    const keepHero = this.candidatesFor('hero').length > 0 || !this.isSelected('hero', null);
    return keepHero ? ROLES : ROLES.filter((r) => r.role !== 'hero');
  });
  readonly startLabel = computed(() => {
    if (this.hasResults()) {
      return this.heroEnabled() ? 'Generate 3 more' : 'Generate 3 more logos';
    }
    return this.heroEnabled() ? 'Generate logo & hero' : 'Generate logo';
  });
  readonly loadError = signal('');
  /** A poll failed and is being retried. */
  readonly reconnecting = signal(false);
  readonly starting = signal(false);
  /** The paid run's price while its inline confirm is shown. */
  readonly confirming = signal<number | null>(null);
  readonly startError = signal<StartError | null>(null);
  /** `role:candidate` of the click in flight. */
  readonly selecting = signal<string | null>(null);
  readonly selectError = signal<Record<string, string>>({});
  /** candidate_id -> object URL. */
  readonly thumbs = signal<Record<string, string>>({});
  /** role -> object URL of the tier's Original image. */
  readonly originalThumbs = signal<Record<string, string>>({});

  /** New sites: a run placed section images into the pages (T9.3a). */
  readonly sectionsApplied = computed(() => (this.data()?.runs ?? []).some((run) => run.sections_applied === true));

  readonly hasResults = computed(() =>
    (this.data()?.runs ?? []).some((run) => run.candidates.some((c) => this.isPickable(c))),
  );

  /** Friendly line for the newest run when it didn't produce what was asked. */
  readonly latestFailure = computed(() => {
    const run = this.data()?.runs[0];
    if (!run || this.data()?.run_active) {
      return '';
    }
    const roles = ROLES.map((r) => run.roles[r.role]);
    if (run.status === 'failed') {
      if (roles.includes('refused')) {
        return "We couldn't generate this. Try a different description or upload your own.";
      }
      return run.charged_credits > 0
        ? "We couldn't generate images this time."
        : "We couldn't generate images this time. You weren't charged.";
    }
    const missing = ROLES.filter((r) => run.roles[r.role] && run.roles[r.role] !== 'succeeded');
    return missing.length === 1 ? `We couldn't create a new ${missing[0].role} this time.` : '';
  });

  private pollSubscription?: Subscription;
  /** The start / select request in flight (cancelled on reset). */
  private startSubscription?: Subscription;
  private selectSubscription?: Subscription;
  private briefSubscription?: Subscription;
  private displaySubscription?: Subscription;
  private thumbSubscriptions: Subscription[] = [];
  private requestedThumbs = new Set<string>();
  /** Roles whose Original button has scrolled into view / been requested. */
  private originalInView = new Set<BrandImageRole>();
  private requestedOriginals = new Set<BrandImageRole>();
  private wasActive = false;

  constructor(
    private readonly api: RedoWebsApiService,
    private readonly wallet: WalletService,
  ) {
    // A tier switch reuses this component: start over for the new tier.
    effect(() => {
      const projectId = this.projectId();
      const tier = this.tier();
      untracked(() => {
        this.reset();
        this.poll(projectId, tier);
        this.loadBrief(projectId);
      });
    });
  }

  ngOnDestroy(): void {
    this.reset();
  }

  key(role: BrandImageRole, candidateId: string | null): string {
    return `${role}:${candidateId ?? 'original'}`;
  }

  candidatesFor(role: BrandImageRole): BrandImageCandidate[] {
    return (this.data()?.runs ?? []).flatMap((run) => run.candidates.filter((c) => c.role === role && this.isPickable(c)));
  }

  isSelected(role: BrandImageRole, candidateId: string | null): boolean {
    const selection = this.data()?.selections.find((s) => s.role === role);
    return (selection?.candidate_id ?? null) === candidateId;
  }

  onStartClick(): void {
    const d = this.data();
    if (!d) {
      return;
    }
    this.startError.set(null);
    if (this.brief() && this.briefDirty() && !this.briefValid()) {
      return;
    }
    if (!d.next_run_included && d.next_run_credits > 0) {
      this.confirming.set(d.next_run_credits);
      return;
    }
    this.start();
  }

  start(): void {
    this.confirming.set(null);
    if (this.starting()) {
      return;
    }
    if (this.brief() && this.briefDirty() && !this.briefValid()) {
      return;
    }
    this.starting.set(true);
    this.startError.set(null);
    const projectId = this.projectId();
    const tier = this.tier();
    // The run reads the saved brief: save unsaved edits first.
    let briefPhase = true;
    const run$ = this.saveBriefIfDirty(projectId).pipe(
      switchMap(() => {
        briefPhase = false;
        return this.api.startBrandImageRun(projectId, tier);
      }),
    );
    this.startSubscription = run$.subscribe({
      next: () => {
        this.starting.set(false);
        this.poll(projectId, tier);
      },
      error: (err: HttpErrorResponse) => {
        this.starting.set(false);
        if (briefPhase) {
          this.onBriefError(err);
          return;
        }
        const detail = err.error?.detail;
        if (err.status === 402 && detail && typeof detail === 'object') {
          const short = detail as InsufficientCreditsDetail;
          this.wallet.set(short.balance);
          this.startError.set({ kind: 'credits', detail: short });
        } else if (err.status === 409) {
          // Already running (another tab, or a double click): follow it.
          this.poll(projectId, tier);
        } else if (err.status === 403) {
          this.startError.set({ kind: 'message', text: 'Buy this design first to generate images for it.' });
        } else if (err.status === 429) {
          this.startError.set({ kind: 'message', text: RATE_LIMITED_MESSAGE });
        } else {
          this.startError.set({ kind: 'message', text: 'Something went wrong — please try again.' });
        }
      },
    });
  }

  select(role: BrandImageRole, candidateId: string | null): void {
    if (this.selecting() !== null || this.isSelected(role, candidateId)) {
      return;
    }
    this.selecting.set(this.key(role, candidateId));
    this.selectError.set({ ...this.selectError(), [role]: '' });
    const before = this.data()?.v;
    this.selectSubscription = this.api.selectBrandImage(this.projectId(), this.tier(), role, candidateId).subscribe({
      next: (res) => {
        this.selecting.set(null);
        this.data.set(res);
        if (res.v !== before) {
          this.previewChanged.emit({ tier: res.tier, v: res.v });
        }
      },
      error: (err: HttpErrorResponse) => {
        this.selecting.set(null);
        const message =
          err.status === 409
            ? 'A build of this design is running. Try again when Generate all pages / SEO finishes.'
            : err.status === 404
              ? 'That image is no longer available.'
              : err.status === 429
                ? RATE_LIMITED_MESSAGE
                : "Couldn't switch the image — please try again.";
        this.selectError.set({ ...this.selectError(), [role]: message });
      },
    });
  }

  onBriefName(event: Event): void {
    this.briefName.set((event.target as HTMLInputElement).value);
    this.briefError.set('');
  }

  onBriefIdea(event: Event): void {
    this.briefIdea.set((event.target as HTMLTextAreaElement).value);
    this.briefError.set('');
  }

  /** Client-side caps (the server checks them again on the cleaned text). */
  briefValid(): boolean {
    const name = this.briefName().trim();
    if (!name) {
      this.briefError.set('Enter your brand name.');
      return false;
    }
    if (name.length > BRAND_NAME_MAX) {
      this.briefError.set(`The brand name can be at most ${BRAND_NAME_MAX} characters.`);
      return false;
    }
    if (this.briefIdea().trim().length > LOGO_IDEA_MAX) {
      this.briefError.set(`The logo idea can be at most ${LOGO_IDEA_MAX} characters.`);
      return false;
    }
    return true;
  }

  saveBrief(): void {
    if (!this.briefDirty() || this.briefSaving() || this.starting() || !this.briefValid()) {
      return;
    }
    this.briefSubscription?.unsubscribe();
    this.briefSubscription = this.saveBriefIfDirty(this.projectId()).subscribe({
      error: (err: HttpErrorResponse) => this.onBriefError(err),
    });
  }

  /** PUT the brief when the form has unsaved edits; emits once either way. */
  private saveBriefIfDirty(projectId: string): Observable<void> {
    if (!this.brief() || !this.briefDirty()) {
      return of(undefined);
    }
    this.briefSaving.set(true);
    this.briefError.set('');
    const idea = this.briefIdea().trim();
    return this.api.saveLogoBrief(projectId, { brand_name: this.briefName().trim(), logo_idea: idea || null }).pipe(
      map((res) => {
        this.briefSaving.set(false);
        this.applyBrief(res);
      }),
    );
  }

  private onBriefError(err: HttpErrorResponse): void {
    this.briefSaving.set(false);
    if (err.status === 422) {
      this.briefError.set(validationMessage(err) || 'Check the brand name and logo idea.');
    } else if (err.status === 429) {
      this.briefError.set(RATE_LIMITED_MESSAGE);
    } else {
      this.briefError.set("Couldn't save the logo brief — please try again.");
    }
  }

  private applyBrief(res: LogoBriefResponse): void {
    this.brief.set(res);
    this.briefName.set(res.brand_name);
    this.briefIdea.set(res.logo_idea ?? '');
  }

  /** Loads the brief once per project. A failure (e.g. an older backend)
   * just leaves the card hidden. */
  private loadBrief(projectId: string): void {
    this.briefSubscription?.unsubscribe();
    this.briefSubscription = this.api.getLogoBrief(projectId).subscribe({
      next: (res) => this.applyBrief(res),
      error: () => this.brief.set(null),
    });
  }

  /** "Show name in logo" (null = default) / Auto-Light-Dark: re-applies the
   * logo on the server, then reloads the preview with the new `v`. */
  setDisplay(showName: boolean | null, theme: LogoTheme): void {
    const d = this.data();
    if (!d || this.displayBusy()) {
      return;
    }
    const ld = d.logo_display;
    if (ld && (ld.show_name ?? null) === showName && ld.theme === theme) {
      return;
    }
    this.displaySaving.set(true);
    this.displayError.set('');
    const before = d.v;
    this.displaySubscription = this.api
      .setLogoDisplay(this.projectId(), this.tier(), { show_name: showName, theme })
      .subscribe({
        next: (res) => {
          this.displaySaving.set(false);
          this.data.set(res);
          if (res.v !== before) {
            this.previewChanged.emit({ tier: res.tier, v: res.v });
          }
        },
        error: (err: HttpErrorResponse) => {
          this.displaySaving.set(false);
          this.displayError.set(
            err.status === 409
              ? 'A build is running, try again when it finishes.'
              : err.status === 429
                ? RATE_LIMITED_MESSAGE
                : "Couldn't change the logo — please try again.",
          );
        },
      });
  }

  loadThumb(candidate: BrandImageCandidate): void {
    const id = candidate.candidate_id;
    if (this.requestedThumbs.has(id)) {
      return;
    }
    this.requestedThumbs.add(id);
    this.thumbSubscriptions.push(
      this.api.getBrandImageBlob(this.projectId(), this.tier(), id).subscribe({
        next: (blob) => {
          const previous = this.thumbs()[id];
          if (previous) {
            URL.revokeObjectURL(previous);
          }
          this.thumbs.set({ ...this.thumbs(), [id]: URL.createObjectURL(blob) });
        },
        error: () => this.requestedThumbs.delete(id),
      }),
    );
  }

  onOriginalInView(role: BrandImageRole): void {
    this.originalInView.add(role);
    this.loadOriginal(role);
  }

  /** Fetches the Original thumbnail once it's in view and there is one
   * (`original_image_url`); not while a run is active, to spare the server
   * the lookup on every poll. The icon stays as the fallback. */
  private loadOriginal(role: BrandImageRole): void {
    const d = this.data();
    if (!d || d.run_active || !this.originalInView.has(role) || this.requestedOriginals.has(role)) {
      return;
    }
    if (!d.selections.find((s) => s.role === role)?.original_image_url) {
      return;
    }
    this.requestedOriginals.add(role);
    this.thumbSubscriptions.push(
      this.api.getBrandOriginalBlob(this.projectId(), this.tier(), role).subscribe({
        next: (blob) => {
          const previous = this.originalThumbs()[role];
          if (previous) {
            URL.revokeObjectURL(previous);
          }
          this.originalThumbs.set({ ...this.originalThumbs(), [role]: URL.createObjectURL(blob) });
        },
        error: () => this.requestedOriginals.delete(role),
      }),
    );
  }

  /** GET until the run is no longer active (once when nothing runs).
   * Transient failures (offline, 5xx, 429) are retried with a short
   * backoff while "Reconnecting…" shows; it gives up after
   * MAX_POLL_RETRIES failures in a row, or at once on any other error. */
  private poll(projectId: string, tier: string): void {
    this.pollSubscription?.unsubscribe();
    this.pollSubscription = timer(0, POLL_INTERVAL_MS)
      .pipe(
        switchMap(() => this.api.getBrandImages(projectId, tier)),
        takeWhile((res) => res.run_active, true),
        retry({
          count: MAX_POLL_RETRIES,
          resetOnSuccess: true,
          delay: (err: HttpErrorResponse, attempt) => {
            if (!isTransient(err)) {
              return throwError(() => err);
            }
            this.reconnecting.set(true);
            return timer(Math.min(1000 * 2 ** (attempt - 1), 8000));
          },
        }),
      )
      .subscribe({
        next: (res) => this.apply(res),
        error: () => this.giveUpPolling(),
      });
  }

  private giveUpPolling(): void {
    this.reconnecting.set(false);
    this.loadError.set("Couldn't load your images — refresh the page to try again.");
    const d = this.data();
    if (d?.run_active) {
      this.data.set({ ...d, run_active: false });
    }
    if (this.wasActive) {
      this.wasActive = false;
      this.wallet.refresh();
    }
  }

  private apply(res: BrandImagesResponse): void {
    this.reconnecting.set(false);
    this.loadError.set('');
    this.data.set(res);
    if (res.run_active) {
      this.wasActive = true;
      return;
    }
    // Originals that came into view while a run was active.
    this.originalInView.forEach((role) => this.loadOriginal(role));
    if (this.wasActive) {
      this.wasActive = false;
      // A paid run is charged when it settles.
      this.wallet.refresh();
      // New sites: section images are placed into the pages automatically.
      if (res.runs[0]?.roles['section'] === 'succeeded') {
        this.previewChanged.emit({ tier: res.tier, v: res.v });
      }
    }
  }

  private isPickable(candidate: BrandImageCandidate): boolean {
    return candidate.passed && !!candidate.image_url && (candidate.role === 'logo' || candidate.role === 'hero');
  }

  private reset(): void {
    this.pollSubscription?.unsubscribe();
    this.startSubscription?.unsubscribe();
    this.selectSubscription?.unsubscribe();
    this.briefSubscription?.unsubscribe();
    this.displaySubscription?.unsubscribe();
    this.starting.set(false);
    this.brief.set(null);
    this.briefName.set('');
    this.briefIdea.set('');
    this.briefSaving.set(false);
    this.briefError.set('');
    this.displaySaving.set(false);
    this.displayError.set('');
    this.thumbSubscriptions.forEach((sub) => sub.unsubscribe());
    this.thumbSubscriptions = [];
    for (const url of Object.values(this.thumbs())) {
      URL.revokeObjectURL(url);
    }
    this.thumbs.set({});
    this.requestedThumbs.clear();
    for (const url of Object.values(this.originalThumbs())) {
      URL.revokeObjectURL(url);
    }
    this.originalThumbs.set({});
    this.originalInView.clear();
    this.requestedOriginals.clear();
    this.data.set(null);
    this.loadError.set('');
    this.reconnecting.set(false);
    this.startError.set(null);
    this.confirming.set(null);
    this.selecting.set(null);
    this.selectError.set({});
    this.wasActive = false;
  }
}
