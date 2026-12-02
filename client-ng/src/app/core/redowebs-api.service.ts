import { HttpClient } from '@angular/common/http';
import { Injectable } from '@angular/core';
import { Observable } from 'rxjs';

import { API_BASE_URL } from './api-config';
import {
  BillingConfigResponse,
  BlueprintResponse,
  BrandImageRole,
  BrandImageRunStartResponse,
  BrandImagesResponse,
  CaptureResponse,
  CreateOrderResponse,
  CreditPackListResponse,
  CrawlResponse,
  ActionStartResponse,
  DraftImageRole,
  DraftKind,
  DraftResponse,
  GenerationApprovalResponse,
  GenerationResponse,
  IndustriesResponse,
  LogoBriefRequest,
  LogoBriefResponse,
  LogoDisplayRequest,
  NewSiteAnswers,
  ProjectListItem,
  ProjectStatusResponse,
  ProjectSubmitResponse,
  PublicTierListResponse,
  PublicTrustedCompanyListResponse,
  PurchaseHistoryResponse,
  PurchaseResponse,
  TierRetryResponse,
  WalletResponse,
} from './redowebs-api.models';

@Injectable({ providedIn: 'root' })
export class RedoWebsApiService {
  constructor(private readonly http: HttpClient) {}

  /** @deprecated superseded by submitProject() -- kept for backend debugging only. */
  crawl(url: string, tosAccepted: boolean): Observable<CrawlResponse> {
    return this.http.post<CrawlResponse>(`${API_BASE_URL}/api/v1/crawl`, {
      url,
      tos_accepted: tosAccepted,
    });
  }

  /** @deprecated superseded by submitProject() -- kept for backend debugging only. */
  extractBlueprint(projectId: string): Observable<BlueprintResponse> {
    return this.http.post<BlueprintResponse>(
      `${API_BASE_URL}/api/v1/projects/${projectId}/blueprint`,
      {}
    );
  }

  /** @deprecated superseded by submitProject() -- kept for backend debugging only. */
  generate(projectId: string, tier: string): Observable<GenerationResponse> {
    return this.http.post<GenerationResponse>(
      `${API_BASE_URL}/api/v1/projects/${projectId}/generate?tier=${tier}`,
      {}
    );
  }

  /** Kicks off the full crawl -> blueprint -> generate Celery chain and
   * returns immediately with a project id to poll. */
  submitProject(url: string, tosAccepted: boolean): Observable<ProjectSubmitResponse> {
    return this.http.post<ProjectSubmitResponse>(`${API_BASE_URL}/api/v1/projects`, {
      url,
      tos_accepted: tosAccepted,
    });
  }

  /** submitProject() plus the logo / hero image from the home page's
   * pop-up (multipart). Without `later` both files are required; with it,
   * each is optional and the crawled site's image fills the gap. */
  submitProjectWithAssets(
    url: string,
    tosAccepted: boolean,
    later: boolean,
    logo: File | null,
    hero: File | null,
  ): Observable<ProjectSubmitResponse> {
    const body = new FormData();
    body.append('url', url);
    body.append('tos_accepted', String(tosAccepted));
    body.append('brand_assets_later', String(later));
    if (logo) {
      body.append('logo', logo, logo.name);
    }
    if (hero) {
      body.append('hero', hero, hero.name);
    }
    return this.http.post<ProjectSubmitResponse>(`${API_BASE_URL}/api/v1/projects/with-brand-assets`, body);
  }

  getProjectStatus(projectId: string): Observable<ProjectStatusResponse> {
    return this.http.get<ProjectStatusResponse>(`${API_BASE_URL}/api/v1/projects/${projectId}`);
  }

  /** Re-runs one failed tier against the blueprint already on disk -- no
   * re-crawl and no extra credits. Other tiers' finished output is
   * untouched. */
  retryTier(projectId: string, tier: string): Observable<TierRetryResponse> {
    return this.http.post<TierRetryResponse>(
      `${API_BASE_URL}/api/v1/projects/${projectId}/retry-tier?tier=${encodeURIComponent(tier)}`,
      {}
    );
  }

