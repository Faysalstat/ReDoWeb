import { HttpErrorResponse } from '@angular/common/http';
import { Component, ElementRef, OnInit, computed, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { AlertTriangle, ArrowLeft, ArrowRight, Loader2, LogIn, LucideAngularModule } from 'lucide-angular';

import { AuthService } from '../../../core/auth.service';
import { IndustryItem, NewSiteAnswers } from '../../../core/redowebs-api.models';
import { RedoWebsApiService } from '../../../core/redowebs-api.service';
import { WalletService } from '../../../core/wallet.service';
import { UiButton } from '../../../shared/ui/button.directive';
import { BasicsStepComponent } from './basics-step.component';
import { ContactStepComponent } from './contact-step.component';
import { DomainStepComponent } from './domain-step.component';
import { PagesStepComponent } from './pages-step.component';
import { ReviewStepComponent } from './review-step.component';
import { ServicesStepComponent } from './services-step.component';
import { StyleStepComponent } from './style-step.component';
import {
  StepErrors,
  StepId,
  WIZARD_STEPS,
  WizardForm,
  emptyForm,
  formFromAnswers,
  isStepSaved,
  mirrorForm,
  restoreForm,
  stepPayload,
  validateStep,
} from './wizard-form';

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
 * restore rule). Steps 6-7 (logo, hero) are T6.4; Submit is T6.5. */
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
    DomainStepComponent,
    ReviewStepComponent,
  ],
  templateUrl: './new-site-wizard.component.html',
})
export class NewSiteWizardComponent implements OnInit {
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

  protected readonly step = computed(() => this.steps[this.stepIndex()]);
  protected readonly hasErrors = computed(() => Object.keys(this.errors()).length > 0);
  protected readonly progress = computed(() => Math.round(((this.stepIndex() + 1) / this.steps.length) * 100));

  /** T6.5 sets this to true and implements submit(). */
  protected readonly submitAvailable = false;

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
        this.stepIndex.set(this.resumeIndex(answers));
        this.loading.set(false);
      },
      error: (err: HttpErrorResponse) => {
        this.loadError.set(this.messageFor(err, "We couldn't open your draft. Please try again."));
        this.loading.set(false);
      },
    });
  }

  /** Any input/change/click inside the step: keep the local mirror current. */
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
    if (this.saving()) {
      return;
    }
    if (step.id === 'review') {
      this.submit();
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
        this.saveError.set(this.messageFor(err, "We couldn't save this step. Please try again."));
      },
    });
  }

  /** Back never saves and never loses answers: they stay in `form`. */
  protected back(): void {
    if (this.stepIndex() > 0 && !this.saving()) {
      this.goTo(this.stepIndex() - 1);
    }
  }

  protected editStep(id: StepId): void {
    const index = this.steps.findIndex((s) => s.id === id);
    if (index >= 0) {
      this.goTo(index);
    }
  }

  /** Required steps still missing or invalid, for the review screen. */
  protected incompleteRequired(): { id: StepId; title: string }[] {
    return this.steps.filter((s) => REQUIRED_STEPS.includes(s.id) && Object.keys(validateStep(s.id, this.form)).length);
  }

  /** Stub for T6.5: it saves any unsaved step, then submitNewSite(draftId,
   * consent) -> clearMirror(draftId) -> wallet.refresh() -> /projects/:id.
   * Until then the Submit button stays disabled (submitAvailable). */
  protected submit(): void {
    if (!this.consent()) {
      this.errors.set({ consent: 'Please tick the box to confirm.' });
      this.focusFirstInvalid();
      return;
    }
    if (!this.submitAvailable) {
      return;
    }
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
