import { Component, input } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { UiInput, UiLabel } from '../../../shared/ui/primitives';
import { LIMITS, StepErrors, WizardForm } from './wizard-form';

/** Step 8: optional domain the user already owns (used for links/SEO). */
@Component({
  selector: 'app-new-site-domain-step',
  standalone: true,
  imports: [FormsModule, UiInput, UiLabel],
  template: `
    <p class="text-sm text-muted-foreground mb-4">
      Do you already own a domain? We'll use it for your site's links and search settings. Skip this if you don't have one
      yet.
    </p>
    <label uiLabel for="nsw-domain">Your domain <span class="text-muted-foreground font-normal">(optional)</span></label>
    <input
      uiInput
      id="nsw-domain"
      name="domain"
      class="mt-2"
      inputmode="url"
      autocomplete="off"
      autocapitalize="off"
      spellcheck="false"
      placeholder="yourbusiness.com"
      [maxlength]="limits.domain"
      [(ngModel)]="f.domain"
      [attr.aria-invalid]="!!errors()['domain'] || null"
      [attr.aria-describedby]="errors()['domain'] ? 'nsw-domain-error' : 'nsw-domain-hint'"
    />
    @if (errors()['domain']; as message) {
      <p id="nsw-domain-error" class="mt-1 text-xs text-destructive">{{ message }}</p>
    } @else {
      <p id="nsw-domain-hint" class="mt-1 text-xs text-muted-foreground">Just the name, without http:// or a path.</p>
    }
  `,
})
export class DomainStepComponent {
  readonly form = input.required<WizardForm>();
  readonly errors = input<StepErrors>({});

  protected readonly limits = LIMITS;

  protected get f(): WizardForm {
    return this.form();
  }
}
