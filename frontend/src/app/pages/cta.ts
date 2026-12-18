import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { Chart, INK, INK2, SERIES, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, dt, pct } from '../core/fmt';
import { Kpi, Panel } from '../core/ui';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const UNIVERSE = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT', 'ADAUSDT', 'DOGEUSDT', 'AVAXUSDT', 'LINKUSDT', 'LTCUSDT'];

@Component({
  selector: 'app-cta',
  imports: [Chart, Kpi, Panel, FormsModule, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Trend Portfolio (CTA)</h1>
        <p>A diversified trend-following portfolio sized the way managed-futures funds size positions. Each market gets a trend
          forecast, positions are scaled by <b>inverse volatility</b> (equal risk, not equal dollars), and the whole book is scaled to a
          <b>portfolio volatility target</b> using a rolling covariance estimate, with a gross-leverage cap. Trades happen on the next bar, and fees are charged on turnover.</p>
      </div>
    </div>
    <app-panel>
      <div class="controls">
        <label class="field">Signal
          <select [(ngModel)]="signal">
            @for (s of signalList(); track s[0]) { <option [value]="s[0]">{{ s[0] }}</option> }
          </select>
        </label>
        <label class="field">Vol target (ann.)
          <select [(ngModel)]="targetVol">
            @for (v of [0.1, 0.15, 0.2, 0.3, 0.4]; track v) { <option [ngValue]="v">{{ v * 100 }}%</option> }
          </select>
        </label>
        <label class="field">Max gross leverage
          <input type="number" [(ngModel)]="maxLev" min="0.25" max="10" step="0.25" style="width:80px" />
        </label>
        <label class="field">Rebalance every (days)
          <input type="number" [(ngModel)]="rebalance" min="1" max="30" style="width:80px" />
        </label>
        <label class="field">Fee (bps)
          <input type="number" [(ngModel)]="fee" min="0" max="200" style="width:70px" />
        </label>
        <label class="field">History
          <select [(ngModel)]="lookback">
            @for (o of [[730,'2 years'],[1095,'3 years'],[1460,'4 years']]; track o[0]) { <option [ngValue]="o[0]">{{ o[1] }}</option> }
          </select>
        </label>
        <label class="field check"><input type="checkbox" [(ngModel)]="allowShort" /> long/short</label>
        <button class="primary" (click)="run()" [disabled]="busy()">{{ busy() ? 'Running…' : 'Run' }}</button>
      </div>
      <div class="chips">
        @for (s of universe; track s) {
          <label class="chip" [class.on]="selected().includes(s)"><input type="checkbox" [checked]="selected().includes(s)" (change)="toggle(s)" />{{ s.replace('USDT','') }}</label>
        }
      </div>
      <div class="note">{{ signals()[signal()] }}</div>
    </app-panel>

    @if (error()) { <div class="error">{{ error() }}</div> }
    @if (res(); as r) {
      <div class="kpis">
        <app-kpi label="CAGR" [value]="(r.metrics.cagr | pct:1)" [polarity]="r.metrics.cagr" [hint]="'total ' + (r.metrics.total_return | pct:1)" />
        <app-kpi label="Realised vol" [value]="(r.metrics.ann_vol | pct:1:false)" [hint]="'target ' + (r.target_vol | pct:0:false)" />
        <app-kpi label="Sharpe" [value]="(r.metrics.sharpe | num:2)" [hint]="r.benchmark + ' B&H: ' + (r.benchmark_metrics.sharpe | num:2)" />
        <app-kpi label="Max drawdown" [value]="(r.metrics.max_drawdown | pct:1)" [hint]="r.benchmark + ' B&H: ' + pctOf(r.benchmark_metrics.max_drawdown)" />
        <app-kpi [label]="'Correlation to ' + r.benchmark" [value]="(r.metrics.corr_to_benchmark | num:2)" hint="daily returns" />
        <app-kpi label="Avg gross leverage" [value]="(r.metrics.avg_gross_leverage | num:2) + 'x'" [hint]="'avg net ' + (r.metrics.avg_net_exposure | num:2) + 'x'" />
        <app-kpi label="Turnover / fees" [value]="(r.metrics.turnover_ann | num:1) + 'x / yr'" [hint]="'fees ' + (r.metrics.fees_paid | pct:2:false)" />
      </div>

      <div class="grid g-2-1">
        <app-panel title="Growth of $1" subtitle="vol-targeted trend portfolio vs buy & hold">
          <app-chart [options]="equityChart()" height="330px" />
        </app-panel>
        <app-panel title="Crisis behaviour" [subtitle]="'monthly returns vs ' + r.benchmark">
          <app-chart [options]="smileChart()" height="250px" />
          @if (r.crisis.worst_quintile_bench != null) {
            <div class="note">In {{ r.benchmark }}'s worst 20% of months (avg {{ pctOf(r.crisis.worst_quintile_bench) }}) the portfolio averaged
              <b [class.up]="r.crisis.worst_quintile_strategy > 0" [class.down]="r.crisis.worst_quintile_strategy < 0">{{ pctOf(r.crisis.worst_quintile_strategy) }}</b>.
              In its best 20% (avg {{ pctOf(r.crisis.best_quintile_bench) }}) it averaged {{ pctOf(r.crisis.best_quintile_strategy) }}.
              A "smile" shape (gains in both tails) is the classic managed-futures profile.</div>
          }
        </app-panel>
      </div>

      <div class="grid g2">
        <app-panel title="Risk: realised volatility vs target" subtitle="60-day rolling, annualised">
          <app-chart [options]="volChart()" height="230px" />
        </app-panel>
        <app-panel title="Exposure" subtitle="gross = sum of |weights|, net = longs − shorts (× NAV)">
          <app-chart [options]="levChart()" height="230px" />
        </app-panel>
      </div>

      <app-panel title="Positions over time" subtitle="weekly snapshot of each market's weight (× NAV): orange = long, blue = short">
        <app-chart [options]="posChart()" height="300px" />
      </app-panel>

      <div class="grid">
        <app-panel title="Monthly returns" subtitle="the standard managed-futures factsheet table">
          <div class="table-wrap">
            <table class="months">
              <thead><tr><th>Year</th>@for (m of months; track m) { <th>{{ m }}</th> }<th>Year</th></tr></thead>
              <tbody>
                @for (y of years(); track y) {
                  <tr><td>{{ y }}</td>
                    @for (m of months; track $index) {
                      <td [style.background]="cell(r.monthly[y][$index + 1])">{{ r.monthly[y][$index + 1] == null ? '' : (r.monthly[y][$index + 1] | pct:1) }}</td>
                    }
                    <td><b [class.up]="r.monthly[y].year > 0" [class.down]="r.monthly[y].year < 0">{{ r.monthly[y].year | pct:1 }}</b></td></tr>
                }
              </tbody>
            </table>
          </div>
        </app-panel>
        <app-panel title="Attribution by market" subtitle="sum of daily P&amp;L contributions">
          <div class="table-wrap"><table>
            <thead><tr><th>Market</th><th>P&amp;L contrib.</th><th>Signal now</th><th>Weight now</th><th>Vol</th><th>Time long</th></tr></thead>
            <tbody>
              @for (a of r.assets; track a.symbol) {
                <tr><td><b>{{ a.symbol.replace('USDT','') }}</b></td>
                  <td [class.up]="a.pnl_contribution > 0" [class.down]="a.pnl_contribution < 0">{{ a.pnl_contribution | pct:1 }}</td>
                  <td>{{ a.current_signal | num:2 }}</td><td>{{ a.current_weight | num:2 }}x</td>
                  <td>{{ a.vol | pct:0:false }}</td><td>{{ a.long_share | pct:0:false }}</td></tr>
              }
            </tbody>
          </table></div>
        </app-panel>
      </div>
      <div class="note">Spot prices are used as a proxy for perpetual futures. A production version would trade perps or dated futures and
        include funding/roll costs, slippage from the order-book model, and walk-forward validation of the signal parameters.</div>
    } @else if (busy()) { <div class="loading">Running backtest…</div> }
  </div>`,
  styles: [`
    .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
    .chip { display: inline-flex; align-items: center; gap: 4px; padding: 2px 10px; border-radius: 999px; border: 1px solid #383838;
      color: var(--ink-2); cursor: pointer; font-size: 12px; }
    .chip.on { border-color: var(--accent); color: var(--ink); background: #1d2733; }
    .chip input { display: none; }
    .months td { text-align: center; font-size: 11px; padding: 4px 3px; }
  `],
})
export class CtaPage {
  private api = inject(Api);
  universe = UNIVERSE;
  months = MONTHS;
  signals = signal<Record<string, string>>({});
  signalList = computed(() => Object.entries(this.signals()));
  selected = signal<string[]>([...UNIVERSE]);
  signal = signal('ewmac');
  targetVol = signal(0.2);
  maxLev = signal(2);
  rebalance = signal(1);
  fee = signal(10);
  lookback = signal(730);
  allowShort = signal(true);
  res = signal<any>(null);
  busy = signal(false);
  error = signal('');

  years = computed(() => Object.keys(this.res()?.monthly ?? {}).sort());

  constructor() {
    this.api.get('/cta/signals').subscribe((s) => this.signals.set(s));
    this.run();
  }

  toggle(s: string) {
    this.selected.update((xs) => (xs.includes(s) ? xs.filter((x) => x !== s) : [...xs, s]));
  }
  pctOf(v: number | null | undefined) { return pct(v, 1); }
  cell(v: number | null | undefined) {
    if (v == null) return 'transparent';
    const a = Math.min(Math.abs(v) / 0.08, 1) * 0.55;
    return v >= 0 ? `rgba(10,172,35,${a})` : `rgba(235,98,99,${a})`;
  }

  run() {
    this.busy.set(true);
    this.error.set('');
    this.api.post('/cta/backtest', {
      symbols: this.selected(), signal: this.signal(), target_vol: this.targetVol(), max_leverage: +this.maxLev(),
      rebalance_days: +this.rebalance(), fee_bps: +this.fee(), lookback_days: this.lookback(), allow_short: this.allowShort(),
    }).subscribe({
      next: (r) => { this.res.set(r); this.busy.set(false); },
      error: (e) => { this.error.set(e.message); this.busy.set(false); },
    });
  }

  private x = computed(() => (this.res()?.timeline.time ?? []).map((t: number) => dt(t, false)));

  equityChart = computed(() => {
    const r = this.res();
    if (!r) return null;
    const tl = r.timeline;
    const lines: any[] = [
      { name: 'Trend portfolio', data: tl.equity, color: SERIES[0], width: 2.5 },
      { name: r.benchmark + ' buy & hold', data: tl.benchmark, color: '#8a8a8a', width: 1.5, dash: 'dashed' },
      { name: 'Equal-weight buy & hold', data: tl.equal_weight, color: SERIES[3], width: 1.5, dash: 'dotted' },
    ];
    return {
      legend: { data: lines.map((l) => l.name) },
      grid: { left: 50, right: 16, top: 30, bottom: 28 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => v?.toFixed(3) }),
      xAxis: { type: 'category', data: this.x(), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'log', logBase: 2, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => v.toFixed(2) } }),
        min: (e: any) => e.min * 0.95, max: (e: any) => e.max * 1.05 },
      series: lines.map((l) => ({ name: l.name, type: 'line', data: l.data, showSymbol: false,
        lineStyle: { width: l.width, color: l.color, type: l.dash ?? 'solid' }, itemStyle: { color: l.color } })),
    };
  });

  smileChart = computed(() => {
    const r = this.res();
    if (!r) return null;
    return {
      grid: { left: 56, right: 16, top: 12, bottom: 40 },
      tooltip: tooltipStyle({ formatter: (p: any) => `${r.benchmark}: ${pct(p.value[0], 1)}<br/>Portfolio: ${pct(p.value[1], 1)}` }),
      xAxis: { type: 'value', name: r.benchmark + ' month', nameLocation: 'middle', nameGap: 26, nameTextStyle: { color: INK2 },
        ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      yAxis: { type: 'value', ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      series: [{ type: 'scatter', data: r.smile, symbolSize: 9, itemStyle: { color: SERIES[0], borderColor: '#191919', borderWidth: 2 } }],
    };
  });

  volChart = computed(() => {
    const r = this.res();
    if (!r) return null;
    return {
      grid: { left: 50, right: 16, top: 14, bottom: 28 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => pct(v, 1, false) }),
      xAxis: { type: 'category', data: this.x(), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', min: 0, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      series: [{ name: 'Realised vol', type: 'line', showSymbol: false, data: r.timeline.realized_vol,
        lineStyle: { width: 1.5, color: SERIES[6] }, itemStyle: { color: SERIES[6] },
        markLine: { silent: true, symbol: 'none', lineStyle: { color: '#aaa', type: 'dashed' },
          label: { color: INK2, formatter: 'target', position: 'insideEndTop' }, data: [{ yAxis: r.target_vol }] } }],
    };
  });

  levChart = computed(() => {
    const r = this.res();
    if (!r) return null;
    return {
      legend: { data: ['Gross', 'Net'] },
      grid: { left: 50, right: 16, top: 30, bottom: 28 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => v?.toFixed(2) + 'x' }),
      xAxis: { type: 'category', data: this.x(), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => v + 'x' } }) },
      series: [
        { name: 'Gross', type: 'line', showSymbol: false, data: r.timeline.gross_leverage, lineStyle: { width: 1.5, color: SERIES[0] }, itemStyle: { color: SERIES[0] } },
        { name: 'Net', type: 'line', showSymbol: false, data: r.timeline.net_exposure, lineStyle: { width: 1.5, color: SERIES[1] }, itemStyle: { color: SERIES[1] } },
      ],
    };
  });

  posChart = computed(() => {
    const r = this.res();
    if (!r) return null;
    const syms = r.symbols as string[];
    const times = r.positions.time.map((t: number) => dt(t, false));
    const data: any[] = [];
    let maxAbs = 0.01;
    syms.forEach((s, i) => r.positions.weights[s].forEach((w: number, j: number) => {
      data.push([j, i, w]);
      maxAbs = Math.max(maxAbs, Math.abs(w ?? 0));
    }));
    return {
      grid: { left: 60, right: 70, top: 8, bottom: 28 },
      tooltip: tooltipStyle({ formatter: (p: any) => `${syms[p.value[1]]} · ${times[p.value[0]]}<br/>weight ${p.value[2]?.toFixed(2)}x` }),
      xAxis: { type: 'category', data: times, ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'category', data: syms.map((s) => s.replace('USDT', '')), inverse: true, ...axisStyle({ splitLine: { show: false } }) },
      visualMap: { min: -maxAbs, max: maxAbs, orient: 'vertical', right: 0, top: 'center', itemHeight: 140, textStyle: { color: INK2 },
        formatter: (v: number) => v.toFixed(2) + 'x', inRange: { color: ['#338ced', '#383838', '#e76624'] } },
      series: [{ type: 'heatmap', data, itemStyle: { borderColor: '#191919', borderWidth: 1 }, emphasis: { itemStyle: { borderColor: INK } } }],
    };
  });
}
