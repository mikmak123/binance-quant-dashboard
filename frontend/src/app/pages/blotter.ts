import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { Chart, INK2, SERIES, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, dt, pct, usd } from '../core/fmt';
import { Kpi, Panel } from '../core/ui';

type Tab = 'positions' | 'open' | 'closed' | 'fills';

@Component({
  selector: 'app-blotter',
  imports: [Chart, Kpi, Panel, FormsModule, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Paper Blotter &amp; P&amp;L</h1>
        <p>The trend portfolio run as a paper-trading book. Each rebalance becomes <b>exchange-valid orders</b>: quantities rounded to the
          lot step, prices to the tick grid, and orders below the minimum order value rejected. Fills pay slippage and fees and are booked as
          <b>lots</b> (FIFO or LIFO) with cost basis, realized and unrealized P&amp;L, attribution by market, and a reconciliation of P&amp;L to NAV.</p>
      </div>
    </div>
    <app-panel>
      <div class="controls">
        <label class="field">Starting NAV ($)
          <input type="number" [(ngModel)]="nav" step="100000" min="1000" style="width:130px" />
        </label>
        <label class="field">Lot method
          <select [(ngModel)]="lotMethod"><option value="FIFO">FIFO</option><option value="LIFO">LIFO</option></select>
        </label>
        <label class="field">Signal
          <select [(ngModel)]="signal"><option value="ewmac">ewmac</option><option value="tsmom">tsmom</option><option value="breakout">breakout</option></select>
        </label>
        <label class="field">Vol target
          <select [(ngModel)]="targetVol">@for (v of [0.1, 0.15, 0.2, 0.3]; track v) { <option [ngValue]="v">{{ v * 100 }}%</option> }</select>
        </label>
        <label class="field">Rebalance band (% NAV)
          <input type="number" [(ngModel)]="band" min="0" max="20" step="0.05" style="width:80px" />
        </label>
        <label class="field">Slippage (bps)
          <input type="number" [(ngModel)]="slip" min="0" max="200" style="width:70px" />
        </label>
        <label class="field">Fee (bps)
          <input type="number" [(ngModel)]="fee" min="0" max="200" style="width:70px" />
        </label>
        <button class="primary" (click)="run()" [disabled]="busy()">{{ busy() ? 'Running…' : 'Run book' }}</button>
      </div>
      <div class="note" style="margin-top:6px">Tip: try a $5,000 NAV to see the exchange minimums reject small orders, or switch FIFO ↔ LIFO.
        Total P&amp;L is identical, but the realized/unrealized split (the tax-relevant part) changes.</div>
    </app-panel>

    @if (error()) { <div class="error">{{ error() }}</div> }
    @if (r(); as x) {
      <div class="kpis">
        <app-kpi label="NAV" [value]="(x.summary.nav_end | usd)" [sub]="pctOf(x.summary.return)" [polarity]="x.summary.return" />
        <app-kpi label="Realized P&L" [value]="(x.summary.realized | usd)" [polarity]="x.summary.realized" [hint]="x.summary.closed_lots + ' lots closed · ' + (x.summary.closed_lot_win_rate | pct:0:false) + ' profitable'" />
        <app-kpi label="Unrealized P&L" [value]="(x.summary.unrealized | usd)" [polarity]="x.summary.unrealized" [hint]="x.summary.open_lots + ' open lots'" />
        <app-kpi label="Fees + slippage" [value]="usdOf(x.summary.fees + x.summary.slippage)" [hint]="'fees ' + usdOf(x.summary.fees) + ' · slippage ' + usdOf(x.summary.slippage)" />
        <app-kpi label="Fills" [value]="x.summary.fills + ''" [hint]="(x.summary.fills_per_day | num:1) + ' / day · turnover ' + (x.summary.turnover_ann | num:1) + 'x / yr'" />
        <app-kpi label="Orders not sent" [value]="skippedTotal() + ''" [hint]="skippedHint()" />
        <app-kpi label="Reconciliation" [value]="x.reconciliation.reconciles ? '✓ ties out' : '✗ break'" [polarity]="x.reconciliation.reconciles ? 1 : -1"
                 [hint]="'NAV Δ − (R + U − fees) = ' + usdCents(x.reconciliation.difference)" />
      </div>

      <div class="grid g-2-1">
        <app-panel title="NAV" [subtitle]="'starting ' + usdOf(x.summary.nav_start) + ' · marked to market daily'">
          <app-chart [options]="navChart()" height="280px" />
        </app-panel>
        <app-panel title="P&L attribution by market" subtitle="realized + unrealized − fees">
          <app-chart [options]="attribChart()" height="280px" />
        </app-panel>
      </div>
      <app-panel title="Cumulative P&L by market" subtitle="daily mark-to-market, net of fees and slippage">
        <app-chart [options]="cumChart()" height="260px" />
      </app-panel>

      <app-panel>
        <div class="tabs">
          @for (t of tabs; track t[0]) {
            <button [class.on]="tab() === t[0]" (click)="tab.set(t[0])">{{ t[1] }} <span class="muted">{{ count(t[0]) }}</span></button>
          }
          <span class="spacer"></span>
          <label class="field" style="flex-direction:row;align-items:center;gap:6px">Market
            <select [ngModel]="filter()" (ngModelChange)="filter.set($event)">
              <option value="">All</option>
              @for (p of x.positions; track p.symbol) { <option [value]="p.symbol">{{ p.symbol }}</option> }
            </select>
          </label>
          <button class="small" (click)="exportCsv()">Export CSV</button>
        </div>
        <div class="table-wrap" style="max-height:460px">
          @switch (tab()) {
            @case ('positions') {
              <table>
                <thead><tr><th>Market</th><th>Qty</th><th>Avg cost</th><th>Mark</th><th>Market value</th><th>Weight</th><th>Target</th>
                  <th>Realized</th><th>Unrealized</th><th>Fees</th><th>Total P&amp;L</th><th>Tick / lot / min</th></tr></thead>
                <tbody>
                  @for (p of filtered(x.positions); track p.symbol) {
                    <tr><td><b>{{ p.symbol }}</b></td><td [class.down]="p.qty < 0">{{ p.qty }}</td><td>{{ p.avg_cost | price }}</td><td>{{ p.mark | price }}</td>
                      <td>{{ p.market_value | usd }}</td><td>{{ p.weight | pct:1 }}</td><td class="muted">{{ p.target_weight | pct:1 }}</td>
                      <td [class.up]="p.realized > 0" [class.down]="p.realized < 0">{{ p.realized | usd }}</td>
                      <td [class.up]="p.unrealized > 0" [class.down]="p.unrealized < 0">{{ p.unrealized | usd }}</td>
                      <td>{{ p.fees | usd }}</td>
                      <td [class.up]="p.total_pnl > 0" [class.down]="p.total_pnl < 0"><b>{{ p.total_pnl | usd }}</b></td>
                      <td class="muted">{{ p.tick_size }} / {{ p.step_size }} / \${{ p.min_notional }}</td></tr>
                  }
                </tbody>
              </table>
            }
            @case ('open') {
              <table>
                <thead><tr><th>Lot</th><th>Market</th><th>Side</th><th>Qty</th><th>Entry (UTC)</th><th>Entry price</th><th>Cost basis</th><th>Mark</th><th>Unrealized</th><th>Age (days)</th></tr></thead>
                <tbody>
                  @for (l of filtered(x.open_lots); track l.lot_id) {
                    <tr><td>#{{ l.lot_id }}</td><td>{{ l.symbol }}</td><td [class.up]="l.side === 'long'" [class.down]="l.side === 'short'">{{ l.side }}</td>
                      <td>{{ l.qty }}</td><td>{{ l.entry_time | dt:false }}</td><td>{{ l.entry_price | price }}</td><td>{{ l.cost_basis | usd }}</td>
                      <td>{{ l.mark | price }}</td><td [class.up]="l.unrealized > 0" [class.down]="l.unrealized < 0">{{ l.unrealized | usd }}</td><td>{{ l.age_days }}</td></tr>
                  }
                </tbody>
              </table>
            }
            @case ('closed') {
              <table>
                <thead><tr><th>Lot</th><th>Market</th><th>Side</th><th>Qty closed</th><th>Opened</th><th>Entry</th><th>Closed</th><th>Exit</th><th>Held (days)</th><th>Return</th><th>Realized P&amp;L</th></tr></thead>
                <tbody>
                  @for (l of filtered(x.closed_lots); track $index) {
                    <tr><td>#{{ l.lot_id }}</td><td>{{ l.symbol }}</td><td [class.up]="l.side === 'long'" [class.down]="l.side === 'short'">{{ l.side }}</td>
                      <td>{{ l.qty }}</td><td>{{ l.entry_time | dt:false }}</td><td>{{ l.entry_price | price }}</td><td>{{ l.exit_time | dt:false }}</td>
                      <td>{{ l.exit_price | price }}</td><td>{{ l.holding_days }}</td><td>{{ l.return | pct:2 }}</td>
                      <td [class.up]="l.pnl > 0" [class.down]="l.pnl < 0">{{ l.pnl | usd }}</td></tr>
                  }
                </tbody>
              </table>
              <div class="note">Most recent 300 lot closures shown (the full history is used for every total).</div>
            }
            @case ('fills') {
              <table>
                <thead><tr><th>Time (UTC)</th><th>Market</th><th>Side</th><th>Qty</th><th>Price</th><th>Notional</th><th>Fee</th><th>Slippage</th><th>Position after</th></tr></thead>
                <tbody>
                  @for (f of filtered(x.fills); track $index) {
                    <tr><td>{{ f.time | dt:false }}</td><td>{{ f.symbol }}</td><td [class.up]="f.side === 'BUY'" [class.down]="f.side === 'SELL'">{{ f.side }}</td>
                      <td>{{ f.qty }}</td><td>{{ f.price | price }}</td><td>{{ f.notional | usd }}</td><td>{{ f.fee | num:2 }}</td><td>{{ f.slippage_cost | num:2 }}</td>
                      <td [class.down]="f.position_after < 0">{{ f.position_after }}</td></tr>
                  }
                </tbody>
              </table>
              <div class="note">Most recent 500 fills shown.</div>
            }
          }
        </div>
      </app-panel>
      <div class="note">Fills execute at the daily close ± slippage, after the signal is computed. This is a paper book: no orders reach an exchange.
        Contract specs come from {{ specSource() }}.</div>
    } @else if (busy()) { <div class="loading">Running the book…</div> }
  </div>`,
  styles: [`
    .tabs { display: flex; gap: 6px; align-items: center; margin-bottom: 10px; }
    .tabs button.on { border-color: var(--accent); background: #1d2733; }
  `],
})
export class BlotterPage {
  private api = inject(Api);
  nav = signal(1_000_000);
  lotMethod = signal<'FIFO' | 'LIFO'>('FIFO');
  signal = signal('ewmac');
  targetVol = signal(0.2);
  band = signal(0.25);
  slip = signal(2);
  fee = signal(10);
  r = signal<any>(null);
  busy = signal(false);
  error = signal('');
  tab = signal<Tab>('positions');
  filter = signal('');
  tabs: [Tab, string][] = [['positions', 'Positions'], ['open', 'Open lots'], ['closed', 'Closed lots'], ['fills', 'Fills']];

  constructor() { this.run(); }

  run() {
    this.busy.set(true);
    this.error.set('');
    this.api.post('/blotter/run', {
      nav: +this.nav(), lot_method: this.lotMethod(), signal: this.signal(), target_vol: this.targetVol(),
      band_pct: +this.band(), slippage_bps: +this.slip(), fee_bps: +this.fee(),
    }).subscribe({
      next: (x) => { this.r.set(x); this.busy.set(false); },
      error: (e) => { this.error.set(e.message); this.busy.set(false); },
    });
  }

  filtered(rows: any[]) { const f = this.filter(); return f ? rows.filter((r) => r.symbol === f) : rows; }
  count(t: Tab) {
    const x = this.r();
    if (!x) return '';
    return { positions: x.positions.length, open: x.open_lots.length, closed: x.summary.closed_lots, fills: x.summary.fills }[t];
  }
  skippedTotal = computed(() => Object.values(this.r()?.summary.skipped_orders ?? {}).reduce((a: number, b: any) => a + b, 0));
  skippedHint = computed(() => {
    const s = this.r()?.summary.skipped_orders;
    return s ? `band ${s.band} · below exchange min ${s.min_notional} · < 1 lot ${s.lot_step}` : '';
  });
  specSource = computed(() => [...new Set(Object.values(this.r()?.spec_sources ?? {}))].join(', ') || '—');
  pctOf(v: number | null) { return pct(v, 2); }
  usdOf(v: number | null) { return usd(v); }
  usdCents(v: number) { return (v < 0 ? '-$' : '$') + Math.abs(v ?? 0).toFixed(2); }

  exportCsv() {
    const x = this.r();
    if (!x) return;
    const rows = this.filtered({ positions: x.positions, open: x.open_lots, closed: x.closed_lots, fills: x.fills }[this.tab()]);
    if (!rows.length) return;
    const cols = Object.keys(rows[0]);
    const esc = (v: any) => (v == null ? '' : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
    const csv = [cols.join(','), ...rows.map((r: any) => cols.map((c) => esc(r[c])).join(','))].join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
    a.download = `paper-${this.tab()}${this.filter() ? '-' + this.filter() : ''}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  navChart = computed(() => {
    const x = this.r();
    if (!x) return null;
    const t = x.timeline.time.map((v: number) => dt(v, false));
    return {
      grid: [{ left: 76, right: 16, top: 12, height: '58%' }, { left: 76, right: 16, top: '76%', height: '16%' }],
      tooltip: tooltipStyle({ trigger: 'axis' }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      xAxis: [
        { type: 'category', data: t, gridIndex: 0, ...axisStyle({ axisLabel: { show: false }, splitLine: { show: false } }) },
        { type: 'category', data: t, gridIndex: 1, ...axisStyle({ splitLine: { show: false } }) },
      ],
      yAxis: [
        { type: 'value', scale: true, gridIndex: 0, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => '$' + (v / 1e6).toFixed(2) + 'M' } }) },
        { type: 'value', gridIndex: 1, max: 0, splitNumber: 2, name: 'Drawdown', nameTextStyle: { color: INK2, align: 'left' },
          ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      ],
      series: [
        { name: 'NAV', type: 'line', data: x.timeline.nav, showSymbol: false, lineStyle: { width: 2, color: SERIES[0] }, itemStyle: { color: SERIES[0] },
          tooltip: { valueFormatter: usd } },
        { name: 'Drawdown', type: 'line', data: x.timeline.drawdown, showSymbol: false, xAxisIndex: 1, yAxisIndex: 1,
          lineStyle: { width: 1, color: '#eb6263' }, itemStyle: { color: '#eb6263' }, areaStyle: { color: 'rgba(235,98,99,.15)' },
          tooltip: { valueFormatter: (v: number) => pct(v, 1) } },
      ],
    };
  });

  attribChart = computed(() => {
    const x = this.r();
    if (!x) return null;
    const ps = [...x.positions].sort((a: any, b: any) => b.total_pnl - a.total_pnl);
    const names = ps.map((p: any) => p.symbol.replace('USDT', ''));
    const bar = (name: string, key: string, color: string) => ({
      name, type: 'bar', barMaxWidth: 9, data: ps.map((p: any) => key === 'costs' ? -(p.fees + p.slippage) : p[key]), itemStyle: { color, borderRadius: 2 },
    });
    return {
      legend: { data: ['Realized', 'Unrealized', 'Fees + slippage'] },
      grid: { left: 52, right: 16, top: 30, bottom: 24 },
      tooltip: tooltipStyle({ trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: usd }),
      xAxis: { type: 'value', ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => '$' + (v / 1e3).toFixed(0) + 'k' } }) },
      yAxis: { type: 'category', data: names, inverse: true, ...axisStyle({ splitLine: { show: false } }) },
      series: [bar('Realized', 'realized', SERIES[0]), bar('Unrealized', 'unrealized', SERIES[2]), bar('Fees + slippage', 'costs', '#8a8a8a')],
    };
  });

  cumChart = computed(() => {
    const x = this.r();
    if (!x) return null;
    const syms = Object.keys(x.timeline.cum_pnl);
    const t = x.timeline.time.map((v: number) => dt(v, false));
    return {
      legend: { data: syms.map((s) => s.replace('USDT', '')), type: 'scroll' },
      grid: { left: 70, right: 16, top: 30, bottom: 24 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: usd }),
      xAxis: { type: 'category', data: t, ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => '$' + (v / 1e3).toFixed(0) + 'k' } }) },
      series: syms.map((s, i) => ({ name: s.replace('USDT', ''), type: 'line', showSymbol: false, data: x.timeline.cum_pnl[s],
        lineStyle: { width: 1.5, color: i < 8 ? SERIES[i] : '#8a8a8a', type: i < 8 ? 'solid' : 'dashed' },
        itemStyle: { color: i < 8 ? SERIES[i] : '#8a8a8a' } })),
    };
  });
}
