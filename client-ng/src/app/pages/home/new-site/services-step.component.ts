import { Component, input } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule, Plus, Trash2 } from 'lucide-angular';

import { UiButton } from '../../../shared/ui/button.directive';
import { UiInput, UiLabel, UiTextarea } from '../../../shared/ui/primitives';
import { LIMITS, StepErrors, WizardForm } from './wizard-form';

/** Step 2: 1-8 services, each a title + optional short description. */
@Component({
  selector: 'app-new-site-services-step',
  standalone: true,
  imports: [FormsModule, LucideAngularModule, UiButton, UiInput, UiLabel, UiTextarea],
  template: `
    <p class="text-sm text-muted-foreground mb-4">
      What do you offer? Add 1 to {{ limits.maxServices }} services or products. Only what you write here is used.
    </p>
    <ol class="space-y-4" aria-label="Services">
      @for (service of f.services; track $index; let i = $index) {
        <li class="p-4 rounded-xl border border-border/60 bg-card/40">
          <div class="flex items-center justify-between gap-2 mb-2">
            <label uiLabel [for]="'nsw-service-title-' + i">Service {{ i + 1 }} title</label>
            @if (f.services.length > 1) {
              <button
                type="button"
                class="p-1.5 rounded-md text-muted-foreground hover:text-destructive hover:bg-destructive/10"
                [attr.aria-label]="'Remove service ' + (i + 1)"
                (click)="remove(i)"
              >
                <lucide-icon [img]="icons.Trash2" class="w-4 h-4" />
              </button>
            }
          </div>
          <input
            uiInput
            [id]="'nsw-service-title-' + i"
            [name]="'service-title-' + i"
            [maxlength]="limits.serviceTitle"
            [(ngModel)]="service.title"
            [attr.aria-invalid]="!!errors()['service-title-' + i] || (i === 0 && !!errors()['services']) || null"
            [attr.aria-describedby]="titleDescribedBy(i)"
          />
          @if (errors()['service-title-' + i]; as message) {
            <p [id]="'nsw-service-title-' + i + '-error'" class="mt-1 text-xs text-destructive">{{ message }}</p>
          }
          <label uiLabel class="block mt-3" [for]="'nsw-service-description-' + i">
            Short description <span class="text-muted-foreground font-normal">(optional)</span>
          </label>
          <textarea
            uiTextarea
            rows="2"
            class="mt-2"
            [id]="'nsw-service-description-' + i"
            [name]="'service-description-' + i"
            [maxlength]="limits.serviceDescription"
            [(ngModel)]="service.description"
            [attr.aria-invalid]="!!errors()['service-description-' + i] || null"
          ></textarea>
          @if (errors()['service-description-' + i]; as message) {
            <p class="mt-1 text-xs text-destructive">{{ message }}</p>
          }
        </li>
      }
    </ol>
    @if (errors()['services']; as message) {
      <p id="nsw-services-error" class="mt-3 text-xs text-destructive">{{ message }}</p>
    }
    @if (f.services.length < limits.maxServices) {
      <button uiButton variant="outline" type="button" class="mt-4" (click)="add()">
        <lucide-icon [img]="icons.Plus" class="w-4 h-4" /> Add another service
      </button>
    }
  `,
})
export class ServicesStepComponent {
  readonly form = input.required<WizardForm>();
  readonly errors = input<StepErrors>({});

  protected readonly limits = LIMITS;
  protected readonly icons = { Plus, Trash2 };

  protected get f(): WizardForm {
    return this.form();
  }

  /** A title's own error, else (first title only) the list-level
   * "add at least one service" error, so focusFirstInvalid() lands here. */
  protected titleDescribedBy(i: number): string | null {
    if (this.errors()[`service-title-${i}`]) {
      return `nsw-service-title-${i}-error`;
    }
    return i === 0 && this.errors()['services'] ? 'nsw-services-error' : null;
  }

  protected add(): void {
    if (this.f.services.length < LIMITS.maxServices) {
      this.f.services.push({ title: '', description: '' });
    }
  }

  protected remove(index: number): void {
    this.f.services.splice(index, 1);
  }
}
