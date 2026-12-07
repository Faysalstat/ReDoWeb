import { HttpErrorResponse } from '@angular/common/http';
import { Component, ElementRef, OnDestroy, OnInit, computed, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { AlertTriangle, ArrowLeft, ArrowRight, Loader2, LogIn, LucideAngularModule } from 'lucide-angular';
import { Observable, of, switchMap } from 'rxjs';

import { AuthService } from '../../../core/auth.service';
import { DraftImageRole, DraftResponse, IndustryItem, NewSiteAnswers } from '../../../core/redowebs-api.models';
import { RedoWebsApiService } from '../../../core/redowebs-api.service';
import { WalletService } from '../../../core/wallet.service';
import { rememberLastProjectId } from '../../../shared/design/last-project';
import { UiButton } from '../../../shared/ui/button.directive';
import { BasicsStepComponent } from './basics-step.component';
import { BrandImageStepComponent } from './brand-image-step.component';
import { ContactStepComponent } from './contact-step.component';
import { DomainStepComponent } from './domain-step.component';
import { PagesStepComponent } from './pages-step.component';
import { ReviewStepComponent } from './review-step.component';
import { ServicesStepComponent } from './services-step.component';
import { StyleStepComponent } from './style-step.component';
import {
  BrandImageState,
  ImageChoice,
  StepErrors,
  StepId,
  WIZARD_STEPS,
  WizardForm,
  checkImageFile,
  clearMirror,
  emptyForm,
  emptyImageState,
  formFromAnswers,
  isStepSaved,
  mirrorForm,
  restoreForm,
  stepPayload,
  validateImageStep,
  validateStep,
} from './wizard-form';

const IMAGE_ROLES: readonly DraftImageRole[] = ['logo', 'hero'];

/** Save on Next answered 429 (PATCH /drafts/{id} rate limit). */
const SAVE_RATE_LIMITED_MESSAGE = 'Saving too often — wait a moment and press Next again.';

function isImageStep(id: StepId): id is DraftImageRole {
  return id === 'logo' || id === 'hero';
}

/** Steps whose answers the submit route requires (backend missing_fields()). */
const REQUIRED_STEPS: readonly StepId[] = ['basics', 'services', 'style'];

/** Comparable form of one step's answers; an unparseable one never matches. */
function payloadKey(step: StepId, form: WizardForm): string {
  try {
    return JSON.stringify(stepPayload(step, form));
  } catch {
    return `invalid:${Math.random()}`;
  }
}

/** "Design a new website" wizard (PRD-phase2 §4.1, FR-P2-1..4). Opens or
 * resumes the user's server draft, shows one step at a time, validates a
 * step before Next and saves that step's answers to the draft on Next.
 * Every edit is also mirrored to localStorage (wizard-form.ts explains the
 * restore rule). Steps 6-7 (logo, hero) aren't answers: an upload goes
 * straight to the draft (POST /drafts/{id}/upload) and "Create with AI after
 * I buy" is nothing selected, so Next on them saves nothing. Submit (on
 * the review step) saves what's left and creates the project. */
@Component({
  selector: 'app-new-site-wizard',
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    LucideAngularModule,
    UiButton,
    BasicsStepComponent,
    ServicesStepComponent,
    PagesStepComponent,
    StyleStepComponent,
    ContactStepComponent,
    BrandImageStepComponent,
    DomainStepComponent,
    ReviewStepComponent,
  ],
  templateUrl: './new-site-wizard.component.html',
})
export class NewSiteWizardComponent implements OnInit, OnDestroy {
  protected readonly icons = { AlertTriangle, ArrowLeft, ArrowRight, Loader2, LogIn };
  protected readonly steps = WIZARD_STEPS.filter((s) => s.enabled);

  protected readonly loading = signal(false);
  protected readonly loadError = signal('');
  protected readonly saving = signal(false);
  protected readonly saveError = signal('');
  protected readonly errors = signal<StepErrors>({});
  /** Screen-reader announcement of step changes. */
  protected readonly announcement = signal('');
  protected readonly stepIndex = signal(0);
  protected readonly consent = signal(false);
  protected readonly industries = signal<IndustryItem[]>([]);
  protected readonly draftId = signal<string | null>(null);
  /** Steps 6-7: the draft's logo/hero selection and its thumbnail. */
  protected readonly images = signal<Record<DraftImageRole, BrandImageState>>({
    logo: emptyImageState(),
    hero: emptyImageState(),
  });
  private destroyed = false;

