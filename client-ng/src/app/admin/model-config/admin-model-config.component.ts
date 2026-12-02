import { DatePipe } from '@angular/common';
import { Component, OnInit, computed, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { BadgeComponent } from '../ui/badge/badge.component';
import { ButtonComponent } from '../ui/button/button.component';
import { SpinnerComponent } from '../ui/spinner/spinner.component';
import { AdminApiService } from '../core/admin-api.service';
import {
  AdminLogoModelResponse,
  AdminModelSettingResponse,
  AdminTierModelRow,
  AdminVisionModelResponse,
} from '../core/admin-api.models';

/** Per-tier generation-model override (Tier.generation_model) and the one
 * shared vision/review model (AIModelSetting keyed "vision_model", used by
 * every blueprint_review.py call -- there is no separate model for the
 * text content-review call vs. the vision meta call). Plain free-text
 * inputs, matching the DB's own looseness (no FK/enum to a models list).
 * Phase 2 adds the image model and the image QC model (blank = use the
 * vision model). */
@Component({
  selector: 'app-admin-model-config',
  standalone: true,
  imports: [FormsModule, DatePipe, SpinnerComponent, ButtonComponent, BadgeComponent],
  templateUrl: './admin-model-config.component.html',
})
export class AdminModelConfigComponent implements OnInit {
  readonly tiers = signal<AdminTierModelRow[]>([]);
  readonly visionModel = signal<AdminVisionModelResponse | null>(null);
  readonly tierDrafts = signal<Record<string, string>>({});
  readonly visionDraft = signal('');
  readonly loading = signal(true);
  readonly errorMessage = signal('');
  readonly savingKey = signal<string | null>(null);
  readonly savingVision = signal(false);
  readonly savedMessage = signal('');
  readonly imageModel = signal<AdminModelSettingResponse | null>(null);
  readonly imageQcModel = signal<AdminModelSettingResponse | null>(null);
  readonly imageDraft = signal('');
  readonly imageQcDraft = signal('');
  readonly savingImage = signal(false);
  readonly savingImageQc = signal(false);
  readonly logoModel = signal<AdminLogoModelResponse | null>(null);
  readonly logoDraft = signal('');
  readonly savingLogo = signal(false);
  readonly logoEffective = computed(() =>
    Object.entries(this.logoModel()?.effective_model_by_tier ?? {}).map(([tier, model]) => ({ tier, model })),
  );

  constructor(private readonly api: AdminApiService) {}

  ngOnInit(): void {
    this.load();
  }

  draftFor(key: string): string {
    return this.tierDrafts()[key] ?? '';
  }

  setDraft(key: string, value: string): void {
    this.tierDrafts.update((drafts) => ({ ...drafts, [key]: value }));
  }

  saveTierModel(key: string): void {
    this.savedMessage.set('');
    this.savingKey.set(key);
    const value = this.draftFor(key).trim();
    this.api.updateTierModel(key, { generation_model: value || null }).subscribe({
      next: () => {
        this.savingKey.set(null);
        this.savedMessage.set(`Saved ${key}.`);
        this.load();
      },
      error: () => {
        this.savingKey.set(null);
        this.errorMessage.set(`Failed to save ${key}.`);
      },
    });
  }

  saveVisionModel(): void {
    const value = this.visionDraft().trim();
    if (!value) {
      this.errorMessage.set('Vision model cannot be empty.');
      return;
    }
    this.errorMessage.set('');
    this.savedMessage.set('');
    this.savingVision.set(true);
    this.api.updateVisionModel({ model_name: value }).subscribe({
      next: (res) => {
        this.savingVision.set(false);
        this.visionModel.set(res);
        this.savedMessage.set('Saved vision model.');
      },
      error: () => {
        this.savingVision.set(false);
        this.errorMessage.set('Failed to save vision model.');
      },
    });
  }

  saveImageModel(): void {
    const value = this.imageDraft().trim();
    if (!value) {
      this.errorMessage.set('Image model cannot be empty.');
      return;
    }
    this.errorMessage.set('');
    this.savedMessage.set('');
    this.savingImage.set(true);
    this.api.updateImageModel({ model_name: value }).subscribe({
      next: (res) => {
        this.savingImage.set(false);
        this.imageModel.set(res);
        this.savedMessage.set('Saved image model.');
      },
      error: () => {
        this.savingImage.set(false);
        this.errorMessage.set('Failed to save image model.');
      },
    });
  }

  saveImageQcModel(): void {
    const value = this.imageQcDraft().trim();
    this.errorMessage.set('');
    this.savedMessage.set('');
    this.savingImageQc.set(true);
    this.api.updateImageQcModel({ model_name: value || null }).subscribe({
      next: (res) => {
        this.savingImageQc.set(false);
        this.imageQcModel.set(res);
        this.imageQcDraft.set(res.model_name ?? '');
        this.savedMessage.set(value ? 'Saved image QC model.' : 'Image QC now uses the vision model.');
      },
      error: () => {
        this.savingImageQc.set(false);
        this.errorMessage.set('Failed to save image QC model.');
      },
    });
  }

  saveLogoModel(): void {
    const value = this.logoDraft().trim();
    this.errorMessage.set('');
    this.savedMessage.set('');
    this.savingLogo.set(true);
    this.api.updateLogoModel({ model_name: value || null }).subscribe({
      next: (res) => {
        this.savingLogo.set(false);
        this.logoModel.set(res);
        this.logoDraft.set(res.model_name ?? '');
        this.savedMessage.set(value ? 'Saved logo model.' : "Logos now use each tier's generation model.");
      },
      error: () => {
        this.savingLogo.set(false);
        this.errorMessage.set('Failed to save logo model.');
      },
    });
  }

  private load(): void {
    this.loading.set(true);
    this.errorMessage.set('');
    this.api.listTierModels().subscribe({
      next: (res) => {
        this.tiers.set(res.items);
        const drafts: Record<string, string> = {};
        for (const tier of res.items) {
          drafts[tier.key] = tier.generation_model ?? '';
        }
        this.tierDrafts.set(drafts);
        this.loading.set(false);
      },
      error: () => {
        this.errorMessage.set('Failed to load tier models.');
        this.loading.set(false);
      },
    });
    this.api.getVisionModel().subscribe({
      next: (res) => {
        this.visionModel.set(res);
        this.visionDraft.set(res.model_name ?? '');
      },
    });
    this.api.getImageModel().subscribe({
      next: (res) => {
        this.imageModel.set(res);
        this.imageDraft.set(res.model_name ?? '');
      },
    });
    this.api.getImageQcModel().subscribe({
      next: (res) => {
        this.imageQcModel.set(res);
        this.imageQcDraft.set(res.model_name ?? '');
      },
    });
    this.api.getLogoModel().subscribe({
      next: (res) => {
        this.logoModel.set(res);
        this.logoDraft.set(res.model_name ?? '');
      },
    });
  }
}
