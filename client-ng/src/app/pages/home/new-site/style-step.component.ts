import { Component, input } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule, Plus, X } from 'lucide-angular';

import { UiButton } from '../../../shared/ui/button.directive';
import { UiLabel, UiTextarea } from '../../../shared/ui/primitives';
import { STYLE_CARDS } from './style-cards';
import { LIMITS, StepErrors, WizardForm } from './wizard-form';

/** Step 4: one style card (required), up to 3 brand colours, notes. */
@Component({
  selector: 'app-new-site-style-step',
  standalone: true,
  imports: [FormsModule, LucideAngularModule, UiButton, UiLabel, UiTextarea],
  template: `
    <fieldset
      [attr.aria-invalid]="!!errors()['style_card'] || null"
      [attr.aria-describedby]="errors()['style_card'] ? 'nsw-style_card-error' : null"
    >
      <legend class="text-sm font-medium mb-3">Pick a style <span class="text-destructive">*</span></legend>
      <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
        @for (card of cards; track card.key) {
          <label
            class="relative flex flex-col gap-3 p-4 rounded-xl border-2 bg-card/40 cursor-pointer transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring"
            [class]="f.style_card === card.key ? 'border-primary bg-primary/10' : 'border-border/60 hover:border-primary/50'"
          >
            <input
              type="radio"
              name="style_card"
              class="sr-only"
              [id]="'nsw-style-' + card.key"
              [value]="card.key"
              [(ngModel)]="f.style_card"
            />
            <span class="flex gap-1.5" aria-hidden="true">
              @for (color of card.palette; track $index) {
                <span class="h-8 flex-1 rounded-md border border-white/10" [style.background-color]="color"></span>
              }
            </span>
            <span>
              <span class="block font-semibold">{{ card.label }}</span>
              <span class="block text-xs text-muted-foreground">{{ card.blurb }}</span>
            </span>
          </label>
        }
      </div>
      @if (errors()['style_card']; as message) {
        <p id="nsw-style_card-error" class="mt-2 text-xs text-destructive">{{ message }}</p>
      }
    </fieldset>

    <fieldset class="mt-6">
      <legend class="text-sm font-medium mb-1">Brand colours <span class="text-muted-foreground font-normal">(optional, up to {{ limits.maxColors }})</span></legend>
      <p class="text-xs text-muted-foreground mb-3">Leave empty to use the style's own palette.</p>
      <div class="flex flex-wrap items-center gap-3">
        @for (color of f.colors; track $index; let i = $index) {
          <span class="inline-flex items-center gap-2 p-1.5 pr-2 rounded-lg border border-border/60 bg-card/40">
            <input
              type="color"
              class="h-8 w-10 rounded cursor-pointer bg-transparent"
              [attr.aria-label]="'Brand colour ' + (i + 1)"
              [value]="color"
              (input)="setColor(i, $any($event.target).value)"
            />
            <span class="text-xs font-mono">{{ color }}</span>
            <button
              type="button"
              class="p-1 rounded-md text-muted-foreground hover:text-destructive"
              [attr.aria-label]="'Remove colour ' + (i + 1)"
              (click)="removeColor(i)"
            >
              <lucide-icon [img]="icons.X" class="w-4 h-4" />
            </button>
          </span>
        }
        @if (f.colors.length < limits.maxColors) {
          <button uiButton variant="outline" size="sm" type="button" (click)="addColor()">
            <lucide-icon [img]="icons.Plus" class="w-4 h-4" /> Add a colour
          </button>
        }
      </div>
      @if (errors()['colors']; as message) {
        <p class="mt-2 text-xs text-destructive">{{ message }}</p>
      }
    </fieldset>

    <div class="mt-6">
      <label uiLabel for="nsw-style_notes">Anything else about the look? <span class="text-muted-foreground font-normal">(optional)</span></label>
      <textarea
        uiTextarea
        id="nsw-style_notes"
        name="style_notes"
        rows="2"
        class="mt-2"
        placeholder="e.g. warm and earthy, lots of white space"
        [maxlength]="limits.styleNotes"
        [(ngModel)]="f.style_notes"
        [attr.aria-invalid]="!!errors()['style_notes'] || null"
      ></textarea>
      @if (errors()['style_notes']; as message) {
        <p class="mt-1 text-xs text-destructive">{{ message }}</p>
      }
    </div>
  `,
})
export class StyleStepComponent {
  readonly form = input.required<WizardForm>();
  readonly errors = input<StepErrors>({});

  protected readonly cards = STYLE_CARDS;
  protected readonly limits = LIMITS;
  protected readonly icons = { Plus, X };

  protected get f(): WizardForm {
    return this.form();
  }

  protected addColor(): void {
    if (this.f.colors.length < LIMITS.maxColors) {
      this.f.colors = [...this.f.colors, '#7C3AED'];
    }
  }

  protected setColor(index: number, value: string): void {
    this.f.colors = this.f.colors.map((c, i) => (i === index ? value.toUpperCase() : c));
  }

  protected removeColor(index: number): void {
    this.f.colors = this.f.colors.filter((_, i) => i !== index);
  }
}