  protected readonly step = computed(() => this.steps[this.stepIndex()]);
  protected readonly hasErrors = computed(() => Object.keys(this.errors()).length > 0);
  protected readonly progress = computed(() => Math.round(((this.stepIndex() + 1) / this.steps.length) * 100));

  /** Submit in flight (saving the last steps, then POST /projects/new-site). */
  protected readonly submitting = signal(false);
  /** A 402 on submit: the error box also shows a "Buy credits" link. */
  protected readonly needsCredits = signal(false);

  /** Edited in place by the step components (ngModel). */
  protected form: WizardForm = emptyForm();
  /** Steps with edits the server draft doesn't have yet. */
  private readonly unsaved = new Set<StepId>();

  private readonly heading = viewChild<ElementRef<HTMLElement>>('stepHeading');
  private readonly body = viewChild<ElementRef<HTMLElement>>('stepBody');

  constructor(
    protected readonly auth: AuthService,
    protected readonly wallet: WalletService,
    private readonly api: RedoWebsApiService,
    private readonly router: Router,
  ) {}

  ngOnInit(): void {
    if (this.auth.isAuthenticated()) {
      this.load();
    }
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    for (const role of IMAGE_ROLES) {
      this.revokeThumb(role);
    }
  }

  /** Same signed-out path as the redesign form's submit. */
  protected signIn(): void {
    this.router.navigate(['/login']);
  }

  protected load(): void {
    this.loading.set(true);
    this.loadError.set('');
    if (!this.industries().length) {
      this.api.getIndustries().subscribe({
        next: (res) => this.industries.set(res.industries),
        error: () => this.loadError.set("We couldn't load the industry list. Please try again."),
      });
    }
    this.api.createOrResumeDraft('new').subscribe({
      next: (draft) => {
        const answers = draft.answers ?? {};
        const serverForm = formFromAnswers(answers);
        this.form = restoreForm(draft.draft_id, serverForm, Object.keys(answers).length === 0);
        this.unsaved.clear();
        for (const s of this.steps) {
          if (payloadKey(s.id, this.form) !== payloadKey(s.id, serverForm)) {
            this.unsaved.add(s.id);
          }
        }
        this.draftId.set(draft.draft_id);
        this.applyDraftImages(draft);
        this.stepIndex.set(this.resumeIndex(answers));
        this.loading.set(false);
      },
      error: (err: HttpErrorResponse) => {
        this.loadError.set(this.messageFor(err, "We couldn't open your draft. Please try again."));
        this.loading.set(false);
      },
    });
  }

  /** A click only counts as an edit on a button (add/remove a service or a
   * colour): those change the form without an input/change event. */
  protected onClicked(event: Event): void {
    if ((event.target as HTMLElement | null)?.closest('button')) {
      this.onEdited();
    }
  }

  /** Any input/change inside the step: keep the local mirror current. */
  protected onEdited(): void {
    const id = this.draftId();
    if (!id || this.step().id === 'review') {
      return;
    }
    this.unsaved.add(this.step().id);
    mirrorForm(id, this.form, true);
  }

