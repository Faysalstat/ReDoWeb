import { DatePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, OnInit, computed, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { ButtonComponent } from '../ui/button/button.component';
import { SpinnerComponent } from '../ui/spinner/spinner.component';
import { AdminApiService } from '../core/admin-api.service';
import {
  AdminCostSettingResponse,
  AdminLogoEngine,
  AdminPhase2NumericKey,
  AdminPhase2SettingsResponse,
  AdminPhase2SettingsUpdateRequest,
} from '../core/admin-api.models';

interface Phase2NumericField {
  key: AdminPhase2NumericKey;
  label: string;
  help: string;
  min: number;
  max: number;
  step: number;
  integer: boolean;
}

/** A failed save's message: the server's 422 `detail` (a string, or
 * pydantic's list of `{loc, msg}`) when there is one, else `fallback`. */
function saveErrorMessage(err: unknown, fallback: string): string {
  if (!(err instanceof HttpErrorResponse) || err.status !== 422) return fallback;
  const detail: unknown = err.error?.detail;
  if (typeof detail === 'string' && detail.trim()) return `${fallback} ${detail}`;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((d) => {
        if (!d || typeof d !== 'object') return '';
        const msg = typeof d.msg === 'string' ? d.msg : '';
        const loc = Array.isArray(d.loc) ? d.loc.filter((p: unknown) => p !== 'body').join('.') : '';
        return loc && msg ? `${loc}: ${msg}` : msg;
      })
      .filter(Boolean);
    if (parts.length) return `${fallback} ${parts.join('; ')}`;
  }
  return fallback;
}

/** Limits match backend/app/schemas/admin/cost_gate_config.py
 * (PHASE2_INT_LIMITS, IMAGE_COST_ESTIMATE_USD_MAX).
 * `image_free_batches_per_day` is left out on purpose: R2 removed free
 * batches, so the setting is unused (the backend still returns it). */
const PHASE2_NUMERIC_FIELDS: Phase2NumericField[] = [
  { key: 'new_site_generation_credits', label: 'New-site generation (credits)', help: 'Charged when a new-site draft is submitted.', min: 0, max: 1000, step: 1, integer: true },
  { key: 'image_regen_credits', label: 'Image regeneration (credits per batch)', help: 'Charged for each paid image batch.', min: 0, max: 1000, step: 1, integer: true },
  { key: 'image_qc_min_score', label: 'Image QC minimum score (1-5)', help: 'Lowest QC score a candidate image needs to pass.', min: 1, max: 5, step: 1, integer: true },
  { key: 'section_image_count', label: 'Section images per new site', help: '0 turns section images off.', min: 0, max: 6, step: 1, integer: true },
  { key: 'draft_expiry_days', label: 'Draft expiry (days)', help: 'Unsubmitted drafts expire after this many days.', min: 1, max: 90, step: 1, integer: true },
  { key: 'image_cost_estimate_usd', label: 'Image cost estimate (USD per image)', help: 'Used by the cost gate estimate only.', min: 0, max: 5, step: 0.01, integer: false },
];

/** The two global settings behind the pre-generation cost-estimate gate
 * (see docs/generation-cost-gate-plan.md): the USD threshold above which
 * tasks_blueprint.py pauses a project for approval, and the USD-per-credit
 * rate used to convert that estimate into a required wallet balance. Both
 * are a single admin-editable float with the same row-present-wins-else-
 * config-default semantics, so one component/template covers both. */
@Component({
  selector: 'app-admin-cost-gate',
  standalone: true,
  imports: [FormsModule, DatePipe, SpinnerComponent, ButtonComponent],
  templateUrl: './admin-cost-gate.component.html',
})
export class AdminCostGateComponent implements OnInit {
  readonly threshold = signal<AdminCostSettingResponse | null>(null);
  readonly usdPerCredit = signal<AdminCostSettingResponse | null>(null);
  readonly thresholdDraft = signal<number | null>(null);
  readonly usdPerCreditDraft = signal<number | null>(null);
  readonly loading = signal(true);
  readonly errorMessage = signal('');
  readonly savedMessage = signal('');
  readonly savingThreshold = signal(false);
  readonly savingRate = signal(false);

  readonly phase2Fields = PHASE2_NUMERIC_FIELDS;
  readonly phase2 = signal<AdminPhase2SettingsResponse | null>(null);
  readonly phase2Drafts = signal<Partial<Record<AdminPhase2NumericKey, number | null>>>({});
  readonly allowPeopleDraft = signal(false);
  readonly heroEnabledDraft = signal(false);
  readonly logoEngineDraft = signal<AdminLogoEngine>('svg');
  readonly savingPhase2 = signal(false);
  /** Shown while either credit price is 0 in the form. */
  readonly freeCreditsWarning = computed(() => {
    const d = this.phase2Drafts();
    const free: string[] = [];
    if (d.image_regen_credits === 0) free.push('image regenerations');
    if (d.new_site_generation_credits === 0) free.push('new-site generation');
    if (!free.length) return '';
    const text = free.join(' and ');
    return `${text[0].toUpperCase()}${text.slice(1)} will be free — real image costs still apply.`;
  });

