import { Component, HostListener, computed, inject, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router, RouterLink, RouterLinkActive } from '@angular/router';
import { ArrowRight, ChevronDown, Coins, LayoutDashboard, LogOut, LucideAngularModule, Menu, Shield, X } from 'lucide-angular';
import { filter, map } from 'rxjs';

import { AuthService } from '../core/auth.service';
import { WalletService } from '../core/wallet.service';
import { readLastProjectId } from '../shared/design/last-project';
import { LogoComponent } from '../shared/components/logo.component';
import { UiButton } from '../shared/ui/button.directive';

/** Blueprint §6.3 navbar. Only links to pages that exist; "View My Redesign"
 * reopens the last project submitted from this browser. */
@Component({
  selector: 'app-navbar',
  standalone: true,
  imports: [RouterLink, RouterLinkActive, LucideAngularModule, LogoComponent, UiButton],
  template: `
    <nav class="fixed top-0 left-0 right-0 z-50 border-b border-border/50 bg-background/90 backdrop-blur-xl">
      <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div class="flex items-center justify-between h-16">
          <a routerLink="/" class="flex items-center shrink-0" aria-label="ReDoWebs home"><app-logo size="md" /></a>

          <div class="hidden lg:flex items-center gap-8">
            <a routerLink="/" fragment="hero" class="text-sm text-foreground hover:text-foreground/80 transition-colors">Redesign My Site</a>
            <a routerLink="/" fragment="how-it-works" class="text-sm text-foreground hover:text-foreground/80 transition-colors">How It Works</a>
            <a routerLink="/pricing" routerLinkActive="!text-primary" class="text-sm text-foreground hover:text-foreground/80 transition-colors">Pricing</a>
            @if (auth.isAuthenticated()) {
              <a routerLink="/history" routerLinkActive="!text-primary" class="text-sm text-foreground hover:text-foreground/80 transition-colors">History</a>
              <a routerLink="/settings/billing" routerLinkActive="!text-primary" class="text-sm text-foreground hover:text-foreground/80 transition-colors">Billing</a>
            }
          </div>

          <div class="hidden lg:flex items-center gap-3">
            @if (lastProjectId() && !onProject()) {
              <a
                uiButton
                size="sm"
                variant="outline"
                [routerLink]="['/projects', lastProjectId()]"
                class="gap-1 border-primary/40 text-foreground hover:bg-primary/10 hover:text-foreground"
              >
                View My Redesign <lucide-icon [img]="icons.ArrowRight" class="w-3 h-3" />
              </a>
            }
            @if (auth.isAuthenticated()) {
              @if (wallet.balance() !== null) {
                @let b = wallet.balance()!;
                <a
                  routerLink="/checkout"
                  title="Buy credits"
                  class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full border text-xs font-semibold transition-colors"
                  [class]="b <= 1 ? 'border-red-500/30 bg-red-500/10 text-red-400 hover:bg-red-500/20' : 'border-primary/30 bg-primary/10 text-primary hover:bg-primary/20'"
                >
                  <lucide-icon [img]="icons.Coins" class="w-3.5 h-3.5" /> {{ b }} credit{{ b === 1 ? '' : 's' }}
                </a>
              }
              <div class="relative" data-profile-menu>
                <button
                  type="button"
                  class="inline-flex items-center gap-1.5 rounded-full border border-border/60 bg-muted/40 pl-1 pr-2 py-1 text-foreground hover:bg-muted transition-colors"
                  (click)="profileOpen.set(!profileOpen())"
                  [attr.aria-expanded]="profileOpen()"
                  aria-haspopup="menu"
                  aria-label="Profile menu"
                >
                  <span class="flex h-7 w-7 items-center justify-center rounded-full bg-primary text-xs font-semibold text-white uppercase">
                    {{ initial() }}
                  </span>
                  <lucide-icon [img]="icons.ChevronDown" class="w-3.5 h-3.5 transition-transform" [class.rotate-180]="profileOpen()" />
                </button>
                @if (profileOpen()) {
                  <div
                    role="menu"
                    class="absolute right-0 mt-2 w-60 overflow-hidden rounded-lg border border-border bg-background shadow-xl"
                    (click)="profileOpen.set(false)"
                  >
                    <div class="px-3 py-2.5 border-b border-border/60">
                      <p class="text-xs text-muted-foreground">Signed in as</p>
                      <p class="text-sm text-foreground truncate" [title]="auth.currentUser()?.email ?? ''">{{ auth.currentUser()?.email }}</p>
                    </div>
                    <div class="py-1">
                      <a role="menuitem" routerLink="/history" class="flex items-center gap-2 px-3 py-2 text-sm text-foreground hover:bg-muted">
                        <lucide-icon [img]="icons.LayoutDashboard" class="w-4 h-4" /> Dashboard
                      </a>
                      @if (auth.currentUser()?.is_admin) {
                        <a role="menuitem" routerLink="/admin" class="flex items-center gap-2 px-3 py-2 text-sm text-foreground hover:bg-muted">
                          <lucide-icon [img]="icons.Shield" class="w-4 h-4" /> Admin
                        </a>
                      }
                    </div>
                    <div class="py-1 border-t border-border/60">
                      <button role="menuitem" type="button" (click)="logout()" class="flex w-full items-center gap-2 px-3 py-2 text-sm text-red-400 hover:bg-red-500/10">
                        <lucide-icon [img]="icons.LogOut" class="w-4 h-4" /> Log out
                      </button>
                    </div>
                  </div>
                }
              </div>
            } @else {
              <a uiButton variant="ghost" size="sm" routerLink="/login" class="text-foreground hover:text-foreground hover:bg-muted">Sign In</a>
              <a uiButton size="sm" routerLink="/login" class="bg-primary hover:bg-primary/90 text-white">Get Started</a>
            }
          </div>

          <button
            type="button"
            class="lg:hidden text-foreground p-1"
            (click)="open.set(!open())"
            [attr.aria-expanded]="open()"
            aria-label="Menu"
          >
            <lucide-icon [img]="open() ? icons.X : icons.Menu" class="w-5 h-5" />
          </button>
        </div>
      </div>

      <!-- Mobile menu -->
      <div
        class="lg:hidden grid transition-all duration-200"
        [class]="open() ? 'grid-rows-[1fr] opacity-100 border-t border-border/50' : 'grid-rows-[0fr] opacity-0 pointer-events-none'"
      >
        <div class="overflow-hidden bg-background/95 backdrop-blur-xl">
          <div class="px-4 py-4 space-y-3" (click)="open.set(false)">
            <a routerLink="/" fragment="hero" class="block text-sm text-muted-foreground hover:text-foreground">Redesign My Site</a>
            <a routerLink="/" fragment="how-it-works" class="block text-sm text-muted-foreground hover:text-foreground">How It Works</a>
            <a routerLink="/pricing" routerLinkActive="!text-primary" class="block text-sm text-muted-foreground hover:text-foreground">Pricing</a>
            @if (lastProjectId() && !onProject()) {
              <a [routerLink]="['/projects', lastProjectId()]" class="block text-sm text-primary hover:text-primary/80">View My Redesign</a>
            }
            @if (auth.isAuthenticated()) {
              <a routerLink="/history" routerLinkActive="!text-primary" class="block text-sm text-muted-foreground hover:text-foreground">History</a>
              <a routerLink="/settings/billing" routerLinkActive="!text-primary" class="block text-sm text-muted-foreground hover:text-foreground">Billing</a>
              @if (wallet.balance() !== null) {
                <a routerLink="/checkout" class="block text-sm text-muted-foreground hover:text-foreground">
                  {{ wallet.balance() }} credit{{ wallet.balance() === 1 ? '' : 's' }} · Buy more
                </a>
              }
              @if (auth.currentUser()?.is_admin) {
                <a routerLink="/admin" class="block text-sm text-muted-foreground hover:text-foreground">Admin</a>
              }
              <a uiButton size="sm" routerLink="/history" class="w-full bg-primary text-white">Dashboard</a>
              <button type="button" (click)="logout()" class="flex w-full items-center justify-center gap-2 text-sm text-red-400 hover:text-red-300 py-1">
                <lucide-icon [img]="icons.LogOut" class="w-4 h-4" /> Log out
              </button>
            } @else {
              <div class="flex gap-2">
                <a uiButton variant="outline" size="sm" routerLink="/login" class="flex-1">Sign In</a>
                <a uiButton size="sm" routerLink="/login" class="flex-1 bg-primary text-white">Get Started</a>
              </div>
            }
          </div>
        </div>
      </div>
    </nav>
  `,
})
export class NavbarComponent {
  protected readonly icons = { ArrowRight, ChevronDown, Coins, LayoutDashboard, LogOut, Menu, Shield, X };
  protected readonly auth = inject(AuthService);
  protected readonly wallet = inject(WalletService);
  protected readonly open = signal(false);
  protected readonly profileOpen = signal(false);
  protected readonly initial = computed(() => this.auth.currentUser()?.email?.charAt(0) || '?');

  private readonly router = inject(Router);

  /** Close the profile dropdown on any click outside it. */
  @HostListener('document:click', ['$event'])
  protected onDocumentClick(event: MouseEvent): void {
    if (!this.profileOpen()) return;
    const target = event.target as HTMLElement | null;
    if (!target?.closest('[data-profile-menu]')) this.profileOpen.set(false);
  }

  @HostListener('document:keydown.escape')
  protected onEscape(): void {
    this.profileOpen.set(false);
  }

  protected logout(): void {
    this.profileOpen.set(false);
    this.open.set(false);
    this.auth.logout();
    this.router.navigate(['/']);
  }
  private readonly url = toSignal(
    this.router.events.pipe(
      filter((e) => e instanceof NavigationEnd),
      map((e) => (e as NavigationEnd).urlAfterRedirects),
    ),
    { initialValue: this.router.url },
  );
  protected readonly onProject = computed(() => this.url().startsWith('/projects/'));
  protected readonly lastProjectId = computed(() => {
    this.url();
    return this.auth.isAuthenticated() ? readLastProjectId() : null;
  });
}