  /** User's response to the awaiting_cost_approval gate (see
   * docs/generation-cost-gate-plan.md) -- a 200 with approved: false on
   * insufficient balance is a normal outcome, not an error. */
  approveGeneration(projectId: string): Observable<GenerationApprovalResponse> {
    return this.http.post<GenerationApprovalResponse>(
      `${API_BASE_URL}/api/v1/projects/${projectId}/approve-generation`,
      {}
    );
  }

  listProjects(): Observable<ProjectListItem[]> {
    return this.http.get<ProjectListItem[]>(`${API_BASE_URL}/api/v1/projects`);
  }

  getWallet(): Observable<WalletResponse> {
    return this.http.get<WalletResponse>(`${API_BASE_URL}/api/v1/credits/wallet`);
  }

  /** Buys a tier's design (charges its credit cost once per project+tier;
   * buying again is free). Unlocks Download, Generate all pages and, on
   * Pro/Premium, Run SEO. Starts nothing by itself. */
  purchaseTier(projectId: string, tier: string): Observable<PurchaseResponse> {
    return this.http.post<PurchaseResponse>(
      `${API_BASE_URL}/api/v1/projects/${projectId}/purchase?tier=${encodeURIComponent(tier)}`,
      {}
    );
  }

  /** "Generate all pages" -- builds the rest of a multi-page site in the
   * preview's design. Purchase required; once per purchase. */
  startFullSite(projectId: string, tier: string): Observable<ActionStartResponse> {
    return this.http.post<ActionStartResponse>(
      `${API_BASE_URL}/api/v1/projects/${projectId}/full-site?tier=${encodeURIComponent(tier)}`,
      {}
    );
  }

  /** "Run SEO agent" (Pro/Premium) -- on a multi-page site only after all
   * pages are generated. Purchase required; once per purchase. */
  startSeo(projectId: string, tier: string): Observable<ActionStartResponse> {
    return this.http.post<ActionStartResponse>(
      `${API_BASE_URL}/api/v1/projects/${projectId}/seo?tier=${encodeURIComponent(tier)}`,
      {}
    );
  }

  /** The best finished output right now (SEO version, then all pages, then
   * the home-page preview). Purchase required. */
  downloadFile(projectId: string, tier: string): Observable<Blob> {
    return this.http.get(`${API_BASE_URL}/api/v1/projects/${projectId}/download-file?tier=${tier}`, {
      responseType: 'blob',
    });
  }

  /** Public -- enabled tiers with their download credit cost. */
  getTiers(): Observable<PublicTierListResponse> {
    return this.http.get<PublicTierListResponse>(`${API_BASE_URL}/api/v1/tiers`);
  }

  /** Public -- the footer's "Trusted by leading companies" logos, in order. */
  getTrustedCompanies(): Observable<PublicTrustedCompanyListResponse> {
    return this.http.get<PublicTrustedCompanyListResponse>(`${API_BASE_URL}/api/v1/trusted-companies`);
  }

  /** Public -- PayPal client id/env for loading the JS SDK. */
  getBillingConfig(): Observable<BillingConfigResponse> {
    return this.http.get<BillingConfigResponse>(`${API_BASE_URL}/api/v1/billing/config`);
  }

  /** Public -- active credit packs, cheapest-first by admin sort order. */
  getCreditPacks(): Observable<CreditPackListResponse> {
    return this.http.get<CreditPackListResponse>(`${API_BASE_URL}/api/v1/billing/credit-packs`);
  }

  /** Creates the PayPal order for a pack. The price is decided server-side
   * from the pack, never sent from here. */
  createPayPalOrder(packId: string): Observable<CreateOrderResponse> {
    return this.http.post<CreateOrderResponse>(`${API_BASE_URL}/api/v1/billing/paypal/orders`, {
      pack_id: packId,
    });
  }

