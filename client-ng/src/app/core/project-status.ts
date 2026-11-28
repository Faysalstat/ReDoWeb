import { signal } from '@angular/core';

import { BadgeVariant } from '../admin/ui/badge/badge.component';
import { ProjectKind } from './redowebs-api.models';

/** Shared mapping from raw backend `Project.status` strings to the UI's
 * 3-stage pipeline (crawl -> extract -> generate). Used by the generation
 * progress page (owns the live polling) and by History (status badge +
 * inline mini progress bar for in-progress rows) so both read the same
 * source of truth instead of duplicating this table. */
export type Stage =
  | 'idle'
  | 'crawling'
  | 'extracting'
  | 'generating'
  | 'awaiting_approval'
  | 'ready'
  | 'error';

export const STAGE_ORDER: Stage[] = ['crawling', 'extracting', 'generating'];

export const TERMINAL_STATUSES = new Set(['ready', 'failed', 'rejected']);

export const BACKEND_STATUS_TO_STAGE: Record<string, Stage> = {
  pending: 'crawling',
  crawling: 'crawling',
  crawled: 'extracting',
  extracting_blueprint: 'extracting',
  blueprint_ready: 'generating',
  generating: 'generating',
  // Not terminal -- polling keeps running so the UI can react once the user
  // approves or tops up (see docs/generation-cost-gate-plan.md).
  awaiting_cost_approval: 'awaiting_approval',
  ready: 'ready',
  failed: 'error',
  rejected: 'error',
};

const STATUS_LABELS: Record<string, string> = {
  pending: 'Queued',
  crawling: 'Crawling',
  crawled: 'Crawling',
  extracting_blueprint: 'Extracting',
  blueprint_ready: 'Generating',
  generating: 'Generating',
  awaiting_cost_approval: 'Awaiting approval',
  ready: 'Ready',
  failed: 'Failed',
  rejected: 'Rejected',
};

/** Phase 2 (PRD-phase2 FR-P2-25): a `kind === 'new'` project has no crawl.
 * The same statuses map to two stages, "Understanding your brief"
 * ('extracting', which `pending` joins) and "Generating". Every other kind
 * (or none) keeps the 3-stage redesign pipeline above, unchanged. */
export const NEW_SITE_STAGE_ORDER: Stage[] = ['extracting', 'generating'];

const NEW_SITE_STATUS_LABELS: Record<string, string> = {
  crawling: 'Understanding your brief',
  crawled: 'Understanding your brief',
  extracting_blueprint: 'Understanding your brief',
};

export function stageOrderFor(kind?: ProjectKind | null): Stage[] {
  return kind === 'new' ? NEW_SITE_STAGE_ORDER : STAGE_ORDER;
}

export function stageOf(status: string, kind?: ProjectKind | null): Stage {
  const stage = BACKEND_STATUS_TO_STAGE[status] ?? 'crawling';
  return kind === 'new' && stage === 'crawling' ? 'extracting' : stage;
}

export function isTerminal(status: string): boolean {
  return TERMINAL_STATUSES.has(status);
}

export function statusLabel(status: string, kind?: ProjectKind | null): string {
  if (kind === 'new' && NEW_SITE_STATUS_LABELS[status]) {
    return NEW_SITE_STATUS_LABELS[status];
  }
  return STATUS_LABELS[status] ?? status;
}

/** Rounded 0-100 progress percentage through the pipeline's stages. */
export function stagePercent(status: string, kind?: ProjectKind | null): number {
  const stage = stageOf(status, kind);
  const order = stageOrderFor(kind);
  if (stage === 'ready') {
    return 100;
  }
  if (stage === 'awaiting_approval') {
    // Paused between "extracting" and "generating" -- show progress as
    // extracting-just-finished rather than resetting to 0%.
    return Math.round(((order.indexOf('extracting') + 1) / order.length) * 100);
  }
  const idx = order.indexOf(stage);
  return idx < 0 ? 0 : Math.round(((idx + 1) / order.length) * 100);
}

/** Admin-set display labels from the `tiers` table, keyed by tier key --
 * filled once at startup by TierLabelService (GET /tiers). A signal, so any
 * template calling tierLabel() re-renders when the labels arrive. */
const tierLabels = signal<Record<string, string>>({});

export function setTierLabels(labels: Record<string, string>): void {
  tierLabels.set(labels);
}

/** Display label for a tier key: the admin-set label when known (an admin
 * can rename tiers on Tiers & pricing), else the capitalised key ("premium"
 * -> "Premium") -- e.g. before labels load, or for a tier that has since
 * been disabled (GET /tiers only lists enabled ones). */
export function tierLabel(key: string): string {
  const label = tierLabels()[key];
  if (label) {
    return label;
  }
  return key.length > 0 ? key.charAt(0).toUpperCase() + key.slice(1) : key;
}

export function statusBadgeVariant(status: string): BadgeVariant {
  if (status === 'ready') {
    return 'success';
  }
  if (status === 'failed' || status === 'rejected') {
    return 'danger';
  }
  return 'accent';
}
