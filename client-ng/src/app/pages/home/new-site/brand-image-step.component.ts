import { Component, computed, input, output } from '@angular/core';
import { ImagePlus, Loader2, LucideAngularModule, RefreshCw, Sparkles, Upload } from 'lucide-angular';

import { DraftImageRole } from '../../../core/redowebs-api.models';
import { UiButton } from '../../../shared/ui/button.directive';
import { BrandImageState, IMAGE_ACCEPT, ImageChoice, LATER_OPTION, StepErrors } from './wizard-form';

/** Steps 6-7 (logo, hero; one component, parameterised by role, since both
 * behave the same and only the copy differs): Upload, or the "later"
 * option (R2, FR-P2-54): "Create with AI after I buy" for the logo, a
 * colour gradient for the hero (AI hero images were removed, T11.1). The
 * wizard owns the state and does the upload; this component only renders
 * it and reports the user's picks. */
@Component({
  selector: 'app-new-site-brand-image-step',
  standalone: true,
  imports: [LucideAngularModule, UiButton],
  template: `
    <p class="text-sm text-muted-foreground mb-4">{{ copy().intro }}</p>

    <fieldset
      [attr.aria-invalid]="!!errors()['image'] || null"
      [attr.aria-describedby]="errors()['image'] ? errorId : null"
    >
      <legend class="text-sm font-medium mb-3">How do you want to add your {{ copy().noun }}?</legend>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label
          class="flex items-start gap-3 p-4 rounded-xl border-2 bg-card/40 cursor-pointer transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring"
          [class]="state().choice === 'upload' ? 'border-primary bg-primary/10' : 'border-border/60 hover:border-primary/50'"
        >
          <input
            type="radio"
            class="mt-1 h-4 w-4 shrink-0 accent-green-500"
            [name]="role() + '_choice'"
            [id]="'nsw-' + role() + '-upload'"
            value="upload"
            [checked]="state().choice === 'upload'"
            [disabled]="state().removing"
            (change)="choose.emit('upload')"
          />
          <span>
            <span class="flex items-center gap-2 font-semibold"><lucide-icon [img]="icons.Upload" class="w-4 h-4" /> Upload my own</span>
            <span class="block text-xs text-muted-foreground mt-1">PNG, JPG or WEBP, up to 5 MB.</span>
          </span>
        </label>
        <label
          class="flex items-start gap-3 p-4 rounded-xl border-2 bg-card/40 cursor-pointer transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring"
          [class]="state().choice === 'later' ? 'border-primary bg-primary/10' : 'border-border/60 hover:border-primary/50'"
        >
          <input
            type="radio"
            class="mt-1 h-4 w-4 shrink-0 accent-green-500"
            [name]="role() + '_choice'"
            [id]="'nsw-' + role() + '-later'"
            value="later"
            [checked]="state().choice === 'later'"
            [disabled]="state().uploading || state().removing"
            [attr.aria-describedby]="state().selectedId ? 'nsw-' + role() + '-later-note' : null"
            (change)="choose.emit('later')"
          />
          <span>
            <span class="flex items-center gap-2 font-semibold"><lucide-icon [img]="icons.Sparkles" class="w-4 h-4" /> {{ copy().laterOption }}</span>
            <span class="block text-xs text-muted-foreground mt-1">{{ copy().laterShort }}</span>
          </span>
        </label>
      </div>
      @if (errors()['image']; as message) {
        <p [id]="errorId" class="mt-2 text-xs text-destructive">{{ message }}</p>
      }
    </fieldset>

    @if (state().choice === 'upload') {
      <div class="mt-5">
        <!-- Opened by the Choose/Replace buttons below (keyboard reachable);
             the input itself is labelled for screen readers but not tabbable. -->
        <input
          #fileInput
          type="file"
          class="sr-only"
          tabindex="-1"
          [id]="'nsw-' + role() + '-file'"
          [accept]="accept"
          [attr.aria-label]="'Upload ' + copy().noun + ' (PNG, JPG or WEBP, up to 5 MB)'"
          [disabled]="state().uploading"
          (change)="onFile(fileInput)"
        />
        @if (state().selectedId) {
          <div class="flex flex-col sm:flex-row sm:items-center gap-4 p-3 rounded-xl border border-border/60 bg-card/40">
            <div
              class="h-28 w-full sm:w-44 shrink-0 rounded-lg border border-border/60 overflow-hidden flex items-center justify-center"
              [class]="role() === 'logo' ? 'bg-white p-2' : 'bg-muted/30'"
            >
              @if (state().thumbUrl; as url) {
                <img [src]="url" [alt]="'Your uploaded ' + copy().noun" class="max-h-full max-w-full object-contain" />
              } @else {
                <lucide-icon [img]="icons.ImagePlus" class="w-6 h-6 text-muted-foreground" aria-hidden="true" />
              }
            </div>
            <div class="flex-1 text-sm">
              <p class="font-semibold">Uploaded</p>
              <p [id]="'nsw-' + role() + '-later-note'" class="text-xs text-muted-foreground mt-1">
                This {{ copy().noun }} is used in your preview. You can replace it here, or pick “{{ copy().laterOption }}” to remove it.
              </p>
            </div>
            <button
              uiButton
              variant="outline"
              size="sm"
              type="button"
              class="self-start sm:self-center"
              [disabled]="state().uploading"
              [attr.aria-describedby]="state().error ? uploadErrorId : null"
              (click)="fileInput.click()"
            >
              <lucide-icon [img]="icons.RefreshCw" class="w-4 h-4" /> Replace {{ copy().noun }}
            </button>
          </div>
        } @else {
          <button
            type="button"
            class="w-full min-h-[9rem] rounded-xl border-2 border-dashed border-border hover:border-primary/60 hover:bg-accent/40 flex flex-col items-center justify-center gap-2 px-4 py-6 text-center transition-colors disabled:opacity-50"
            [disabled]="state().uploading"
            [attr.aria-describedby]="state().error ? uploadErrorId : null"
            (click)="fileInput.click()"
          >
            <lucide-icon [img]="icons.ImagePlus" class="w-8 h-8 text-muted-foreground" />
            <span class="text-sm font-medium">Choose a {{ copy().noun }} to upload</span>
            <span class="text-xs text-muted-foreground">{{ copy().hint }}</span>
          </button>
        }
        @if (state().uploading) {
          <p class="mt-2 flex items-center gap-2 text-xs text-muted-foreground" role="status">
            <lucide-icon [img]="icons.Loader2" class="w-4 h-4 animate-spin" /> Uploading…
          </p>
        }
        @if (state().error) {
          <p [id]="uploadErrorId" class="mt-2 text-xs text-destructive" role="alert">{{ state().error }}</p>
        }
      </div>
    } @else {
      <div class="mt-5 p-4 rounded-xl border border-border/60 bg-card/40 text-sm text-muted-foreground">
        @if (state().removing) {
          <p class="mb-2 flex items-center gap-2 text-xs" role="status">
            <lucide-icon [img]="icons.Loader2" class="w-4 h-4 animate-spin" /> Removing your uploaded {{ copy().noun }}…
          </p>
        }
        <p>{{ copy().laterPreview }}</p>
        @if (copy().laterNote; as note) {
          <p class="mt-2">{{ note }}</p>
        }
      </div>
    }
  `,
})
export class BrandImageStepComponent {
  readonly role = input.required<DraftImageRole>();
  readonly state = input.required<BrandImageState>();
  readonly errors = input<StepErrors>({});
  /** For the "text logo" helper line. */
  readonly businessName = input('');

