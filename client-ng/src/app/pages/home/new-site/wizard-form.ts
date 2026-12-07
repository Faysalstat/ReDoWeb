import {
  DraftContactInfo,
  DraftPageKey,
  NewSiteAnswers,
  SiteGoal,
  StyleCardKey,
} from '../../../core/redowebs-api.models';
import { NEW_SITE_MIRROR_PREFIX } from '../../../core/new-site-mirror';

/** The "Design a new website" wizard's form state, its per-step validation
 * and the server payload each step saves. Limits mirror backend
 * schemas/draft.py (NewSiteAnswers); the backend re-validates every PATCH. */

export type StepId = 'basics' | 'services' | 'pages' | 'style' | 'contact' | 'logo' | 'hero' | 'domain' | 'review';

export interface WizardStep {
  id: StepId;
  title: string;
  /** Disabled steps are skipped by Back/Next and the progress bar. */
  enabled: boolean;
}

export const WIZARD_STEPS: readonly WizardStep[] = [
  { id: 'basics', title: 'Business basics', enabled: true },
  { id: 'services', title: 'Services', enabled: true },
  { id: 'pages', title: 'Pages', enabled: true },
  { id: 'style', title: 'Style', enabled: true },
  { id: 'contact', title: 'Contact', enabled: true },
  { id: 'logo', title: 'Logo', enabled: true },
  { id: 'hero', title: 'Hero image', enabled: true },
  { id: 'domain', title: 'Domain', enabled: true },
  { id: 'review', title: 'Review', enabled: true },
];

export const LIMITS = {
  businessName: 120,
  description: 500,
  audience: 300,
  ctaText: 60,
  serviceTitle: 80,
  serviceDescription: 300,
  maxServices: 8,
  customPage: 60,
  maxColors: 3,
  styleNotes: 500,
  phone: 40,
  email: 254,
  address: 300,
  hours: 200,
  maxSocialLinks: 8,
  socialLink: 300,
  domain: 253,
} as const;

export const GOALS: readonly { key: SiteGoal; label: string; cta: string }[] = [
  { key: 'book', label: 'Get bookings', cta: 'Book now' },
  { key: 'call', label: 'Get phone calls', cta: 'Call us' },
  { key: 'buy', label: 'Sell products', cta: 'Shop now' },
  { key: 'visit', label: 'Get visitors in the door', cta: 'Visit us' },
  { key: 'contact', label: 'Get enquiries', cta: 'Get in touch' },
];

/** Home is always on and not listed. */
export const PAGE_OPTIONS: readonly { key: DraftPageKey; label: string }[] = [
  { key: 'about', label: 'About' },
  { key: 'services', label: 'Services' },
  { key: 'contact', label: 'Contact' },
  { key: 'faq', label: 'FAQ' },
  { key: 'gallery', label: 'Gallery' },
  { key: 'pricing', label: 'Pricing' },
  { key: 'team', label: 'Team' },
  { key: 'testimonials', label: 'Testimonials' },
];

export interface ServiceRow {
  title: string;
  description: string;
}

/** Strings instead of nulls so inputs bind directly. */
export interface WizardForm {
  business_name: string;
  industry: string;
  description: string;
  audience: string;
  goal: SiteGoal | '';
  cta_text: string;
  services: ServiceRow[];
  pages: DraftPageKey[];
  custom_page: string;
  style_card: StyleCardKey | '';
  colors: string[];
  style_notes: string;
  phone: string;
  email: string;
  address: string;
  hours: string;
  /** One URL per line. */
  social_links: string;
  contact_later: boolean;
  domain: string;
}

export type StepErrors = Record<string, string>;

export function emptyForm(): WizardForm {
  return {
    business_name: '',
    industry: '',
    description: '',
    audience: '',
    goal: '',
    cta_text: '',
    services: [{ title: '', description: '' }],
    pages: ['home'],
    custom_page: '',
    style_card: '',
    colors: [],
    style_notes: '',
    phone: '',
    email: '',
    address: '',
    hours: '',
    social_links: '',
    contact_later: false,
    domain: '',
  };
}

