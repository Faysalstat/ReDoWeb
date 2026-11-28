import { StyleCardKey } from '../../../core/redowebs-api.models';

export interface StyleCard {
  key: StyleCardKey;
  label: string;
  blurb: string;
  /** primary, secondary, accent: shown as swatches only. */
  palette: [string, string, string];
}

/** Static copy of the backend's STYLE_CARDS (app/ai/brief_blueprint.py).
 * The keys must match it exactly; the palettes are copied for the swatches,
 * but the backend stays the one that applies them. */
export const STYLE_CARDS: readonly StyleCard[] = [
  { key: 'modern', label: 'Modern', blurb: 'Confident and clean', palette: ['#2563EB', '#0F172A', '#38BDF8'] },
  { key: 'minimal', label: 'Minimal', blurb: 'Calm and quiet', palette: ['#111827', '#E5E7EB', '#6B7280'] },
  { key: 'bold', label: 'Bold', blurb: 'Energetic, high-contrast', palette: ['#DC2626', '#111827', '#FACC15'] },
  { key: 'elegant', label: 'Elegant', blurb: 'Refined and warm', palette: ['#1F2937', '#B08D57', '#F5F0E6'] },
  { key: 'playful', label: 'Playful', blurb: 'Friendly and cheerful', palette: ['#F97316', '#22C55E', '#FACC15'] },
];

export function styleCardLabel(key: string): string {
  return STYLE_CARDS.find((card) => card.key === key)?.label ?? key;
}
