import { Component, OnDestroy, inject, signal } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { Api } from './core/api';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive],
  template: `
    <div class="shell">
      <aside class="side">
        <div class="brand">
          <svg viewBox="0 0 32 32" width="22" height="22"><path d="M5 22l7-8 5 5 10-11" stroke="#338ced" stroke-width="3" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>
          <div><div class="brand-name">Quant Desk</div><div class="brand-sub">Binance market analytics</div></div>
        </div>
        <nav>
          @for (n of nav; track n.path) {
            <a [routerLink]="n.path" routerLinkActive="active">
              <span class="nav-title">{{ n.title }}</span>
              <span class="nav-sub">{{ n.sub }}</span>
            </a>
          }
        </nav>
        <div class="side-foot">
          @if (status(); as s) {
            <div class="badge" [class.live]="s.mode === 'live'" [class.warn]="s.mode === 'sim'">
              {{ s.mode === 'live' ? 'LIVE' : 'SIMULATED' }}
            </div>
            <div class="foot-line mono">{{ s.endpoint }}</div>
          } @else if (down()) {
            <div class="badge bad">API offline</div>
          }
          <a href="/api/docs" target="_blank" class="foot-line">API docs (OpenAPI) ↗</a>
        </div>
      </aside>
      <main>
        @if (status()?.mode === 'sim') {
          <div class="banner">
            <b>Simulated data.</b> Binance could not be reached from this network
            ({{ status()?.last_error || 'no endpoint reachable' }}), so the backend is serving synthetic
            data with identical shapes. It switches back to live data automatically when connectivity returns.
          </div>
        }
        <router-outlet />
      </main>
    </div>
  `,
  styles: [`
    .shell { display: grid; grid-template-columns: 220px 1fr; min-height: 100vh; }
    .side { background: #111; border-right: 1px solid var(--border); display: flex; flex-direction: column;
      position: sticky; top: 0; height: 100vh; }
    .brand { display: flex; gap: 10px; align-items: center; padding: 18px 16px 14px; }
    .brand-name { font-weight: 700; font-size: 15px; }
    .brand-sub { color: var(--ink-3); font-size: 11px; }
    nav { display: flex; flex-direction: column; padding: 6px 8px; gap: 2px; }
    nav a { display: flex; flex-direction: column; padding: 6px 10px; border-radius: 6px; color: var(--ink-2); }
    nav a:hover { background: #1a1a1a; color: var(--ink); }
    nav a.active { background: #1d2733; color: var(--ink); box-shadow: inset 2px 0 0 var(--accent); }
    .nav-title { font-weight: 600; font-size: 13px; }
    .nav-sub { font-size: 11px; color: var(--ink-3); }
    .side-foot { margin-top: auto; padding: 14px 16px; display: flex; flex-direction: column; gap: 6px; align-items: flex-start; }
    .foot-line { font-size: 11px; color: var(--ink-3); word-break: break-all; }
    main { min-width: 0; }
    .banner { background: #2a2210; border-bottom: 1px solid #5a4512; color: #f3d58a; padding: 8px 22px; font-size: 12px; }
    @media (max-width: 900px) { .shell { grid-template-columns: 1fr; } .side { position: static; height: auto; } }
  `],
})
export class App implements OnDestroy {
  private api = inject(Api);
  status = signal<any>(null);
  down = signal(false);
  nav = [
    { path: '/overview', title: 'Market Overview', sub: 'Breadth, volume, movers' },
    { path: '/asset', title: 'Asset Analytics', sub: 'Candles, indicators, funding' },
    { path: '/live', title: 'Live Microstructure', sub: 'Order book, tape, impact' },
    { path: '/futures', title: 'Futures & Carry', sub: 'Basis, funding, open interest' },
    { path: '/risk', title: 'Portfolio Risk', sub: 'VaR, correlation, scenarios' },
    { path: '/cta', title: 'Trend Portfolio (CTA)', sub: 'Vol-targeted trend following' },
    { path: '/blotter', title: 'Paper Blotter & P&L', sub: 'Fills, lots, attribution' },
    { path: '/backtest', title: 'Single-Asset Backtest', sub: 'Signals, P&L, drawdown' },
    { path: '/ticks', title: 'Tick Data', sub: 'Order flow, impact, vol signature' },
    { path: '/quality', title: 'Data Quality', sub: 'Pipeline runs, validation' },
  ];
  private timer = setInterval(() => this.poll(), 20_000);

  constructor() { this.poll(); }

  private poll() {
    this.api.get('/system/status').subscribe({
      next: (s) => { this.status.set(s); this.down.set(false); },
      error: () => { this.status.set(null); this.down.set(true); },
    });
  }

  ngOnDestroy() { clearInterval(this.timer); }
}
