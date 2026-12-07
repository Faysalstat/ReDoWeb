import { Component, input, model, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { DraftImageRole, IndustryItem } from '../../../core/redowebs-api.models';
import { styleCardLabel } from './style-cards';
import {
  BrandImageState,
  GOALS,
  LATER_OPTION,
  PAGE_OPTIONS,
  StepErrors,
  StepId,
  WizardForm,
  emptyImageState,
} from './wizard-form';

interface SummaryRow {
  step: StepId;
  label: string;
  value: string;
  /** Logo/hero rows: thumbnail object URL of the upload. */
  thumb?: string | null;
}

/** The exact "Design a new" consent text (PRD-phase2 FR-P2-44). */
export const NEW_SITE_CONSENT_TEXT =
  "The business details, logo and images I provide are mine to use, and I'll review any placeholder content before publishing.";

/** Step 9: a summary of every answer (with Edit links) and the consent box. */
@Component({
  selector: 'app-new-site-review-step',
  standalone: true,
  imports: [FormsModule],
  template: `
    <dl class="divide-y divide-border/40 rounded-xl border border-border/60 bg-card/40">
      @for (row of rows(); track row.label) {
        <div class="flex flex-col sm:flex-row sm:items-start gap-1 sm:gap-4 px-4 py-3">
          <dt class="sm:w-36 shrink-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground pt-0.5">{{ row.label }}</dt>
          <dd class="flex-1 text-sm whitespace-pre-line break-words" [class.text-muted-foreground]="!row.value">
            @if (row.thumb) {
              <img
                [src]="row.thumb"
                [alt]="'Your uploaded ' + row.label.toLowerCase()"
                class="inline-block align-middle mr-2 h-10 w-16 rounded border border-border/60 object-contain"
                [class.bg-white]="row.step === 'logo'"
              />
            }{{ row.value || 'Not given' }}
          </dd>
          <button
            type="button"
            class="self-start text-xs font-semibold text-primary hover:underline"
            [attr.aria-label]="'Edit ' + row.label"
            (click)="edit.emit(row.step)"
          >
            Edit
          </button>
        </div>
      }
    </dl>

    <label class="mt-6 flex items-start gap-3 text-sm text-muted-foreground cursor-pointer">
      <input
        type="checkbox"
        id="nsw-consent"
        name="consent"
        class="mt-1 h-4 w-4 shrink-0 rounded border-input accent-green-500"
        [(ngModel)]="consent"
        [attr.aria-invalid]="!!errors()['consent'] || null"
        [attr.aria-describedby]="errors()['consent'] ? 'nsw-consent-error' : null"
      />
      <span>{{ consentText }}</span>
    </label>
    @if (errors()['consent']; as message) {
      <p id="nsw-consent-error" class="mt-2 text-xs text-destructive">{{ message }}</p>
    }
  `,
})
export class ReviewStepComponent {
  readonly form = input.required<WizardForm>();
  readonly errors = input<StepErrors>({});
  readonly industries = input<IndustryItem[]>([]);
  readonly images = input<Record<DraftImageRole, BrandImageState>>({ logo: emptyImageState(), hero: emptyImageState() });
  readonly consent = model(false);
  readonly edit = output<StepId>();

  protected readonly consentText = NEW_SITE_CONSENT_TEXT;

  // Recomputed on every check: the form object is edited in place.
  protected rows(): SummaryRow[] {
    const f = this.form();
    const industry = this.industries().find((i) => i.key === f.industry)?.label ?? f.industry;
    const goal = GOALS.find((g) => g.key === f.goal)?.label ?? '';
    const pages = ['Home', ...PAGE_OPTIONS.filter((p) => f.pages.includes(p.key)).map((p) => p.label)];
    if (f.custom_page.trim()) pages.push(f.custom_page.trim());
    const contact = f.contact_later
      ? "Placeholders for now (I'll change them later)"
      : [f.phone, f.email, f.address, f.hours, f.social_links].map((v) => v.trim()).filter(Boolean).join('\n') ||
        'Placeholders for anything left blank';
    return [
      { step: 'basics', label: 'Business', value: f.business_name.trim() },
      { step: 'basics', label: 'Industry', value: industry },
      { step: 'basics', label: 'Description', value: f.description.trim() },
      { step: 'basics', label: 'Who it serves', value: f.audience.trim() },
      { step: 'basics', label: 'Main goal', value: [goal, f.cta_text.trim() && `Button: “${f.cta_text.trim()}”`].filter(Boolean).join(' · ') },
      {
        step: 'services',
        label: 'Services',
        value: f.services.filter((s) => s.title.trim()).map((s) => `• ${s.title.trim()}`).join('\n'),
      },
      { step: 'pages', label: 'Pages', value: pages.join(', ') },
      {
        step: 'style',
        label: 'Style',
        value: [f.style_card ? styleCardLabel(f.style_card) : '', f.colors.join(' '), f.style_notes.trim()].filter(Boolean).join('\n'),
      },
      { step: 'contact', label: 'Contact', value: contact },
      this.imageRow('logo', 'Logo'),
      this.imageRow('hero', 'Hero image'),
      { step: 'domain', label: 'Domain', value: f.domain.trim() },
    ];
  }

  private imageRow(role: DraftImageRole, label: string): SummaryRow {
    const state = this.images()[role];
    return state.selectedId
      ? { step: role, label, value: 'Uploaded', thumb: state.thumbUrl }
      : { step: role, label, value: LATER_OPTION[role] };
  }
}
