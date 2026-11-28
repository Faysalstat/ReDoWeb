/** localStorage key prefix of the "Design a new website" wizard's local
 * mirror (pages/home/new-site/wizard-form.ts), one entry per draft id. In
 * core so AuthService can drop every entry on sign-out: they hold the
 * wizard's answers, contact details included. */
export const NEW_SITE_MIRROR_PREFIX = 'redowebs_new_site_draft:';

/** Removes every wizard mirror entry in this browser. Storage can be
 * blocked, so every access is wrapped. */
export function clearAllNewSiteMirrors(): void {
  try {
    const keys: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key?.startsWith(NEW_SITE_MIRROR_PREFIX)) {
        keys.push(key);
      }
    }
    for (const key of keys) {
      localStorage.removeItem(key);
    }
  } catch {
    // nothing to clean
  }
}