  protected next(): void {
    const step = this.step();
    if (this.saving() || this.submitting()) {
      return;
    }
    if (step.id === 'review') {
      this.submit();
      return;
    }
    if (isImageStep(step.id)) {
      // Nothing to PATCH: an upload is already on the draft, "after I buy"
      // is nothing selected.
      const imageErrors = validateImageStep(this.images()[step.id], step.id);
      this.errors.set(imageErrors);
      this.saveError.set('');
      if (Object.keys(imageErrors).length) {
        this.focusFirstInvalid();
        return;
      }
      this.unsaved.delete(step.id);
      const id = this.draftId();
      if (id) {
        mirrorForm(id, this.form, this.unsaved.size > 0);
      }
      this.goTo(this.stepIndex() + 1);
      return;
    }
    const errors = validateStep(step.id, this.form);
    this.errors.set(errors);
    this.saveError.set('');
    if (Object.keys(errors).length) {
      this.focusFirstInvalid();
      return;
    }
    const draftId = this.draftId();
    if (!draftId) {
      return;
    }
    const payload: NewSiteAnswers = stepPayload(step.id, this.form);
    if (step.id === 'domain') {
      this.form.domain = payload.domain ?? '';
    }
    this.saving.set(true);
    this.api.saveDraftStep(draftId, payload).subscribe({
      next: () => {
        this.unsaved.delete(step.id);
        mirrorForm(draftId, this.form, this.unsaved.size > 0);
        this.saving.set(false);
        this.goTo(this.stepIndex() + 1);
      },
      error: (err: HttpErrorResponse) => {
        this.saving.set(false);
        if (err.status === 410) {
          // Expired: reopening resets the same draft and restores the local copy.
          this.load();
          return;
        }
        this.saveError.set(
          err.status === 429
            ? SAVE_RATE_LIMITED_MESSAGE
            : this.messageFor(err, "We couldn't save this step. Please try again."),
        );
      },
    });
  }

  /** Back never saves and never loses answers: they stay in `form`. */
  protected back(): void {
    if (this.stepIndex() > 0 && !this.saving() && !this.submitting()) {
      this.goTo(this.stepIndex() - 1);
    }
  }

  protected editStep(id: StepId): void {
    const index = this.steps.findIndex((s) => s.id === id);
    if (index >= 0) {
      this.goTo(index);
    }
  }

  /** Picking "Create with AI after I buy" after an upload removes the upload
   * on the server first; on an error the upload stays and the error shows
   * inline. */
  protected chooseImage(role: DraftImageRole, choice: ImageChoice): void {
    const current = this.images()[role];
    if (current.uploading || current.removing) {
      return;
    }
    this.errors.set({});
    if (choice === 'later' && current.selectedId) {
      this.removeImage(role);
      return;
    }
    this.patchImage(role, { choice, error: '' });
  }

  private removeImage(role: DraftImageRole): void {
    const draftId = this.draftId();
    if (!draftId) {
      return;
    }
    // Optimistic: the radio already shows "after I buy"; an error flips it
    // back (a real change of `choice`, so the [checked] bindings re-apply).
    this.patchImage(role, { choice: 'later', removing: true, error: '' });
    this.api.clearDraftImage(draftId, role).subscribe({
      next: (draft) => {
        if (this.destroyed) {
          return;
        }
        this.revokeThumb(role);
        this.patchImage(role, {
          choice: 'later',
          selectedId: this.selectedIdFor(draft, role),
          removing: false,
          error: '',
        });
      },
      error: (err: HttpErrorResponse) => {
        // Keep the upload selected (the radio snaps back to "Upload").
        if (this.destroyed) {
          return;
        }
        this.patchImage(role, { choice: 'upload', removing: false });
        if (err.status === 410) {
          this.load();
          return;
        }
        const message =
          err.status === 429
            ? 'Too many changes. Please wait a minute and try again.'
            : this.messageFor(err, "We couldn't remove this image. Please try again.");
        this.patchImage(role, { error: message });
      },
    });
  }

  protected uploadImage(role: DraftImageRole, file: File): void {
    const draftId = this.draftId();
    if (!draftId || this.images()[role].uploading || this.images()[role].removing) {
      return;
    }
    const problem = checkImageFile(file, role);
    if (problem) {
      this.patchImage(role, { error: problem });
      return;
    }
    this.patchImage(role, { uploading: true, error: '' });
    this.errors.set({});
    this.api.uploadDraftImage(draftId, role, file).subscribe({
      next: (draft) => {
        if (this.destroyed) {
          return;
        }
        // Thumbnail from the picked file: the server's copy is the same image
        // re-encoded, and its URL doesn't change on Replace (browser cache).
        this.revokeThumb(role);
        this.patchImage(role, {
          choice: 'upload',
          selectedId: this.selectedIdFor(draft, role) ?? `upload-${role}`,
          thumbUrl: URL.createObjectURL(file),
          uploading: false,
          error: '',
        });
      },
      error: (err: HttpErrorResponse) => {
        this.patchImage(role, { uploading: false });
        if (err.status === 410) {
          this.load();
          return;
        }
        let message: string;
        if (err.status === 413) {
          message = 'The file is larger than 5 MB.';
        } else if (err.status === 429) {
          message = 'Too many uploads. Please wait a minute and try again.';
        } else {
          message = this.messageFor(err, "We couldn't upload this image. Please try again.");
        }
        this.patchImage(role, { error: message });
      },
    });
  }