  readonly choose = output<ImageChoice>();
  readonly upload = output<File>();

  protected readonly icons = { ImagePlus, Loader2, RefreshCw, Sparkles, Upload };
  protected readonly accept = IMAGE_ACCEPT;

  protected get errorId(): string {
    return `nsw-${this.role()}-error`;
  }

  protected get uploadErrorId(): string {
    return `nsw-${this.role()}-upload-error`;
  }

  protected readonly copy = computed(() => {
    const name = this.businessName().trim() || 'your business name';
    return this.role() === 'logo'
      ? {
          noun: 'logo',
          intro: 'Upload your logo, or leave it for now and create one with AI after you buy a design.',
          hint: 'A square or wide logo on a plain background works best.',
          laterOption: LATER_OPTION.logo,
          laterShort: 'Your preview shows your business name as a text logo.',
          laterPreview: `Your preview will show “${name}” as a text logo, in your style's heading font.`,
          laterNote: 'After you buy a design, you can generate 3 logos with AI and switch between them.',
        }
      : {
          noun: 'hero image',
          intro: 'The big image at the top of your home page. Upload one, or use a colour gradient instead.',
          hint: 'A wide photo (landscape) works best.',
          laterOption: LATER_OPTION.hero,
          laterShort: 'Your preview uses a colour gradient for the hero.',
          laterPreview: 'Your site will use a colour gradient from your style for the hero.',
          laterNote: '',
        };
  });

  protected onFile(input: HTMLInputElement): void {
    const file = input.files?.[0];
    // Reset so picking the same file again still fires (change).
    input.value = '';
    if (file) {
      this.upload.emit(file);
    }
  }
}
