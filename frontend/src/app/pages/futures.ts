import { Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Api } from '../core/api';
import { Chart, DOWN, INK2, SERIES, UP, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, dt, num, pct, price } from '../core/fmt';
import { SymbolPicker } from '../core/symbol-picker';
import { Kpi, Panel } from '../core/ui';

@Component({
  selector: 'app-futures',
  imports: [Chart, Kpi, Panel, FormsModule, SymbolPicker, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Futures &amp; Carry</h1>
        <p>Binance USD-M perpetual futures: the <b>basis</b> (futures vs. spot), <b>funding</b> (the carry longs pay shorts every 8h),
          <b>open interest</b> (contracts outstanding) and positioning. Where dated quarterly contracts exist, the <b>term structure</b> shows
          the annualised carry a cash-and-carry trade would lock in.</p>
      </div>
      <span class="spacer"></span>
      @if (d(); as x) {
        <span class="badge" [class.live]="x.mode === 'live'" [class.warn]="x.mode === 'archive' || x.mode === 'sim'">
          {{ modeLabel(x.mode) }}@if (x.mode === 'archive') { · data as of {{ x.as_of | dt:false }} }
        </span>
      }
    </div>
    <div class="controls">
      <app-symbol [(value)]="sym" />
      <label class="field">History
        <select [(ngModel)]="days">
          @for (o of [[90,'90 days'],[180,'180 days'],[365,'1 year']]; track o[0]) { <option [ngValue]="o[0]">{{ o[1] }}</option> }
        </select>
      </label>
    </div>
    @if (d()?.mode === 'archive') {
      <div class="note">The live futures API is blocked from this network ({{ d()?.reason }}). Data comes from Binance's public daily file archive,
        so it is about a day behind, and funding comes from monthly files. Live-only views (term structure, real-time premium) are hidden.</div>
    }
    @if (error()) { <div class="error">{{ error() }}</div> }

    @if (d(); as x) {
      @if (!x.available) {
        <app-panel title="Futures data unavailable">
          <p class="note">No futures source is reachable from this network: {{ x.reason }}.
            Binance's live futures API refuses US addresses (HTTP 451), and the public archive could not be reached either.
            Everything else in the app still works. Running outside the US, or with <code>DATA_MODE=sim</code>, enables this screen.</p>
        </app-panel>
      } @else {
        <div class="kpis">
          <app-kpi label="Perp price" [value]="(x.snapshot?.mark ?? x.summary.perp_close) | price"
                   [sub]="'7d ' + pctOf(x.summary.price_change_7d)" [polarity]="x.summary.price_change_7d" />
          <app-kpi label="Basis (perp vs spot)" [value]="(x.snapshot?.premium_bps ?? x.summary.basis_bps | num:1) + ' bps'"
                   [hint]="'30d avg ' + (x.summary.basis_bps_30d_avg | num:1) + ' bps'" />
          <app-kpi label="Funding (last, 8h)" [value]="(x.snapshot?.funding_rate ?? x.summary.funding_last) | pct:4"
                   [sub]="'annualised ' + pctOf(x.summary.funding_last_ann)" [polarity]="x.summary.funding_last" />
          <app-kpi label="Funding carry 7d / 30d" [value]="pctOf(x.summary.funding_7d_ann)" [hint]="'30d: ' + pctOf(x.summary.funding_30d_ann) + ' annualised'" />
          <app-kpi label="Open interest" [value]="(x.snapshot?.open_interest_value ?? x.summary.oi_value) | compact:'$'"
                   [sub]="'7d ' + pctOf(x.summary.oi_change_7d)" [polarity]="x.summary.oi_change_7d" />
          <app-kpi label="Long/short accounts" [value]="(x.summary.ls_ratio | num:2)" [hint]="'top traders (positions): ' + (x.summary.top_ls_ratio | num:2)" />
        </div>
        @if (x.summary.regime; as r) {
          <div class="regime"><span class="badge" [class.ok]="r.label === 'New longs'" [class.bad]="r.label === 'Long liquidation' || r.label === 'New shorts'"
            [class.warn]="r.label === 'Short covering'">7-day positioning: {{ r.label }}</span> <span class="note">{{ r.detail }}</span></div>
        }

        <div class="grid g2">
          <app-panel title="Perp price & open interest" subtitle="OI = notional value of open contracts (last 30 days, 4h)">
            <app-chart [options]="oiChart()" height="320px" />
          </app-panel>
          <app-panel title="Basis: perpetual vs spot" subtitle="daily close, basis points; positive = futures at a premium">
            <app-chart [options]="basisChart()" height="320px" />
          </app-panel>
        </div>
        <div class="grid g2">
          <app-panel title="Funding rate" subtitle="per 8h period; line = 7-day average, annualised">
            <app-chart [options]="fundingChart()" height="280px" />
          </app-panel>
          <app-panel title="Positioning ratios" subtitle="&gt; 1 = more longs (accounts / top-trader positions) or more aggressive buying (taker)">
            <app-chart [options]="ratioChart()" height="280px" />
          </app-panel>
        </div>

        @if (x.term_structure; as ts) {
          <app-panel title="Term structure" subtitle="spot → perpetual → dated quarterly futures">
            <div class="grid g-2-1">
              <table>
                <thead><tr><th>Contract</th><th>Type</th><th>Expiry</th><th>Days</th><th>Price</th><th>Basis</th><th>Annualised carry</th></tr></thead>
                <tbody>
                  @for (t of ts; track t.contract) {
                    <tr><td>{{ t.contract }}</td><td class="muted">{{ t.type }}</td><td>{{ t.expiry ?? '—' }}</td><td>{{ t.days }}</td>
                      <td>{{ t.price | price }}</td><td>{{ t.basis_pct | pct:3 }}</td>
                      <td [class.up]="t.annualized > 0" [class.down]="t.annualized < 0">{{ t.annualized == null ? '—' : pctOf(t.annualized) }}</td></tr>
                  }
                </tbody>
              </table>
              <app-chart [options]="termChart()" height="200px" />
            </div>
            <div class="note">Contango (upward-sloping) = futures above spot; buying spot and selling the future earns the annualised carry
              until expiry. Dated contracts are only listed for the largest markets.</div>
          </app-panel>
        } @else if (x.mode === 'archive') {
          <div class="note">Term structure needs the live futures API (not available on this network).</div>
        }
      }
    } @else if (!error()) { <div class="loading">Loading futures data…</div> }

    <app-panel title="Carry across markets" subtitle="perpetual funding annualised; high positive carry = crowded longs paying to stay long">
      @if (carry(); as c) {
        @if (c.available) {
          <table>
            <thead><tr><th>Market</th><th>Funding (last)</th><th>Last, annualised</th><th>7d avg, annualised</th><th>30d avg, annualised</th>
              <th>Open interest</th><th>OI 7d change</th><th>Funding as of</th></tr></thead>
            <tbody>
              @for (r of c.rows; track r.symbol) {
                <tr class="clickable" (click)="sym.set(r.symbol)">
                  <td><b>{{ r.symbol }}</b></td><td>{{ r.funding_last | pct:4 }}</td>
                  <td [class.up]="r.funding_last_ann > 0" [class.down]="r.funding_last_ann < 0">{{ pctOf(r.funding_last_ann) }}</td>
                  <td [class.up]="r.funding_7d_ann > 0" [class.down]="r.funding_7d_ann < 0">{{ pctOf(r.funding_7d_ann) }}</td>
                  <td>{{ pctOf(r.funding_30d_ann) }}</td>
                  <td>{{ r.oi_value | compact:'$' }}</td>
                  <td [class.up]="r.oi_change_7d > 0" [class.down]="r.oi_change_7d < 0">{{ pctOf(r.oi_change_7d) }}</td>
                  <td class="muted">{{ r.funding_as_of | dt }}</td>
                </tr>
              }
            </tbody>
          </table>
        } @else { <div class="note">Unavailable: {{ c.reason }}</div> }
      } @else { <div class="note">Loading… (the first load from the archive downloads a few dozen small files)</div> }
    </app-panel>
  </div>`,
  styles: [`.regime { display: flex; gap: 10px; align-items: center; } code { color: var(--ink); }`],
})
export class FuturesPage {
  private api = inject(Api);
  private router = inject(Router);
  sym = signal('BTCUSDT');
  days = signal(180);
  d = signal<any>(null);
  carry = signal<any>(null);
  error = signal('');

  constructor() {
    effect(() => {
      const s = this.sym(), n = this.days();
      this.d.set(null);
      this.api.get('/futures/overview', { symbol: s, days: n }).subscribe({
        next: (x) => { this.d.set(x); this.error.set(''); },
        error: (e) => this.error.set(e.message),
      });
    });
    this.api.get('/futures/carry').subscribe({ next: (c) => this.carry.set(c), error: (e) => this.carry.set({ available: false, reason: e.message }) });
  }

  modeLabel(m: string) {
    return ({ live: 'LIVE · fapi.binance.com', archive: 'ARCHIVE · data.binance.vision', sim: 'SIMULATED', unavailable: 'UNAVAILABLE' } as any)[m] ?? m;
  }
  pctOf(v: number | null | undefined) { return pct(v, 1); }

  oiChart = computed(() => {
    const x = this.d();
    if (!x?.available || !x.positioning.time.length) return null;
    const p = x.positioning;
    const t0 = p.time[0];
    const px = x.prices.time.map((t: number, i: number) => [t, x.prices.perp[i]]).filter((r: any) => r[0] >= t0 - 86_400_000);
    return {
      grid: [{ left: 70, right: 16, top: 14, height: '48%' }, { left: 70, right: 16, top: '64%', height: '28%' }],
      tooltip: tooltipStyle({ trigger: 'axis' }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      xAxis: [
        { type: 'time', gridIndex: 0, ...axisStyle({ axisLabel: { show: false }, splitLine: { show: false } }) },
        { type: 'time', gridIndex: 1, ...axisStyle({ splitLine: { show: false } }) },
      ],
      yAxis: [
        { type: 'value', scale: true, gridIndex: 0, ...axisStyle() },
        { type: 'value', scale: true, gridIndex: 1, name: 'Open interest', nameTextStyle: { color: INK2, align: 'left' },
          ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => '$' + (v / 1e9).toFixed(1) + 'B' } }) },
      ],
      series: [
        { name: 'Perp close (daily)', type: 'line', data: px, showSymbol: false, xAxisIndex: 0, yAxisIndex: 0,
          lineStyle: { width: 2, color: SERIES[0] }, itemStyle: { color: SERIES[0] }, tooltip: { valueFormatter: price } },
        { name: 'Open interest', type: 'line', data: p.time.map((t: number, i: number) => [t, p.oi_value[i]]), showSymbol: false,
          xAxisIndex: 1, yAxisIndex: 1, lineStyle: { width: 1.5, color: SERIES[2] }, itemStyle: { color: SERIES[2] },
          areaStyle: { color: 'rgba(0,168,136,.12)' }, tooltip: { valueFormatter: (v: number) => '$' + (v / 1e9).toFixed(2) + 'B' } },
      ],
    };
  });

  basisChart = computed(() => {
    const x = this.d();
    if (!x?.available) return null;
    const pr = x.prices;
    return {
      grid: { left: 56, right: 16, top: 14, bottom: 28 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => num(v, 1) + ' bps' }),
      xAxis: { type: 'category', data: pr.time.map((t: number) => dt(t, false)), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', ...axisStyle() },
      series: [{ name: 'Basis', type: 'bar', barMaxWidth: 5,
        data: pr.basis_bps.map((v: number | null) => ({ value: v, itemStyle: { color: (v ?? 0) >= 0 ? UP : DOWN } })) }],
    };
  });

  fundingChart = computed(() => {
    const x = this.d();
    if (!x?.available) return null;
    const f = x.funding;
    return {
      legend: { data: ['Funding per 8h', '7d avg annualised'] },
      grid: [{ left: 64, right: 16, top: 26, height: '44%' }, { left: 64, right: 16, top: '68%', height: '22%' }],
      tooltip: tooltipStyle({ trigger: 'axis' }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      xAxis: [
        { type: 'time', gridIndex: 0, ...axisStyle({ axisLabel: { show: false }, splitLine: { show: false } }) },
        { type: 'time', gridIndex: 1, ...axisStyle({ splitLine: { show: false } }) },
      ],
      yAxis: [
        { type: 'value', gridIndex: 0, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(3) + '%' } }) },
        { type: 'value', gridIndex: 1, splitNumber: 2, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      ],
      series: [
        { name: 'Funding per 8h', type: 'bar', xAxisIndex: 0, yAxisIndex: 0, barMaxWidth: 4,
          data: f.time.map((t: number, i: number) => ({ value: [t, f.rate[i]], itemStyle: { color: f.rate[i] >= 0 ? UP : DOWN } })),
          tooltip: { valueFormatter: (v: number) => pct(v, 4) } },
        { name: '7d avg annualised', type: 'line', xAxisIndex: 1, yAxisIndex: 1, showSymbol: false,
          data: f.time.map((t: number, i: number) => [t, f.ann_7d[i]]), lineStyle: { width: 1.5, color: SERIES[3] },
          itemStyle: { color: SERIES[3] }, tooltip: { valueFormatter: (v: number) => pct(v, 1) } },
      ],
    };
  });

  ratioChart = computed(() => {
    const x = this.d();
    if (!x?.available || !x.positioning.time.length) return null;
    const p = x.positioning;
    const line = (name: string, key: string, color: string) => ({
      name, type: 'line', showSymbol: false, data: p.time.map((t: number, i: number) => [t, p[key][i]]),
      lineStyle: { width: 1.5, color }, itemStyle: { color },
    });
    return {
      legend: { data: ['Long/short accounts', 'Top traders (positions)', 'Taker buy/sell'] },
      grid: { left: 48, right: 16, top: 30, bottom: 28 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => num(v, 2) }),
      xAxis: { type: 'time', ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', scale: true, ...axisStyle() },
      series: [
        { ...line('Long/short accounts', 'ls_ratio', SERIES[0]),
          markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: '#555', type: 'dashed' }, data: [{ yAxis: 1 }] } },
        line('Top traders (positions)', 'top_ls_ratio', SERIES[1]),
        line('Taker buy/sell', 'taker_ratio', SERIES[6]),
      ],
    };
  });

  termChart = computed(() => {
    const ts = this.d()?.term_structure;
    if (!ts) return null;
    return {
      grid: { left: 70, right: 16, top: 14, bottom: 46 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: price }),
      xAxis: { type: 'category', data: ts.map((t: any) => t.type === 'SPOT' ? 'Spot' : t.type === 'PERPETUAL' ? 'Perp' : t.expiry),
        ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', scale: true, ...axisStyle() },
      series: [{ type: 'line', data: ts.map((t: any) => t.price), symbolSize: 8, lineStyle: { width: 2, color: SERIES[0] }, itemStyle: { color: SERIES[0] } }],
    };
  });
}