  /** Required steps still missing or invalid, for the review screen. */
  protected incompleteRequired(): { id: StepId; title: string }[] {
    return this.steps.filter((s) => REQUIRED_STEPS.includes(s.id) && Object.keys(validateStep(s.id, this.form)).length);
  }

  /** Saves any unsaved step (one PATCH), then POST /projects/new-site ->
   * clearMirror(draftId) -> wallet.refresh() -> /projects/:id. The button
   * stays disabled while this runs, and on success until we navigate. */
  protected submit(): void {
    if (this.submitting()) {
      return;
    }
    if (!this.consent()) {
      this.errors.set({ consent: 'Please tick the box to confirm.' });
      this.focusFirstInvalid();
      return;
    }
    const incomplete = this.incompleteRequired();
    if (incomplete.length) {
      this.editStep(incomplete[0].id);
      this.errors.set(validateStep(incomplete[0].id, this.form));
      this.focusFirstInvalid();
      return;
    }
    const draftId = this.draftId();
    if (!draftId) {
      return;
    }
    // Unsaved edits on a step reached by Edit/Back: validate them like Next.
    const answers: NewSiteAnswers = {};
    for (const s of this.steps) {
      if (!this.unsaved.has(s.id) || s.id === 'review' || isImageStep(s.id)) {
        continue;
      }
      const stepErrors = validateStep(s.id, this.form);
      if (Object.keys(stepErrors).length) {
        this.editStep(s.id);
        this.errors.set(stepErrors);
        this.focusFirstInvalid();
        return;
      }
      Object.assign(answers, stepPayload(s.id, this.form));
    }
    if (answers.domain !== undefined) {
      this.form.domain = answers.domain ?? '';
    }

    this.submitting.set(true);
    this.saveError.set('');
    this.needsCredits.set(false);
    const save$: Observable<unknown> = Object.keys(answers).length ? this.api.saveDraftStep(draftId, answers) : of(null);
    save$
      .pipe(
        switchMap(() => {
          // The PATCH went through: nothing left unsaved.
          this.unsaved.clear();
          mirrorForm(draftId, this.form, false);
          return this.api.submitNewSite(draftId, true);
        }),
      )
      .subscribe({
        next: (res) => {
          clearMirror(draftId);
          this.wallet.refresh();
          rememberLastProjectId(res.project_id);
          // The project page uses this until its first status poll returns,
          // so it never flashes the redesign wording.
          this.router.navigate(['/projects', res.project_id], { state: { kind: 'new' } });
        },
        error: (err: HttpErrorResponse) => {
          this.submitting.set(false);
          this.onSubmitError(draftId, err);
        },
      });
  }

  private onSubmitError(draftId: string, err: HttpErrorResponse): void {
    switch (err.status) {
      case 0:
        this.saveError.set("Couldn't reach the server. Check your connection and try again.");
        return;
      case 402: {
        // Same server message the redesign submit shows, plus a Buy credits link.
        const message = this.messageFor(err, 'Insufficient credits to start a generation');
        this.needsCredits.set(true);
        this.saveError.set(/[.!?]$/.test(message) ? message : `${message}.`);
        return;
      }
      case 409:
        // Already submitted (another tab, or a lost response): open that project.
        this.api.getDraft(draftId).subscribe({
          next: (draft) => {
            if (draft.submitted_project_id) {
              clearMirror(draftId);
              this.router.navigate(['/projects', draft.submitted_project_id], { state: { kind: 'new' } });
            } else {
              this.load();
            }
          },
          error: () => this.router.navigate(['/history']),
        });
        return;
      case 410:
        // Expired: reopening resets the same draft and restores the local copy.
        this.load();
        this.saveError.set('Your draft had expired, so we reopened it. Please check your answers and submit again.');
        return;
      case 422: {
        const message = this.messageFor(err, 'Please finish the wizard first.');
        const step = this.stepForMissing(message);
        if (step) {
          this.editStep(step);
        }
        this.saveError.set(message);
        return;
      }
      case 429:
        // The PATCH (save) or the submit itself was rate limited.
        this.saveError.set("You're doing that a lot — please wait a minute and try again.");
        return;
      case 503:
        this.saveError.set(
          this.messageFor(err, "We can't take new sites right now. Your answers are saved, please try again in a few minutes."),
        );
        return;
      default:
        this.saveError.set(this.messageFor(err, "We couldn't create your site. Please try again."));
    }
  }