  /** Called from the PayPal button's onApprove -- captures the payment and
   * credits the wallet (exactly once, even if the webhook also fires). */
  capturePayPalOrder(orderId: string): Observable<CaptureResponse> {
    return this.http.post<CaptureResponse>(
      `${API_BASE_URL}/api/v1/billing/paypal/orders/${encodeURIComponent(orderId)}/capture`,
      {}
    );
  }

  listPurchases(): Observable<PurchaseHistoryResponse> {
    return this.http.get<PurchaseHistoryResponse>(`${API_BASE_URL}/api/v1/billing/purchases`);
  }

  // --- Phase 2: "Design a new website" wizard drafts ---

  /** Returns the user's open draft of this kind, or creates one. An expired
   * draft is reset (its answers start empty again). */
  createOrResumeDraft(kind: DraftKind): Observable<DraftResponse> {
    return this.http.post<DraftResponse>(`${API_BASE_URL}/api/v1/drafts`, { kind });
  }

  /** 404 for another user's draft, 410 once expired (call
   * createOrResumeDraft() again). */
  getDraft(draftId: string): Observable<DraftResponse> {
    return this.http.get<DraftResponse>(`${API_BASE_URL}/api/v1/drafts/${encodeURIComponent(draftId)}`);
  }

  /** Autosave: merges the given answers into the draft (only the keys sent
   * are validated; 422 with field errors). 409 once submitted. */
  saveDraftStep(draftId: string, answers: NewSiteAnswers): Observable<DraftResponse> {
    return this.http.patch<DraftResponse>(`${API_BASE_URL}/api/v1/drafts/${encodeURIComponent(draftId)}`, {
      answers,
    });
  }

  /** The industry list for the wizard's basics step (login required). */
  getIndustries(): Observable<IndustriesResponse> {
    return this.http.get<IndustriesResponse>(`${API_BASE_URL}/api/v1/drafts/industries`);
  }

  /** Selects an image of this draft by candidate id (`upload-{role}` goes
   * back to the user's own upload). */
  selectDraftImage(draftId: string, role: DraftImageRole, candidateId: string): Observable<DraftResponse> {
    return this.http.post<DraftResponse>(`${API_BASE_URL}/api/v1/drafts/${encodeURIComponent(draftId)}/select`, {
      role,
      candidate_id: candidateId,
    });
  }

  /** Uploads a logo or hero (multipart: role, file) and selects it. PNG,
   * JPEG or WEBP only, same size limit as the brand-assets pop-up. */
  uploadDraftImage(draftId: string, role: DraftImageRole, file: File): Observable<DraftResponse> {
    const body = new FormData();
    body.append('role', role);
    body.append('file', file, file.name);
    return this.http.post<DraftResponse>(`${API_BASE_URL}/api/v1/drafts/${encodeURIComponent(draftId)}/upload`, body);
  }

  /** Removes the logo/hero choice ("Create with AI after I buy") and deletes
   * the uploaded file. Idempotent; 409 once submitted, 410 once expired. */
  clearDraftImage(draftId: string, role: DraftImageRole): Observable<DraftResponse> {
    return this.http.delete<DraftResponse>(
      `${API_BASE_URL}/api/v1/drafts/${encodeURIComponent(draftId)}/selection/${encodeURIComponent(role)}`
    );
  }

  /** Owner-only draft image (needs the bearer token, so show it through an
   * object URL rather than a plain <img src>). */
  getDraftImageBlob(draftId: string, candidateId: string): Observable<Blob> {
    return this.http.get(
      `${API_BASE_URL}/api/v1/drafts/${encodeURIComponent(draftId)}/images/${encodeURIComponent(candidateId)}`,
      { responseType: 'blob' }
    );
  }

