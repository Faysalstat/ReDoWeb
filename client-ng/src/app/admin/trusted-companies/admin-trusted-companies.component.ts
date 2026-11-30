import { DatePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, OnDestroy, OnInit, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { API_BASE_URL } from '../../core/api-config';
import { ButtonComponent } from '../ui/button/button.component';
import { SpinnerComponent } from '../ui/spinner/spinner.component';
import { AdminApiService } from '../core/admin-api.service';
import { AdminTrustedCompanyRow } from '../core/admin-api.models';

interface CompanyDraft {
  name: string;
  sortOrder: number;
  logo: File | null;
  /** Object URL for a newly picked logo, shown in place of the saved one. */
  previewUrl: string | null;
}

/** Mirrors backend config trusted_logo_max_bytes; the server re-checks. */
const MAX_LOGO_BYTES = 2 * 1024 * 1024;
const ACCEPTED_TYPES = ['image/png', 'image/jpeg', 'image/webp'];

/** Admin CRUD for the footer's "Trusted by leading companies" strip. Logos
 * are re-encoded server-side (PNG/JPG/WEBP only, SVG refused). The strip is
 * hidden on the site while the list is empty. */
@Component({
  selector: 'app-admin-trusted-companies',
  standalone: true,
  imports: [FormsModule, DatePipe, ButtonComponent, SpinnerComponent],
  templateUrl: './admin-trusted-companies.component.html',
  // Dark box so the admin sees roughly how the logo reads on the footer.
  styles: [
    `
      .logo-box {
        width: 140px;
        height: 64px;
        padding: 8px;
        border-radius: var(--radius-sm);
        background: #0b0a12;
        display: flex;
        align-items: center;
        justify-content: center;
      }
      .logo-box img {
        max-width: 100%;
        max-height: 100%;
        object-fit: contain;
      }
    `,
  ],
})
export class AdminTrustedCompaniesComponent implements OnInit, OnDestroy {
  readonly companies = signal<AdminTrustedCompanyRow[]>([]);
  readonly loading = signal(true);
  readonly errorMessage = signal('');
  readonly savedMessage = signal('');
  readonly busyId = signal<string | null>(null);
  readonly drafts = signal<Record<string, CompanyDraft>>({});
  newCompany: CompanyDraft = this.emptyDraft();

  constructor(private readonly api: AdminApiService) {}

  ngOnInit(): void {
    this.load();
  }

  ngOnDestroy(): void {
    this.revokeAll();
  }

  logoSrc(company: AdminTrustedCompanyRow): string {
    return `${API_BASE_URL}${company.logo_url}`;
  }

  draft(id: string): CompanyDraft {
    return this.drafts()[id];
  }

  updateDraft(id: string, field: 'name' | 'sortOrder', value: string | number): void {
    const current = this.drafts()[id];
    this.drafts.set({ ...this.drafts(), [id]: { ...current, [field]: field === 'name' ? value : Number(value) } });
  }

  pickLogo(id: string, event: Event): void {
    const file = this.readFile(event);
    if (!file) return;
    const current = this.drafts()[id];
    if (current.previewUrl) URL.revokeObjectURL(current.previewUrl);
    this.drafts.set({ ...this.drafts(), [id]: { ...current, logo: file, previewUrl: URL.createObjectURL(file) } });
  }

  pickNewLogo(event: Event): void {
    const file = this.readFile(event);
    if (!file) return;
    if (this.newCompany.previewUrl) URL.revokeObjectURL(this.newCompany.previewUrl);
    this.newCompany = { ...this.newCompany, logo: file, previewUrl: URL.createObjectURL(file) };
  }

  create(form: HTMLFormElement): void {
    const name = this.newCompany.name.trim();
    if (!name) {
      this.errorMessage.set('Enter the company name.');
      return;
    }
    if (!this.newCompany.logo) {
      this.errorMessage.set('Choose a logo image.');
      return;
    }
    this.begin('new');
    this.api.createTrustedCompany(name, Math.floor(this.newCompany.sortOrder) || 0, this.newCompany.logo).subscribe({
      next: (row) => {
        if (this.newCompany.previewUrl) URL.revokeObjectURL(this.newCompany.previewUrl);
        this.newCompany = this.emptyDraft();
        form.reset();
        this.done(`Added "${row.name}".`);
      },
      error: (err) => this.failed(err, 'add the company'),
    });
  }

  save(company: AdminTrustedCompanyRow): void {
    const d = this.draft(company.id);
    const name = d.name.trim();
    if (!name) {
      this.errorMessage.set('The company name can’t be empty.');
      return;
    }
    this.begin(company.id);
    this.api.updateTrustedCompany(company.id, name, Math.floor(d.sortOrder) || 0, d.logo).subscribe({
      next: (row) => this.done(`Saved "${row.name}".`),
      error: (err) => this.failed(err, `save "${company.name}"`),
    });
  }

  remove(company: AdminTrustedCompanyRow): void {
    if (!confirm(`Remove "${company.name}" from the Trusted by strip? Its logo file is deleted too.`)) return;
    this.begin(company.id);
    this.api.deleteTrustedCompany(company.id).subscribe({
      next: () => this.done(`Removed "${company.name}".`),
      error: (err) => this.failed(err, `remove "${company.name}"`),
    });
  }

  private readFile(event: Event): File | null {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0] ?? null;
    if (!file) return null;
    this.errorMessage.set('');
    if (!ACCEPTED_TYPES.includes(file.type)) {
      this.errorMessage.set('Logos must be PNG, JPG or WEBP (SVG isn’t accepted).');
      input.value = '';
      return null;
    }
    if (file.size > MAX_LOGO_BYTES) {
      this.errorMessage.set('Logos must be 2 MB or smaller.');
      input.value = '';
      return null;
    }
    return file;
  }

  private emptyDraft(): CompanyDraft {
    return { name: '', sortOrder: 0, logo: null, previewUrl: null };
  }

  private begin(id: string): void {
    this.errorMessage.set('');
    this.savedMessage.set('');
    this.busyId.set(id);
  }

  private done(message: string): void {
    this.busyId.set(null);
    this.savedMessage.set(message);
    this.load();
  }

  private failed(err: HttpErrorResponse, action: string): void {
    this.busyId.set(null);
    const detail = err.error?.detail;
    this.errorMessage.set(typeof detail === 'string' ? detail : `Failed to ${action}.`);
  }

  private revokeAll(): void {
    for (const d of Object.values(this.drafts())) {
      if (d.previewUrl) URL.revokeObjectURL(d.previewUrl);
    }
  }

  private load(): void {
    this.loading.set(true);
    this.api.listTrustedCompanies().subscribe({
      next: (res) => {
        this.revokeAll();
        this.companies.set(res.items);
        const drafts: Record<string, CompanyDraft> = {};
        for (const c of res.items) {
          drafts[c.id] = { name: c.name, sortOrder: c.sort_order, logo: null, previewUrl: null };
        }
        this.drafts.set(drafts);
        this.loading.set(false);
      },
      error: () => {
        this.errorMessage.set('Failed to load companies.');
        this.loading.set(false);
      },
    });
  }
}