  /** First wizard step named in the submit route's "(missing: a, b)" 422. */
  private stepForMissing(message: string): StepId | null {
    const list = /\(missing: ([^)]*)\)/.exec(message)?.[1];
    if (!list) {
      return null;
    }
    const fields = list.split(',').map((f) => f.trim());
    const owners: Record<string, StepId> = {
      business_name: 'basics',
      industry: 'basics',
      description: 'basics',
      services: 'services',
      style_card: 'style',
    };
    const step = this.steps.find((s) => fields.some((f) => owners[f] === s.id));
    return step?.id ?? null;
  }

  private goTo(index: number): void {
    const bounded = Math.max(0, Math.min(index, this.steps.length - 1));
    this.stepIndex.set(bounded);
    this.errors.set({});
    this.saveError.set('');
    this.announcement.set(`Step ${bounded + 1} of ${this.steps.length}: ${this.steps[bounded].title}`);
    setTimeout(() => this.heading()?.nativeElement.focus());
  }

  /** First step that was never saved, has unsaved edits or is invalid;
   * the review step once everything is in. */
  private resumeIndex(answers: NewSiteAnswers): number {
    const index = this.steps.findIndex(
      (s) =>
        s.id !== 'review' &&
        (this.unsaved.has(s.id) || !isStepSaved(s.id, answers) || Object.keys(validateStep(s.id, this.form)).length > 0),
    );
    return index >= 0 ? index : this.steps.length - 1;
  }

  private selectedIdFor(draft: DraftResponse, role: DraftImageRole): string | null {
    return (role === 'logo' ? draft.selected_logo_id : draft.selected_hero_id) ?? null;
  }

  /** Resets steps 6-7 from the draft: a selection = "Upload" with its
   * thumbnail fetched (bearer-token route, so a blob URL); none = "after I buy". */
  private applyDraftImages(draft: DraftResponse): void {
    for (const role of IMAGE_ROLES) {
      this.revokeThumb(role);
      const selectedId = this.selectedIdFor(draft, role);
      this.patchImage(role, { ...emptyImageState(), choice: selectedId ? 'upload' : 'later', selectedId });
      if (!selectedId) {
        continue;
      }
      this.api.getDraftImageBlob(draft.draft_id, selectedId).subscribe({
        next: (blob) => {
          // Skip if the selection changed (Replace, reload) or we're gone.
          const state = this.images()[role];
          if (this.destroyed || state.selectedId !== selectedId || state.thumbUrl) {
            return;
          }
          this.patchImage(role, { thumbUrl: URL.createObjectURL(blob) });
        },
        // No thumbnail is fine: the step still shows "Uploaded".
        error: () => undefined,
      });
    }
  }

  private patchImage(role: DraftImageRole, patch: Partial<BrandImageState>): void {
    this.images.update((all) => ({ ...all, [role]: { ...all[role], ...patch } }));
  }

  private revokeThumb(role: DraftImageRole): void {
    const url = this.images()[role].thumbUrl;
    if (url) {
      URL.revokeObjectURL(url);
      this.patchImage(role, { thumbUrl: null });
    }
  }

  private focusFirstInvalid(): void {
    setTimeout(() => {
      const el = this.body()?.nativeElement.querySelector<HTMLElement>('[aria-invalid="true"]');
      const target = el?.matches('fieldset') ? el.querySelector<HTMLElement>('input') : el;
      target?.focus();
    });
  }

  private messageFor(err: HttpErrorResponse, fallback: string): string {
    const detail = err.error?.detail;
    if (typeof detail === 'string') {
      return detail;
    }
    // 422 from PATCH: pydantic's error list.
    if (Array.isArray(detail) && typeof detail[0]?.msg === 'string') {
      return detail[0].msg.replace(/^Value error, /, '');
    }
    return fallback;
  }
}
