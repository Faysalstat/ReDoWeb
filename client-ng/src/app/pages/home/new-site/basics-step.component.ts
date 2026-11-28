import { Component, input } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { IndustryItem } from '../../../core/redowebs-api.models';
import { UiInput, UiLabel, UiTextarea } from '../../../shared/ui/primitives';
import { GOALS, LIMITS, StepErrors, WizardForm } from './wizard-form';

/** Step 1: business name, industry, one-line description, audience, goal + CTA. */
@Component({
  selector: 'app-new-site-basics-step',
  standalone: true,
  imports: [FormsModule, UiInput, UiLabel, UiTextarea],
  template: `
    <div class="space-y-5">
      <div>
        <label uiLabel for="nsw-business_name">Business name <span class="text-destructive">*</span></label>
        <input
          uiInput
          id="nsw-business_name"
          name="business_name"
          class="mt-2"
          autocomplete="organization"
          [maxlength]="limits.businessName"
          [(ngModel)]="f.business_name"
          [attr.aria-invalid]="!!errors()['business_name'] || null"
          [attr.aria-describedby]="errors()['business_name'] ? 'nsw-business_name-error' : null"
        />
        @if (errors()['business_name']; as message) {
          <p id="nsw-business_name-error" class="mt-1 text-xs text-destructive">{{ message }}</p>
        }
      </div>

      <div>
        <label uiLabel for="nsw-industry">Industry <span class="text-destructive">*</span></label>
        <select
          uiInput
          id="nsw-industry"
          name="industry"
          class="mt-2 bg-card"
          [(ngModel)]="f.industry"
          [attr.aria-invalid]="!!errors()['industry'] || null"
          [attr.aria-describedby]="errors()['industry'] ? 'nsw-industry-error' : null"
        >
          <option value="">Choose the closest one…</option>
          @for (item of industries(); track item.key) {
            <option [value]="item.key">{{ item.label }}</option>
          }
        </select>
        @if (errors()['industry']; as message) {
          <p id="nsw-industry-error" class="mt-1 text-xs text-destructive">{{ message }}</p>
        }
      </div>

      <div>
        <label uiLabel for="nsw-description">What does your business do, in one line? <span class="text-destructive">*</span></label>
        <textarea
          uiTextarea
          id="nsw-description"
          name="description"
          rows="2"
          class="mt-2"
          placeholder="Family-run bakery making sourdough and pastries every morning"
          [maxlength]="limits.description"
          [(ngModel)]="f.description"
          [attr.aria-invalid]="!!errors()['description'] || null"
          [attr.aria-describedby]="errors()['description'] ? 'nsw-description-error' : null"
        ></textarea>
        @if (errors()['description']; as message) {
          <p id="nsw-description-error" class="mt-1 text-xs text-destructive">{{ message }}</p>
        }
      </div>

      <div>
        <label uiLabel for="nsw-audience">Who do you serve? <span class="text-muted-foreground font-normal">(optional)</span></label>
        <input
          uiInput
          id="nsw-audience"
          name="audience"
          class="mt-2"
          placeholder="Busy locals and office workers nearby"
          [maxlength]="limits.audience"
          [(ngModel)]="f.audience"
          [attr.aria-invalid]="!!errors()['audience'] || null"
        />
        @if (errors()['audience']; as message) {
          <p class="mt-1 text-xs text-destructive">{{ message }}</p>
        }
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div>
          <label uiLabel for="nsw-goal">Main goal of the site <span class="text-muted-foreground font-normal">(optional)</span></label>
          <select uiInput id="nsw-goal" name="goal" class="mt-2 bg-card" [(ngModel)]="f.goal">
            <option value="">No preference</option>
            @for (goal of goals; track goal.key) {
              <option [value]="goal.key">{{ goal.label }}</option>
            }
          </select>
        </div>
        <div>
          <label uiLabel for="nsw-cta_text">Button text <span class="text-muted-foreground font-normal">(optional)</span></label>
          <input
            uiInput
            id="nsw-cta_text"
            name="cta_text"
            class="mt-2"
            [placeholder]="ctaPlaceholder"
            [maxlength]="limits.ctaText"
            [(ngModel)]="f.cta_text"
            [attr.aria-invalid]="!!errors()['cta_text'] || null"
          />
          @if (errors()['cta_text']; as message) {
            <p class="mt-1 text-xs text-destructive">{{ message }}</p>
          }
        </div>
      </div>
    </div>
  `,
})
export class BasicsStepComponent {
  readonly form = input.required<WizardForm>();
  readonly errors = input<StepErrors>({});
  readonly industries = input<IndustryItem[]>([]);

  protected readonly limits = LIMITS;
  protected readonly goals = GOALS;

  protected get f(): WizardForm {
    return this.form();
  }

  protected get ctaPlaceholder(): string {
    return GOALS.find((g) => g.key === this.f.goal)?.cta ?? 'Get in touch';
  }
}
