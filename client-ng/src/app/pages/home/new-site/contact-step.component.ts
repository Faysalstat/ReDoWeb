import { Component, input } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { UiInput, UiLabel, UiTextarea } from '../../../shared/ui/primitives';
import { LIMITS, StepErrors, WizardForm } from './wizard-form';

interface ContactField {
  key: 'phone' | 'email' | 'address' | 'hours';
  label: string;
  type: string;
  autocomplete: string;
  max: number;
  placeholder: string;
}

/** Step 5: optional contact details, or "I'll change them later" (FR-P2-15:
 * the backend fills every blank field with an obvious placeholder). */
@Component({
  selector: 'app-new-site-contact-step',
  standalone: true,
  imports: [FormsModule, UiInput, UiLabel, UiTextarea],
  template: `
    <p class="text-sm text-muted-foreground mb-4">
      All optional. Anything you leave blank shows an obvious placeholder, like +1 (555) 000-0000, for you to replace before
      launch.
    </p>

    <label class="flex items-start gap-3 p-3 mb-5 rounded-lg border border-border/60 bg-card/40 text-sm cursor-pointer">
      <input
        type="checkbox"
        name="contact_later"
        class="mt-0.5 h-4 w-4 shrink-0 accent-green-500"
        [(ngModel)]="f.contact_later"
      />
      <span>I'll change them later, use placeholders for now.</span>
    </label>

    @if (!f.contact_later) {
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
        @for (field of fields; track field.key) {
          <div [class]="field.key === 'address' ? 'sm:col-span-2' : ''">
            <label uiLabel [for]="'nsw-' + field.key">{{ field.label }}</label>
            <input
              uiInput
              class="mt-2"
              [id]="'nsw-' + field.key"
              [name]="field.key"
              [type]="field.type"
              [attr.autocomplete]="field.autocomplete"
              [placeholder]="field.placeholder"
              [maxlength]="field.max"
              [(ngModel)]="f[field.key]"
              [attr.aria-invalid]="!!errors()[field.key] || null"
              [attr.aria-describedby]="errors()[field.key] ? 'nsw-' + field.key + '-error' : null"
            />
            @if (errors()[field.key]; as message) {
              <p [id]="'nsw-' + field.key + '-error'" class="mt-1 text-xs text-destructive">{{ message }}</p>
            }
          </div>
        }
        <div class="sm:col-span-2">
          <label uiLabel for="nsw-social_links">Social links <span class="text-muted-foreground font-normal">(one per line, up to {{ limits.maxSocialLinks }})</span></label>
          <textarea
            uiTextarea
            id="nsw-social_links"
            name="social_links"
            rows="3"
            class="mt-2"
            placeholder="https://instagram.com/yourbusiness"
            [(ngModel)]="f.social_links"
            [attr.aria-invalid]="!!errors()['social_links'] || null"
            [attr.aria-describedby]="errors()['social_links'] ? 'nsw-social_links-error' : null"
          ></textarea>
          @if (errors()['social_links']; as message) {
            <p id="nsw-social_links-error" class="mt-1 text-xs text-destructive">{{ message }}</p>
          }
        </div>
      </div>
    }
  `,
})
export class ContactStepComponent {
  readonly form = input.required<WizardForm>();
  readonly errors = input<StepErrors>({});

  protected readonly limits = LIMITS;
  protected readonly fields: ContactField[] = [
    { key: 'phone', label: 'Phone', type: 'tel', autocomplete: 'tel', max: LIMITS.phone, placeholder: '' },
    { key: 'email', label: 'Email', type: 'email', autocomplete: 'email', max: LIMITS.email, placeholder: '' },
    { key: 'address', label: 'Address', type: 'text', autocomplete: 'street-address', max: LIMITS.address, placeholder: '' },
    { key: 'hours', label: 'Opening hours', type: 'text', autocomplete: 'off', max: LIMITS.hours, placeholder: 'e.g. Tue–Sat 8:00–18:00' },
  ];

  protected get f(): WizardForm {
    return this.form();
  }
}