  /** Submits a finished wizard draft; returns a project id to poll like
   * submitProject(). 422 while answers are missing or without ToS. */
  submitNewSite(draftId: string, tosAccepted: boolean): Observable<ProjectSubmitResponse> {
    return this.http.post<ProjectSubmitResponse>(`${API_BASE_URL}/api/v1/projects/new-site`, {
      draft_id: draftId,
      tos_accepted: tosAccepted,
    });
  }

  // --- Phase 2 R2: post-purchase "Generate logo & hero" (purchased tier only) ---

  /** Starts an image run on a purchased tier: the first run is included,
   * later ones cost credits (402 when the balance is too low, 409 while a
   * run is active, 403 when the tier isn't bought). Empty body. */
  startBrandImageRun(projectId: string, tier: string): Observable<BrandImageRunStartResponse> {
    return this.http.post<BrandImageRunStartResponse>(this.brandImagesUrl(projectId, tier), {});
  }

  /** Runs (newest first) with candidates, the current logo/hero selection,
   * the next run's price and the preview's `v` token. */
  getBrandImages(projectId: string, tier: string): Observable<BrandImagesResponse> {
    return this.http.get<BrandImagesResponse>(this.brandImagesUrl(projectId, tier));
  }

  /** One candidate image (owner only, needs the bearer token) -- show it
   * through an object URL. */
  getBrandImageBlob(projectId: string, tier: string, candidateId: string): Observable<Blob> {
    return this.http.get(`${this.brandImagesUrl(projectId, tier)}/${encodeURIComponent(candidateId)}`, {
      responseType: 'blob',
    });
  }

  /** The tier's Original logo / hero (owner only, needs the bearer token;
   * 404 when there is none) -- show it through an object URL. */
  getBrandOriginalBlob(projectId: string, tier: string, role: BrandImageRole): Observable<Blob> {
    return this.http.get(`${this.brandImagesUrl(projectId, tier)}/original/${encodeURIComponent(role)}`, {
      responseType: 'blob',
    });
  }

  /** Applies a candidate to the tier's pages, or goes back to Original with
   * `null`. Free and repeatable; 409 while a build is still writing. */
  selectBrandImage(
    projectId: string,
    tier: string,
    role: BrandImageRole,
    candidateId: string | null,
  ): Observable<BrandImagesResponse> {
    return this.http.post<BrandImagesResponse>(`${this.brandImagesUrl(projectId, tier)}/select`, {
      role,
      candidate_id: candidateId,
    });
  }

  /** "Show name in logo" (null = smart default) and Auto / Light / Dark;
   * re-applies the current logo and bumps `v`. Free; 409 while a build is
   * still writing. */
  setLogoDisplay(projectId: string, tier: string, body: LogoDisplayRequest): Observable<BrandImagesResponse> {
    return this.http.put<BrandImagesResponse>(`${this.brandImagesUrl(projectId, tier)}/logo-display`, body);
  }

  /** The project's logo brief (saved, or the blueprint pre-fill). 403 when
   * no tier is bought. */
  getLogoBrief(projectId: string): Observable<LogoBriefResponse> {
    return this.http.get<LogoBriefResponse>(this.logoBriefUrl(projectId));
  }

  /** Saves the logo brief (free; 422 on a bad name/idea, 429 when rate-limited). */
  saveLogoBrief(projectId: string, body: LogoBriefRequest): Observable<LogoBriefResponse> {
    return this.http.put<LogoBriefResponse>(this.logoBriefUrl(projectId), body);
  }

  private logoBriefUrl(projectId: string): string {
    return `${API_BASE_URL}/api/v1/projects/${encodeURIComponent(projectId)}/logo-brief`;
  }

  private brandImagesUrl(projectId: string, tier: string): string {
    return `${API_BASE_URL}/api/v1/projects/${encodeURIComponent(projectId)}/tiers/${encodeURIComponent(tier)}/brand-images`;
  }
}