export function formFromAnswers(a: NewSiteAnswers): WizardForm {
  const form = emptyForm();
  const contact = a.contact ?? {};
  return {
    ...form,
    business_name: a.business_name ?? '',
    industry: a.industry ?? '',
    description: a.description ?? '',
    audience: a.audience ?? '',
    goal: a.goal ?? '',
    cta_text: a.cta_text ?? '',
    services: a.services?.length
      ? a.services.map((s) => ({ title: s.title ?? '', description: s.description ?? '' }))
      : form.services,
    pages: Array.from(new Set<DraftPageKey>(['home', ...(a.pages ?? [])])),
    custom_page: a.custom_page ?? '',
    style_card: a.style_card ?? '',
    colors: a.colors ?? [],
    style_notes: a.style_notes ?? '',
    phone: contact.phone ?? '',
    email: contact.email ?? '',
    address: contact.address ?? '',
    hours: contact.hours ?? '',
    social_links: (contact.social_links ?? []).join('\n'),
    contact_later: a.contact_later ?? false,
    domain: a.domain ?? '',
  };
}

/** Empty -> null, which the backend treats as "remove this key". */
function text(value: string): string | null {
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function socialLinks(value: string): string[] {
  return value
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

function filledServices(form: WizardForm): ServiceRow[] {
  return form.services.filter((s) => s.title.trim() || s.description.trim());
}

/** The keys one step owns, as sent to PATCH /drafts/{id}. */
export function stepPayload(step: StepId, form: WizardForm): NewSiteAnswers {
  switch (step) {
    case 'basics':
      return {
        business_name: text(form.business_name),
        industry: text(form.industry),
        description: text(form.description),
        audience: text(form.audience),
        goal: form.goal || null,
        cta_text: text(form.cta_text),
      };
    case 'services': {
      const services = filledServices(form).map((s) => ({ title: s.title.trim(), description: text(s.description) }));
      return { services: services.length ? services : null };
    }
    case 'pages':
      return { pages: form.pages, custom_page: text(form.custom_page) };
    case 'style':
      return {
        style_card: form.style_card || null,
        colors: form.colors.length ? form.colors.map((c) => c.toUpperCase()) : null,
        style_notes: text(form.style_notes),
      };
    case 'contact': {
      // "I'll change them later" sends no contact details; the backend fills
      // every blank one with an obvious placeholder (FR-P2-15).
      if (form.contact_later) {
        return { contact: null, contact_later: true };
      }
      const links = socialLinks(form.social_links);
      const contact: DraftContactInfo = {
        phone: text(form.phone),
        email: text(form.email),
        address: text(form.address),
        hours: text(form.hours),
        social_links: links.length ? links : null,
      };
      const any = Object.values(contact).some((v) => v !== null);
      // contact_later is always sent (false too) so the step counts as saved.
      return { contact: any ? contact : null, contact_later: false };
    }
    case 'domain':
      return { domain: form.domain.trim() ? normalizeDomain(form.domain) : null };
    default:
      return {};
  }
}

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const URL_RE = /^https?:\/\/[^\s<>"']+$/i;
const HOST_LABEL_RE = /^(?!-)[a-z0-9-]{1,63}(?<!-)$/;

/** Same rules as the backend's normalize_domain(); throws on bad input. */
export function normalizeDomain(value: string): string {
  const host = value.trim().toLowerCase().replace(/\.+$/, '');
  if (!host || host.length > LIMITS.domain || !host.includes('.') || !host.split('.').every((l) => HOST_LABEL_RE.test(l))) {
    throw new Error('Please enter a domain like example.com (no http:// or path)');
  }
  if (/^\d+$/.test(host.split('.').pop() ?? '')) {
    throw new Error('Please enter a domain name, not an IP address');
  }
  return host;
}

function tooLong(errors: StepErrors, key: string, value: string, max: number, label: string): void {
  if (value.trim().length > max) {
    errors[key] = `${label} can be at most ${max} characters.`;
  }
}

/** Field errors for one step, keyed by field id. Empty = OK to go Next. */
export function validateStep(step: StepId, form: WizardForm): StepErrors {
  const errors: StepErrors = {};
  switch (step) {
    case 'basics':
      if (!form.business_name.trim()) errors['business_name'] = 'Please enter your business name.';
      if (!form.industry) errors['industry'] = 'Please pick the industry closest to yours.';
      if (!form.description.trim()) errors['description'] = 'Please describe your business in one line.';
      tooLong(errors, 'business_name', form.business_name, LIMITS.businessName, 'Business name');
      tooLong(errors, 'description', form.description, LIMITS.description, 'Description');
      tooLong(errors, 'audience', form.audience, LIMITS.audience, 'Who it serves');
      tooLong(errors, 'cta_text', form.cta_text, LIMITS.ctaText, 'Button text');
      break;
    case 'services': {
      const filled = filledServices(form);
      if (!filled.length) errors['services'] = 'Add at least one service or offering.';
      if (filled.length > LIMITS.maxServices) errors['services'] = `You can add up to ${LIMITS.maxServices} services.`;
      form.services.forEach((s, i) => {
        if (!s.title.trim() && s.description.trim()) errors[`service-title-${i}`] = 'Please give this service a title.';
        tooLong(errors, `service-title-${i}`, s.title, LIMITS.serviceTitle, 'Title');
        tooLong(errors, `service-description-${i}`, s.description, LIMITS.serviceDescription, 'Description');
      });
      break;
    }
    case 'pages':
      tooLong(errors, 'custom_page', form.custom_page, LIMITS.customPage, 'Page name');
      break;
    case 'style':
      if (!form.style_card) errors['style_card'] = 'Please pick a style.';
      if (form.colors.length > LIMITS.maxColors) errors['colors'] = `Pick up to ${LIMITS.maxColors} colours.`;
      if (form.colors.some((c) => !/^#[0-9A-Fa-f]{6}$/.test(c))) errors['colors'] = 'Colours must be hex values like #1A2B3C.';
      tooLong(errors, 'style_notes', form.style_notes, LIMITS.styleNotes, 'Notes');
      break;
    case 'contact': {
      if (form.contact_later) break;
      if (form.email.trim() && !EMAIL_RE.test(form.email.trim())) errors['email'] = 'Please enter a valid email address.';
      tooLong(errors, 'phone', form.phone, LIMITS.phone, 'Phone');
      tooLong(errors, 'email', form.email, LIMITS.email, 'Email');
      tooLong(errors, 'address', form.address, LIMITS.address, 'Address');
      tooLong(errors, 'hours', form.hours, LIMITS.hours, 'Opening hours');
      const links = socialLinks(form.social_links);
      if (links.length > LIMITS.maxSocialLinks) {
        errors['social_links'] = `Add up to ${LIMITS.maxSocialLinks} links.`;
      } else if (links.some((l) => l.length > LIMITS.socialLink || !URL_RE.test(l))) {
        errors['social_links'] = 'Each link must start with http:// or https://.';
      }
      break;
    }
    case 'domain':
      if (form.domain.trim()) {
        try {
          normalizeDomain(form.domain);
        } catch (err) {
          errors['domain'] = (err as Error).message;
        }
      }
      break;
  }
  return errors;
}

/** Has this step ever been saved to the server? Used to resume a draft at
 * the first step that is unsaved or invalid. The domain step can't be told
 * apart from "skipped", so a resumed draft without a domain lands on it. */
export function isStepSaved(step: StepId, a: NewSiteAnswers): boolean {
  switch (step) {
    case 'basics':
      return !!a.business_name;
    case 'services':
      return !!a.services?.length;
    case 'pages':
      return Array.isArray(a.pages);
    case 'style':
      return !!a.style_card;
    case 'contact':
      return a.contact_later !== undefined && a.contact_later !== null;
    case 'domain':
      return !!a.domain;
    default:
      return true;
  }
}

// --- Steps 6-7: logo and hero (R2, FR-P2-54) ----------------------------------
//
// These answers aren't in NewSiteAnswers: an upload is the draft's
// selected_logo / selected_hero (POST /drafts/{id}/upload selects it), and
// "Create with AI after I buy" is simply nothing selected. The server can't
// record "after I buy" as a choice of its own, so it is the default whenever
// nothing is uploaded. Picking it after an upload removes the upload
// (DELETE /drafts/{id}/selection/{role}).

export type ImageChoice = 'upload' | 'later';

export interface BrandImageState {
  choice: ImageChoice;
  /** The draft's selected_{role}_id (`upload-{role}`), null = after I buy. */
  selectedId: string | null;
  /** Object URL of the thumbnail; the wizard revokes it. */
  thumbUrl: string | null;
  uploading: boolean;
  /** Removing the upload ("Create with AI after I buy" picked after one). */
  removing: boolean;
  /** Inline upload error (type/size/server). */
  error: string;
}

export function emptyImageState(): BrandImageState {
  return { choice: 'later', selectedId: null, thumbUrl: null, uploading: false, removing: false, error: '' };
}

/** Same as backend brand_assets_service / drafts.py: PNG, JPEG or WEBP
 * (SVG rejected on purpose), 5 MB. The backend re-checks the real format. */
export const IMAGE_ACCEPT = 'image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp';
const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp'];
const IMAGE_EXT_RE = /\.(png|jpe?g|webp)$/i;
export const IMAGE_MAX_BYTES = 5 * 1024 * 1024;

/** The "later" option's label per role. The hero has no AI option any
 * more (AI hero images were removed, T11.1): it keeps a colour gradient. */
export const LATER_OPTION: Record<'logo' | 'hero', string> = {
  logo: 'Create with AI after I buy',
  hero: 'Use a colour gradient',
};

export function imageLabel(role: 'logo' | 'hero'): string {
  return role === 'logo' ? 'Logo' : 'Hero image';
}

/** Client-side pre-check of a picked file; '' = OK to upload. */
export function checkImageFile(file: File, role: 'logo' | 'hero'): string {
  const typeOk = file.type ? IMAGE_TYPES.includes(file.type) : IMAGE_EXT_RE.test(file.name);
  if (!typeOk) {
    return `${imageLabel(role)}: please choose a PNG, JPG or WEBP image.`;
  }
  if (file.size > IMAGE_MAX_BYTES) {
    return `${imageLabel(role)}: the file is larger than 5 MB.`;
  }
  if (file.size === 0) {
    return `${imageLabel(role)}: the file is empty.`;
  }
  return '';
}

/** Next on a logo/hero step: "after I buy" or a finished upload. */
export function validateImageStep(state: BrandImageState, role: 'logo' | 'hero' = 'logo'): StepErrors {
  if (state.uploading) {
    return { image: 'Please wait for the upload to finish.' };
  }
  if (state.removing) {
    return { image: 'Please wait while we remove the uploaded image.' };
  }
  if (state.choice === 'upload' && !state.selectedId) {
    return { image: `Please choose an image to upload, or pick "${LATER_OPTION[role]}".` };
  }
  return {};
}

// --- localStorage mirror (FR-P2-3) -----------------------------------------
//
// Every edit is mirrored to localStorage, keyed by draft id, so closing the
// tab mid-step loses nothing. Rule on reopen: the server draft wins, unless
// this browser has edits newer than its last successful save (editedAt >
// syncedAt) or the server draft is empty, in which case the local copy is
// restored (unsaved steps are then saved again on Next). There is no server
// timestamp to compare, so a newer save from another device is only beaten
// by unsaved local edits. Storage can be blocked: every access is wrapped.

const MIRROR_PREFIX = NEW_SITE_MIRROR_PREFIX;

interface MirrorEntry {
  form: WizardForm;
  editedAt: number;
  syncedAt: number;
}

function readMirror(draftId: string): MirrorEntry | null {
  try {
    const raw = localStorage.getItem(MIRROR_PREFIX + draftId);
    return raw ? (JSON.parse(raw) as MirrorEntry) : null;
  } catch {
    return null;
  }
}

function writeMirror(draftId: string, entry: MirrorEntry): void {
  try {
    localStorage.setItem(MIRROR_PREFIX + draftId, JSON.stringify(entry));
  } catch {
    // storage full or blocked; the server draft still has the saved steps
  }
}

/** The form to show on open: the server's, or the local copy if newer. An
 * empty server draft (new, or reset after expiring; same id) also takes the
 * local copy, so an expired draft's answers come back. */
export function restoreForm(draftId: string, serverForm: WizardForm, serverEmpty: boolean): WizardForm {
  const local = readMirror(draftId);
  if (local?.form && (serverEmpty || local.editedAt > local.syncedAt)) {
    return { ...serverForm, ...local.form };
  }
  return serverForm;
}

/** `unsaved`: the form has edits the server doesn't have yet (in any step).
 * Only a fully saved form moves syncedAt forward. */
export function mirrorForm(draftId: string, form: WizardForm, unsaved: boolean): void {
  const now = Date.now();
  const syncedAt = unsaved ? (readMirror(draftId)?.syncedAt ?? 0) : now;
  writeMirror(draftId, { form, editedAt: now, syncedAt });
}

/** Drops the mirror once the draft is submitted. Sign-out drops every
 * entry (core/new-site-mirror.ts). */
export function clearMirror(draftId: string): void {
  try {
    localStorage.removeItem(MIRROR_PREFIX + draftId);
  } catch {
    // nothing to clean
  }
}
