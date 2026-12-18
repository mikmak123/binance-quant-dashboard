import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { Chart, INK2, SERIES, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, dt, pct } from '../core/fmt';
import { SymbolPicker } from '../core/symbol-picker';
import { Kpi, Panel } from '../core/ui';

const METRICS: [string, string, 'pct' | 'num' | 'pctu'][] = [
  ['total_return', 'Total return', 'pct'], ['cagr', 'CAGR', 'pct'], ['ann_vol', 'Ann. volatility', 'pctu'],
  ['sharpe', 'Sharpe', 'num'], ['sortino', 'Sortino', 'num'], ['max_drawdown', 'Max drawdown', 'pct'],
  ['calmar', 'Calmar', 'num'], ['hit_rate', 'Hit rate (periods)', 'pctu'], ['var_95', 'VaR 95% (1 period)', 'pctu'],
  ['worst_period', 'Worst period', 'pct'],
];

@Component({
  selector: 'app-backtest',
  imports: [Chart, Kpi, Panel, FormsModule, SymbolPicker, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Single-Asset Backtest</h1>
        <p>Vectorised single-asset backtests on historical bars. Signals are computed on a bar's close and traded on the next bar (no look-ahead),
          with fees charged on every position change. Results are always compared against buy &amp; hold.</p>
      </div>
    </div>
    <app-panel>
      <div class="controls">
        <app-symbol [(value)]="sym" />
        <label class="field">Interval
          <select [(ngModel)]="interval">@for (i of ['15m','1h','4h','1d']; track i) { <option [value]="i">{{ i }}</option> }</select>
        </label>
        <label class="field">History (days)
          <input type="number" [(ngModel)]="lookback" min="30" max="1500" style="width:90px" />
        </label>
        <label class="field">Strategy
          <select [ngModel]="strategy()" (ngModelChange)="pickStrategy($event)">
            @for (s of strategyList(); track s[0]) { <option [value]="s[0]">{{ s[1].label }}</option> }
          </select>
        </label>
        @for (p of paramList(); track p[0]) {
          <label class="field">{{ p[0] }}
            <input type="number" [ngModel]="p[1]" (ngModelChange)="setParam(p[0], $event)" style="width:70px" />
          </label>
        }
        <label class="field">Fee (bps / side)
          <input type="number" [(ngModel)]="fee" min="0" max="200" style="width:70px" />
        </label>
        <label class="field check"><input type="checkbox" [(ngModel)]="short" /> allow shorts</label>
        <button class="primary" (click)="run()" [disabled]="busy()">{{ busy() ? 'Running…' : 'Run backtest' }}</button>
      </div>
      <div class="note" style="margin-top:8px">{{ explain() }}</div>
    </app-panel>

    @if (error()) { <div class="error">{{ error() }}</div> }
    @if (res(); as r) {
      <div class="kpis">
        <app-kpi label="Strategy return" [value]="(r.metrics.total_return | pct:1)" [polarity]="r.metrics.total_return"
                 [sub]="'vs B&H ' + pctOf(r.benchmark_metrics.total_return)" />
        <app-kpi label="Sharpe" [value]="(r.metrics.sharpe | num:2)" [hint]="'B&H ' + (r.benchmark_metrics.sharpe | num:2)" />
        <app-kpi label="Max drawdown" [value]="(r.metrics.max_drawdown | pct:1)" [hint]="'B&H ' + (r.benchmark_metrics.max_drawdown | pct:1)" />
        <app-kpi label="Trades" [value]="r.metrics.trades + ''" [hint]="'win rate ' + (r.metrics.win_rate | pct:0:false)" />
        <app-kpi label="Time in market" [value]="(r.metrics.exposure | pct:0:false)" />
        <app-kpi label="Fees paid" [value]="(r.metrics.fees_paid | pct:2:false)" [hint]="'turnover ' + (r.metrics.turnover_ann | num:1) + 'x / yr'" />
      </div>
      <div class="grid g-2-1">
        <app-panel title="Equity curve" [subtitle]="r.symbol + ' · ' + r.interval + ' · growth of $1 · shaded = in position'">
          <app-chart [options]="equityChart()" height="380px" />
        </app-panel>
        <app-panel title="Strategy vs. buy & hold">
          <table>
            <thead><tr><th>Metric</th><th>Strategy</th><th>Buy &amp; hold</th></tr></thead>
            <tbody>
              @for (m of metrics; track m[0]) {
                <tr><td class="left">{{ m[1] }}</td><td>{{ fmt(r.metrics[m[0]], m[2]) }}</td><td>{{ fmt(r.benchmark_metrics[m[0]], m[2]) }}</td></tr>
              }
            </tbody>
          </table>
          <div class="note" style="margin-top:8px">Data: {{ r.data_source.source }} ({{ r.data_source.rows }} bars)</div>
        </app-panel>
      </div>
      <app-panel title="Trades" [subtitle]="'most recent ' + r.trades.length">
        <div class="table-wrap" style="max-height:340px">
          <table>
            <thead><tr><th>Side</th><th>Entry</th><th>Entry px</th><th>Exit</th><th>Exit px</th><th>Bars held</th><th>Return</th></tr></thead>
            <tbody>
              @for (t of tradesDesc(); track $index) {
                <tr>
                  <td [class.up]="t.side === 'long'" [class.down]="t.side === 'short'">{{ t.side }}</td>
                  <td>{{ t.entry_time | dt }}</td><td>{{ t.entry_price | price }}</td>
                  <td>{{ t.exit_time ? (t.exit_time | dt) : 'open' }}</td><td>{{ t.exit_price | price }}</td>
                  <td>{{ t.bars }}</td>
                  <td [class.up]="t.return > 0" [class.down]="t.return < 0">{{ t.return | pct:2 }}</td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      </app-panel>
      <div class="note">A backtest is a hypothesis check, not a forecast: parameters tuned on this window will look better than they will trade (overfitting), and this ignores slippage beyond fees, funding and capacity.</div>
    }
  </div>`,
})
export class BacktestPage {
  private api = inject(Api);
  metrics = METRICS;
  strategies = signal<Record<string, any>>({});
  sym = signal('BTCUSDT');
  interval = signal('1d');
  lookback = signal(1095);
  strategy = signal('sma_cross');
  params = signal<Record<string, number>>({ fast: 20, slow: 50 });
  fee = signal(10);
  short = signal(false);
  res = signal<any>(null);
  busy = signal(false);
  error = signal('');

  strategyList = computed(() => Object.entries(this.strategies()));
  paramList = computed(() => Object.entries(this.params()));
  tradesDesc = computed(() => [...(this.res()?.trades ?? [])].reverse());
  explain = computed(() => ({
    sma_cross: 'Trend following: long while the fast moving average is above the slow one (short below it if shorts are allowed).',
    rsi_reversion: 'Mean reversion: buy when RSI drops below "lower" (oversold), exit when it recovers above "upper".',
    breakout: 'Momentum: buy when price closes above the highest high of the last "entry" bars, exit below the lowest low of the last "exit" bars.',
  } as Record<string, string>)[this.strategy()] ?? '');

  constructor() {
    this.api.get('/backtest/strategies').subscribe((s) => this.strategies.set(s));
    this.run();
  }

  pickStrategy(s: string) {
    this.strategy.set(s);
    this.params.set({ ...(this.strategies()[s]?.params ?? {}) });
  }
  setParam(k: string, v: number) { this.params.update((p) => ({ ...p, [k]: +v })); }
  pctOf(v: number | null) { return pct(v, 1); }
  fmt(v: number | null, kind: string) {
    if (v == null) return '—';
    return kind === 'num' ? v.toFixed(2) : pct(v, 1, kind === 'pct');
  }

  run() {
    this.busy.set(true);
    this.error.set('');
    this.api.post('/backtest', {
      symbol: this.sym(), interval: this.interval(), lookback_days: +this.lookback(), strategy: this.strategy(),
      params: this.params(), fee_bps: +this.fee(), allow_short: this.short(),
    }).subscribe({
      next: (r) => { this.res.set(r); this.busy.set(false); },
      error: (e) => { this.error.set(e.message); this.busy.set(false); },
    });
  }

  equityChart = computed(() => {
    const r = this.res();
    if (!r) return null;
    const tl = r.timeline;
    const x = tl.time.map((t: number) => dt(t, r.interval !== '1d'));
    // shade periods in position with markArea
    const areas: any[] = [];
    let start: number | null = null;
    tl.position.forEach((p: number, i: number) => {
      if (p !== 0 && start === null) start = i;
      if ((p === 0 || i === tl.position.length - 1) && start !== null) {
        areas.push([{ xAxis: x[start], itemStyle: { color: tl.position[start] > 0 ? 'rgba(10,172,35,.07)' : 'rgba(235,98,99,.08)' } }, { xAxis: x[i] }]);
        start = null;
      }
    });
    return {
      legend: { data: ['Strategy', 'Buy & hold'], textStyle: { color: INK2 } },
      grid: [{ left: 56, right: 16, top: 30, height: '60%' }, { left: 56, right: 16, top: '78%', height: '15%' }],
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => v?.toFixed(3) }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      xAxis: [
        { type: 'category', data: x, gridIndex: 0, ...axisStyle({ axisLabel: { show: false }, splitLine: { show: false } }) },
        { type: 'category', data: x, gridIndex: 1, ...axisStyle({ splitLine: { show: false } }) },
      ],
      yAxis: [
        { type: 'value', scale: true, gridIndex: 0, ...axisStyle() },
        { type: 'value', gridIndex: 1, max: 0, name: 'Drawdown', nameTextStyle: { color: INK2, align: 'left' },
          ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      ],
      series: [
        { name: 'Strategy', type: 'line', showSymbol: false, data: tl.equity, lineStyle: { width: 2, color: SERIES[0] }, itemStyle: { color: SERIES[0] },
          markArea: { silent: true, data: areas } },
        { name: 'Buy & hold', type: 'line', showSymbol: false, data: tl.buy_hold, lineStyle: { width: 1.5, color: '#8a8a8a', type: 'dashed' }, itemStyle: { color: '#8a8a8a' } },
        { name: 'Drawdown', type: 'line', showSymbol: false, data: tl.drawdown, xAxisIndex: 1, yAxisIndex: 1,
          lineStyle: { width: 1, color: '#eb6263' }, itemStyle: { color: '#eb6263' }, areaStyle: { color: 'rgba(235,98,99,.15)' } },
      ],
    };
  });
}
