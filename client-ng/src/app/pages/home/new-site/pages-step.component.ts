import { Component, input } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { DraftPageKey } from '../../../core/redowebs-api.models';
import { UiInput, UiLabel } from '../../../shared/ui/primitives';
import { LIMITS, PAGE_OPTIONS, StepErrors, WizardForm } from './wizard-form';

/** Step 3: which pages the site gets. Home is always on. */
@Component({
  selector: 'app-new-site-pages-step',
  standalone: true,
  imports: [FormsModule, UiInput, UiLabel],
  template: `
    <fieldset>
      <legend class="text-sm text-muted-foreground mb-4">
        Tick the pages you want. Your preview shows the home page; the rest are built after you buy.
      </legend>
      <div class="grid grid-cols-2 sm:grid-cols-3 gap-2">
        <label class="flex items-center gap-3 p-3 rounded-lg border border-border/60 bg-card/40 text-sm opacity-80">
          <input type="checkbox" checked disabled class="h-4 w-4 accent-green-500" />
          <span>Home <span class="text-xs text-muted-foreground">(always)</span></span>
        </label>
        @for (page of pages; track page.key) {
          <label
            class="flex items-center gap-3 p-3 rounded-lg border bg-card/40 text-sm cursor-pointer hover:border-primary/60"
            [class]="isOn(page.key) ? 'border-primary/60' : 'border-border/60'"
          >
            <input
              type="checkbox"
              class="h-4 w-4 accent-green-500"
              [name]="'page-' + page.key"
              [checked]="isOn(page.key)"
              (change)="toggle(page.key, $any($event.target).checked)"
            />
            <span>{{ page.label }}</span>
          </label>
        }
      </div>
    </fieldset>

    <div class="mt-5">
      <label uiLabel for="nsw-custom_page">One more page <span class="text-muted-foreground font-normal">(optional)</span></label>
      <input
        uiInput
        id="nsw-custom_page"
        name="custom_page"
        class="mt-2"
        placeholder="e.g. Menu, Locations, Workshops"
        [maxlength]="limits.customPage"
        [(ngModel)]="f.custom_page"
        [attr.aria-invalid]="!!errors()['custom_page'] || null"
        [attr.aria-describedby]="errors()['custom_page'] ? 'nsw-custom_page-error' : null"
      />
      @if (errors()['custom_page']; as message) {
        <p id="nsw-custom_page-error" class="mt-1 text-xs text-destructive">{{ message }}</p>
      }
    </div>
  `,
})
export class PagesStepComponent {
  readonly form = input.required<WizardForm>();
  readonly errors = input<StepErrors>({});

  protected readonly limits = LIMITS;
  protected readonly pages = PAGE_OPTIONS;

  protected get f(): WizardForm {
    return this.form();
  }

  protected isOn(key: DraftPageKey): boolean {
    return this.f.pages.includes(key);
  }

  protected toggle(key: DraftPageKey, on: boolean): void {
    const rest = this.f.pages.filter((p) => p !== key);
    this.f.pages = on ? [...rest, key] : rest;
  }
}