  constructor(private readonly api: AdminApiService) {}

  ngOnInit(): void {
    this.load();
  }

  saveThreshold(): void {
    const value = this.thresholdDraft();
    if (value === null || value < 0) {
      this.errorMessage.set('Alert threshold must be a non-negative number.');
      return;
    }
    this.errorMessage.set('');
    this.savedMessage.set('');
    this.savingThreshold.set(true);
    this.api.updateCostAlertThreshold({ value }).subscribe({
      next: (res) => {
        this.savingThreshold.set(false);
        this.threshold.set(res);
        this.savedMessage.set('Saved alert threshold.');
      },
      error: (err) => {
        this.savingThreshold.set(false);
        this.errorMessage.set(saveErrorMessage(err, 'Failed to save alert threshold.'));
      },
    });
  }

  saveUsdPerCredit(): void {
    const value = this.usdPerCreditDraft();
    if (value === null || value <= 0) {
      this.errorMessage.set('USD-per-credit rate must be a positive number.');
      return;
    }
    this.errorMessage.set('');
    this.savedMessage.set('');
    this.savingRate.set(true);
    this.api.updateUsdPerCredit({ value }).subscribe({
      next: (res) => {
        this.savingRate.set(false);
        this.usdPerCredit.set(res);
        this.savedMessage.set('Saved USD-per-credit rate.');
      },
      error: (err) => {
        this.savingRate.set(false);
        this.errorMessage.set(saveErrorMessage(err, 'Failed to save USD-per-credit rate.'));
      },
    });
  }

  setPhase2Draft(key: AdminPhase2NumericKey, value: number | null): void {
    this.phase2Drafts.update((d) => ({ ...d, [key]: value }));
  }

  savePhase2(): void {
    const current = this.phase2();
    if (!current) return;
    const drafts = this.phase2Drafts();
    const body: AdminPhase2SettingsUpdateRequest = {};
    for (const f of this.phase2Fields) {
      const value = drafts[f.key];
      if (value === null || value === undefined || !Number.isFinite(value) || value < f.min || value > f.max || (f.integer && !Number.isInteger(value))) {
        this.errorMessage.set(`${f.label} must be ${f.integer ? 'a whole number' : 'a number'} from ${f.min} to ${f.max}.`);
        return;
      }
      if (value !== current[f.key].value) body[f.key] = value;
    }
    if (this.allowPeopleDraft() !== current.allow_people_in_images.value) {
      body.allow_people_in_images = this.allowPeopleDraft();
    }
    // Bool + enum controls: sent only when changed.
    if (current.hero_generation_enabled && this.heroEnabledDraft() !== current.hero_generation_enabled.value) {
      body.hero_generation_enabled = this.heroEnabledDraft();
    }
    if (current.logo_engine && this.logoEngineDraft() !== current.logo_engine.value) {
      body.logo_engine = this.logoEngineDraft();
    }
    this.errorMessage.set('');
    this.savedMessage.set('');
    if (Object.keys(body).length === 0) {
      this.savedMessage.set('No new-site & image settings changed.');
      return;
    }
    this.savingPhase2.set(true);
    this.api.updatePhase2Settings(body).subscribe({
      next: (res) => {
        this.savingPhase2.set(false);
        this.applyPhase2(res);
        this.savedMessage.set('Saved new-site & image settings.');
      },
      error: (err) => {
        this.savingPhase2.set(false);
        this.errorMessage.set(saveErrorMessage(err, 'Failed to save new-site & image settings.'));
      },
    });
  }

  private applyPhase2(res: AdminPhase2SettingsResponse): void {
    this.phase2.set(res);
    const drafts: Partial<Record<AdminPhase2NumericKey, number>> = {};
    for (const f of this.phase2Fields) drafts[f.key] = res[f.key].value;
    this.phase2Drafts.set(drafts);
    this.allowPeopleDraft.set(res.allow_people_in_images.value);
    this.heroEnabledDraft.set(res.hero_generation_enabled?.value ?? false);
    this.logoEngineDraft.set(res.logo_engine?.value ?? 'svg');
  }

  private load(): void {
    this.loading.set(true);
    this.errorMessage.set('');
    this.api.getCostAlertThreshold().subscribe({
      next: (res) => {
        this.threshold.set(res);
        this.thresholdDraft.set(res.value);
        this.loading.set(false);
      },
      error: () => {
        this.errorMessage.set('Failed to load cost-gate settings.');
        this.loading.set(false);
      },
    });
    this.api.getUsdPerCredit().subscribe({
      next: (res) => {
        this.usdPerCredit.set(res);
        this.usdPerCreditDraft.set(res.value);
      },
    });
    this.api.getPhase2Settings().subscribe({
      next: (res) => this.applyPhase2(res),
      error: () => this.errorMessage.set('Failed to load new-site & image settings.'),
    });
  }
}
