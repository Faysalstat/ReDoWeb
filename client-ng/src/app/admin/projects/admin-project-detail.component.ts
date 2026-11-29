import { DatePipe, JsonPipe } from '@angular/common';
import { Component, OnDestroy, OnInit, signal } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { Subscription } from 'rxjs';

import { FormsModule } from '@angular/forms';

import { BadgeComponent, BadgeVariant } from '../ui/badge/badge.component';
import { ButtonComponent } from '../ui/button/button.component';
import { SpinnerComponent } from '../ui/spinner/spinner.component';
import { AdminApiService } from '../core/admin-api.service';
import {
  AdminImageCandidate,
  AdminProjectDetailResponse,
  AdminProjectImagesResponse,
} from '../core/admin-api.models';

const IMAGE_PURPOSE_LABELS: Record<string, string> = {
  image_generation: 'Generation',
  image_qc: 'Quality check',
  image_moderation: 'Moderation',
};

const STATUS_BADGE_VARIANT: Record<string, BadgeVariant> = {
  succeeded: 'success',
  ready: 'success',
  failed: 'danger',
  rejected: 'danger',
  running: 'warning',
  generating: 'warning',
};

/** Per-project generation history -- one card per GenerationJob showing
 * which model(s) it used, which prompt template, token counts, and
 * estimated cost (via admin_analytics_service.get_token_usage_by_job,
 * the authoritative per-job source since current tier/model settings can
 * drift after a past job ran). */
@Component({
  selector: 'app-admin-project-detail',
  standalone: true,
  imports: [RouterLink, DatePipe, JsonPipe, FormsModule, SpinnerComponent, BadgeComponent, ButtonComponent],
  templateUrl: './admin-project-detail.component.html',
  styleUrl: './admin-project-detail.component.css',
})
export class AdminProjectDetailComponent implements OnInit, OnDestroy {
  readonly detail = signal<AdminProjectDetailResponse | null>(null);
  readonly loading = signal(true);
  readonly errorMessage = signal('');

  /** Phase 2 brief + image runs, loaded separately (own endpoint). */
  readonly images = signal<AdminProjectImagesResponse | null>(null);
  readonly imagesError = signal('');
  /** `${tier}/${candidate_id}` -> object URL of the fetched blob. */
  readonly thumbs = signal<Record<string, string>>({});
  private thumbSubscriptions: Subscription[] = [];

  deleteReason = '';
  readonly deleting = signal(false);
  readonly deleteError = signal('');
  readonly deleteResult = signal('');

  constructor(
    private readonly route: ActivatedRoute,
    private readonly api: AdminApiService
  ) {}

  ngOnInit(): void {
    this.load();
    this.loadImages();
  }

  ngOnDestroy(): void {
    this.clearThumbs();
  }

  /** Soft delete: every file on disk goes (purchased designs too, no
   * automatic refund), the project's history stays, and the owner no
   * longer sees it. */
  deleteProject(): void {
    const d = this.detail();
    if (!d || this.deleting()) return;
    const paid = d.paid_tiers.reduce((sum, t) => sum + t.credits, 0);
    const warning =
      d.paid_tiers.length > 0
        ? `\n\nThe owner PAID ${paid} credits for: ${d.paid_tiers.map((t) => t.tier).join(', ')}. ` +
          'Those designs will be deleted too and nothing is refunded automatically — ' +
          "use a credit adjustment on the user's page if you want to refund."
        : '';
    if (
      !confirm(
        `Delete ${d.source_url}?\n\nAll of this project's files are removed and the owner will no longer see it. ` +
          `Its history (jobs, costs, payments) is kept. This cannot be undone.${warning}`
      )
    ) {
      return;
    }
    this.deleting.set(true);
    this.deleteError.set('');
    this.api.deleteProject(d.project_id, this.deleteReason.trim() || null).subscribe({
      next: (res) => {
        this.deleting.set(false);
        this.deleteResult.set(`Deleted — freed ${(res.bytes_freed / 1024 ** 2).toFixed(1)} MB.`);
        this.load();
      },
      error: (err) => {
        this.deleting.set(false);
        this.deleteError.set(err?.error?.detail || 'Failed to delete project.');
      },
    });
  }

  private load(): void {
    const projectId = this.route.snapshot.paramMap.get('id') ?? '';
    this.loading.set(true);
    this.api.getProjectDetail(projectId).subscribe({
      next: (res) => {
        this.detail.set(res);
        this.loading.set(false);
      },
      error: () => {
        this.errorMessage.set('Failed to load project.');
        this.loading.set(false);
      },
    });
  }

  private loadImages(): void {
    const projectId = this.route.snapshot.paramMap.get('id') ?? '';
    this.clearThumbs();
    this.imagesError.set('');
    this.api.getProjectImages(projectId).subscribe({
      next: (res) => {
        this.images.set(res);
        for (const tier of res.tiers) {
          for (const run of tier.runs) {
            for (const c of run.candidates) {
              if (c.image_url) this.loadThumb(projectId, tier.tier, c);
            }
          }
        }
      },
      error: () => this.imagesError.set('Failed to load the brief and image runs.'),
    });
  }

  private loadThumb(projectId: string, tier: string, candidate: AdminImageCandidate): void {
    const key = `${tier}/${candidate.candidate_id}`;
    this.thumbSubscriptions.push(
      this.api.getProjectImageBlob(projectId, tier, candidate.candidate_id).subscribe({
        next: (blob) => this.thumbs.set({ ...this.thumbs(), [key]: URL.createObjectURL(blob) }),
        error: () => undefined,
      })
    );
  }

  private clearThumbs(): void {
    this.thumbSubscriptions.forEach((sub) => sub.unsubscribe());
    this.thumbSubscriptions = [];
    for (const url of Object.values(this.thumbs())) {
      URL.revokeObjectURL(url);
    }
    this.thumbs.set({});
  }

  thumb(tier: string, candidate: AdminImageCandidate): string | null {
    return this.thumbs()[`${tier}/${candidate.candidate_id}`] ?? null;
  }

  /** The brief's answers as label/value rows; nested values as compact JSON. */
  briefEntries(answers: Record<string, unknown>): { key: string; value: string }[] {
    return Object.entries(answers)
      .filter(([, v]) => v !== null && v !== undefined && v !== '')
      .map(([key, v]) => ({ key, value: typeof v === 'string' ? v : JSON.stringify(v) }));
  }

  /** "QC 4/5" plus any failed checks, from the stored QC record. */
  qcSummary(candidate: AdminImageCandidate): string {
    const qc = candidate.qc ?? {};
    const score = typeof qc['score_1_5'] === 'number' ? `${qc['score_1_5']}/5` : '—';
    const flags = Object.entries(qc)
      .filter(([k, v]) => k !== 'score_1_5' && k !== 'checked' && typeof v === 'boolean')
      .filter(([k, v]) => (k === 'matches_brief' || k === 'background_is_plain' ? v === false : v === true))
      .map(([k]) => k);
    return `QC ${score}${flags.length ? ' · ' + flags.join(', ') : ''}`;
  }

  objectEntries(record: Record<string, string>): { key: string; value: string }[] {
    return Object.entries(record).map(([key, value]) => ({ key, value }));
  }

  imagePurposeLabel(purpose: string): string {
    return IMAGE_PURPOSE_LABELS[purpose] ?? purpose;
  }

  statusBadgeVariant(status: string): BadgeVariant {
    return STATUS_BADGE_VARIANT[status] ?? 'muted';
  }

  formatUsd(value: number): string {
    return `$${value.toFixed(4)}`;
  }
}
