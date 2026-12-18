import { Component, OnDestroy, computed, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { Api } from '../core/api';
import { Chart, DOWN, UP, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, compact, pct } from '../core/fmt';
import { Kpi, Panel } from '../core/ui';

type SortKey = 'quote_volume' | 'change_pct' | 'range_pct' | 'spread_bps' | 'trades' | 'symbol';

@Component({
  selector: 'app-overview',
  imports: [Chart, Kpi, Panel, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Market Overview</h1>
        <p>24h snapshot of Binance spot USDT pairs, excluding stablecoins and leveraged tokens. Refreshes every 15s. Click any row to open the asset.</p>
      </div>
      <span class="spacer"></span>
      @if (data(); as d) { <span class="badge">source: {{ d.source }}</span> }
    </div>
    @if (error()) { <div class="error">{{ error() }}</div> }
    @if (data(); as d) {
      <div class="kpis">
        <app-kpi label="BTC / USDT" [value]="(d.btc?.last | price)" [sub]="pctOf(d.btc?.change_pct)" [polarity]="d.btc?.change_pct" />
        <app-kpi label="ETH / USDT" [value]="(d.eth?.last | price)" [sub]="pctOf(d.eth?.change_pct)" [polarity]="d.eth?.change_pct" />
        <app-kpi label="24h quote volume" [value]="compactUsd(d.total_quote_volume)" [hint]="d.pairs + ' pairs'" />
        <app-kpi label="Breadth (adv / dec)" [value]="d.advancers + ' / ' + d.decliners"
                 [sub]="breadthPct()" [polarity]="d.advancers - d.decliners" />
        <app-kpi label="Vol-weighted 24h move" [value]="pctOf(d.volume_weighted_change_pct)" [polarity]="d.volume_weighted_change_pct"
                 hint="top pairs, weighted by volume" />
        <app-kpi label="Top-10 volume share" [value]="(d.top10_share | pct:1:false)" [hint]="'HHI ' + (d.hhi | num:3)" />
      </div>

      <div class="grid g-2-1">
        <app-panel title="24h move vs. liquidity" subtitle="top 25 pairs by quote volume">
          <app-chart [options]="moveChart()" height="300px" (chartClick)="open($event.name)" />
        </app-panel>
        <app-panel title="Top movers" subtitle="pairs with at least $5M of 24h volume">
          <div class="movers">
            <div>
              <div class="mv-head up">Gainers</div>
              @for (t of d.gainers; track t.symbol) {
                <div class="mv-row" (click)="open(t.symbol)"><span>{{ base(t.symbol) }}</span><span class="mono up">{{ pctOf(t.change_pct) }}</span></div>
              }
            </div>
            <div>
              <div class="mv-head down">Losers</div>
              @for (t of d.losers; track t.symbol) {
                <div class="mv-row" (click)="open(t.symbol)"><span>{{ base(t.symbol) }}</span><span class="mono down">{{ pctOf(t.change_pct) }}</span></div>
              }
            </div>
          </div>
        </app-panel>
      </div>

      <app-panel title="Most liquid pairs" [subtitle]="'top ' + d.top.length + ' by 24h quote volume'">
        <div class="table-wrap">
          <table>
            <thead><tr>
              <th class="sortable" (click)="sortBy('symbol')">Pair {{ arrow('symbol') }}</th>
              <th>Last</th>
              <th class="sortable" (click)="sortBy('change_pct')">24h % {{ arrow('change_pct') }}</th>
              <th>24h high</th><th>24h low</th>
              <th class="sortable" (click)="sortBy('range_pct')">Range % {{ arrow('range_pct') }}</th>
              <th class="sortable" (click)="sortBy('quote_volume')">Quote vol {{ arrow('quote_volume') }}</th>
              <th class="sortable" (click)="sortBy('trades')">Trades {{ arrow('trades') }}</th>
              <th class="sortable" (click)="sortBy('spread_bps')">Spread (bps) {{ arrow('spread_bps') }}</th>
            </tr></thead>
            <tbody>
              @for (t of rows(); track t.symbol) {
                <tr class="clickable" (click)="open(t.symbol)">
                  <td><b>{{ base(t.symbol) }}</b><span class="muted">/USDT</span></td>
                  <td>{{ t.last | price }}</td>
                  <td [class.up]="t.change_pct > 0" [class.down]="t.change_pct < 0">{{ pctOf(t.change_pct) }}</td>
                  <td>{{ t.high | price }}</td>
                  <td>{{ t.low | price }}</td>
                  <td>{{ t.range_pct | num:2 }}</td>
                  <td>{{ t.quote_volume | compact:'$' }}</td>
                  <td>{{ t.trades | compact }}</td>
                  <td>{{ t.spread_bps | num:2 }}</td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      </app-panel>
    } @else if (!error()) {
      <div class="loading">Loading market data…</div>
    }
  </div>`,
  styles: [`
    .movers { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
    .mv-head { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; margin-bottom: 4px; }
    .mv-row { display: flex; justify-content: space-between; padding: 5px 2px; border-bottom: 1px solid #232323; cursor: pointer; }
    .mv-row:hover { background: #1f1f1f; }
  `],
})
export class OverviewPage implements OnDestroy {
  private api = inject(Api);
  private router = inject(Router);
  data = signal<any>(null);
  error = signal('');
  sortKey = signal<SortKey>('quote_volume');
  sortDir = signal<1 | -1>(-1);
  private timer = setInterval(() => this.load(), 15_000);

  rows = computed(() => {
    const d = this.data();
    if (!d) return [];
    const k = this.sortKey(), dir = this.sortDir();
    return [...d.top].sort((a: any, b: any) =>
      k === 'symbol' ? dir * a.symbol.localeCompare(b.symbol) : dir * ((a[k] ?? -Infinity) - (b[k] ?? -Infinity)));
  });

  breadthPct = computed(() => {
    const d = this.data();
    return d ? `${((d.advancers / Math.max(d.advancers + d.decliners, 1)) * 100).toFixed(0)}% advancing` : '';
  });

  moveChart = computed(() => {
    const d = this.data();
    if (!d) return null;
    const top = d.top.slice(0, 25);
    return {
      grid: { left: 48, right: 12, top: 16, bottom: 56 },
      tooltip: tooltipStyle({
        trigger: 'axis', axisPointer: { type: 'shadow' },
        formatter: (p: any) => {
          const t = top[p[0].dataIndex];
          return `<b>${t.symbol}</b><br/>24h: ${pct(t.change_pct / 100)}<br/>Volume: ${compact(t.quote_volume, '$')}`;
        },
      }),
      xAxis: { type: 'category', data: top.map((t: any) => this.base(t.symbol)), ...axisStyle({ axisLabel: { color: '#9c9c9c', rotate: 45, fontSize: 10 } }) },
      yAxis: { type: 'value', ...axisStyle({ axisLabel: { color: '#9c9c9c', formatter: (v: number) => v + '%' } }) },
      series: [{
        type: 'bar', barMaxWidth: 18,
        data: top.map((t: any) => ({
          value: +t.change_pct.toFixed(2),
          itemStyle: { color: t.change_pct >= 0 ? UP : DOWN, borderRadius: t.change_pct >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4] },
        })),
      }],
    };
  });

  constructor() { this.load(); }

  load() {
    this.api.get('/market/overview', { top: 40 }).subscribe({
      next: (d) => { this.data.set(d); this.error.set(''); },
      error: (e) => this.error.set(e.message),
    });
  }

  sortBy(k: SortKey) {
    if (this.sortKey() === k) this.sortDir.set(this.sortDir() === 1 ? -1 : 1);
    else { this.sortKey.set(k); this.sortDir.set(k === 'symbol' ? 1 : -1); }
  }
  arrow(k: SortKey) { return this.sortKey() === k ? (this.sortDir() === 1 ? '▲' : '▼') : ''; }
  base(s: string) { return s.replace(/USDT$/, ''); }
  pctOf(v: number | null | undefined) { return v == null ? '—' : pct(v / 100); }
  compactUsd(v: number) { return compact(v, '$'); }
  open(symbol: string) {
    const s = symbol.endsWith('USDT') ? symbol : symbol + 'USDT';
    this.router.navigate(['/asset'], { queryParams: { symbol: s } });
  }
  ngOnDestroy() { clearInterval(this.timer); }
}
