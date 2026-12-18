import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { Chart, INK, INK2, SERIES, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, compact, dt, pct, usd } from '../core/fmt';
import { Kpi, Panel } from '../core/ui';

interface Row { symbol: string; weight: number; }

@Component({
  selector: 'app-risk',
  imports: [Chart, Kpi, Panel, FormsModule, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Portfolio Risk</h1>
        <p>Risk report for a fixed-weight crypto portfolio: return and risk statistics, historical and parametric VaR, where the risk comes from
          (Euler risk contributions), correlation structure, beta-implied stress scenarios and a bootstrap Monte Carlo of future P&amp;L.</p>
      </div>
    </div>

    <app-panel title="Portfolio definition" subtitle="weights are normalised to 100% gross exposure; negative weight = short">
      <div class="controls" style="align-items:flex-start">
        <div class="weights">
          @for (r of rows(); track $index) {
            <div class="wrow">
              <input [ngModel]="r.symbol" (ngModelChange)="setRow($index, 'symbol', $event)" style="width:120px" spellcheck="false" />
              <input type="number" step="0.05" [ngModel]="r.weight" (ngModelChange)="setRow($index, 'weight', $event)" style="width:80px" />
              <span class="muted mono" style="width:56px;text-align:right">{{ normWeight(r.weight) | pct:1:false }}</span>
              <button class="small" (click)="remove($index)" [disabled]="rows().length <= 1" title="remove">✕</button>
            </div>
          }
          <button class="small" (click)="add()">+ add asset</button>
        </div>
        <div class="controls" style="max-width:640px">
          <label class="field">History
            <select [(ngModel)]="lookback">
              @for (o of [[90,'90 days'],[180,'180 days'],[365,'1 year'],[730,'2 years']]; track o[0]) { <option [ngValue]="o[0]">{{ o[1] }}</option> }
            </select>
          </label>
          <label class="field">Return interval
            <select [(ngModel)]="interval"><option value="1d">1d</option><option value="4h">4h</option><option value="1h">1h</option></select>
          </label>
          <label class="field">Portfolio value ($)
            <input type="number" [(ngModel)]="value" step="100000" style="width:130px" />
          </label>
          <label class="field">VaR horizon (periods)
            <input type="number" [(ngModel)]="horizon" min="1" max="30" style="width:80px" />
          </label>
          <label class="field">MC horizon (periods)
            <input type="number" [(ngModel)]="mcHorizon" min="5" max="365" style="width:80px" />
          </label>
          <button class="primary" (click)="run()" [disabled]="busy()">{{ busy() ? 'Running…' : 'Run risk report' }}</button>
        </div>
      </div>
    </app-panel>

    @if (error()) { <div class="error">{{ error() }}</div> }
    @if (rep(); as r) {
      <div class="kpis">
        <app-kpi label="Ann. return" [value]="(r.portfolio.ann_return | pct:1)" [polarity]="r.portfolio.ann_return" [hint]="'total ' + (r.portfolio.total_return | pct:1)" />
        <app-kpi label="Ann. volatility" [value]="(r.portfolio.ann_vol | pct:1:false)" />
        <app-kpi label="Sharpe (rf=0)" [value]="(r.portfolio.sharpe | num:2)" [hint]="'Sortino ' + (r.portfolio.sortino | num:2)" />
        <app-kpi label="Max drawdown" [value]="(r.portfolio.max_drawdown | pct:1)" [hint]="'Calmar ' + (r.portfolio.calmar | num:2)" />
        <app-kpi [label]="'Beta to ' + r.benchmark" [value]="(r.portfolio.beta | num:2)" />
        <app-kpi [label]="r.var.horizon_periods + '-period VaR 95%'" [value]="(r.var.dollar_historical_95 | usd)" [hint]="'historical · ' + (r.var.historical_95 | pct:2:false)" />
        <app-kpi [label]="r.var.horizon_periods + '-period VaR 99%'" [value]="(r.var.dollar_historical_99 | usd)" [hint]="'CVaR 99%: ' + (r.var.cvar_99 | pct:2:false)" />
      </div>

      <div class="grid g-2-1">
        <app-panel title="Cumulative return" [subtitle]="dt(r.start) + ' → ' + dt(r.end) + ' · growth of $1'">
          <app-chart [options]="equityChart()" height="300px" />
        </app-panel>
        <app-panel title="Weight vs. risk contribution" subtitle="share of portfolio variance (Euler)">
          <app-chart [options]="contribChart()" height="300px" />
        </app-panel>
      </div>

      <div class="grid g2">
        <app-panel title="Drawdown & rolling volatility" subtitle="30-period rolling, annualised">
          <app-chart [options]="ddChart()" height="260px" />
        </app-panel>
        <app-panel title="Return correlation" subtitle="Pearson, on period returns">
          <app-chart [options]="corrChart()" height="260px" />
        </app-panel>
      </div>

      <app-panel title="Asset breakdown">
        <div class="table-wrap">
          <table>
            <thead><tr><th>Asset</th><th>Weight</th><th>Risk contrib.</th><th>Ann. return</th><th>Ann. vol</th><th>Sharpe</th>
              <th>Max DD</th><th>Beta</th><th>VaR 95% (1p)</th><th>CVaR 95%</th><th>Skew</th><th>Kurtosis</th></tr></thead>
            <tbody>
              @for (a of r.assets; track a.symbol) {
                <tr>
                  <td><b>{{ a.symbol }}</b></td><td>{{ a.weight | pct:1:false }}</td><td>{{ a.risk_contribution | pct:1:false }}</td>
                  <td [class.up]="a.ann_return > 0" [class.down]="a.ann_return < 0">{{ a.ann_return | pct:1 }}</td>
                  <td>{{ a.ann_vol | pct:1:false }}</td><td>{{ a.sharpe | num:2 }}</td><td>{{ a.max_drawdown | pct:1 }}</td>
                  <td>{{ a.beta | num:2 }}</td><td>{{ a.var_95 | pct:2:false }}</td><td>{{ a.cvar_95 | pct:2:false }}</td>
                  <td>{{ a.skew | num:2 }}</td><td>{{ a.kurtosis | num:2 }}</td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      </app-panel>

      <div class="grid g2">
        <app-panel [title]="'Scenario analysis: ' + r.benchmark + ' shock'" subtitle="first-order, beta-implied P&L">
          <table>
            <thead><tr><th>{{ r.benchmark }} move</th>
              @for (a of r.assets; track a.symbol) { <th>{{ a.symbol.replace('USDT','') }}</th> }
              <th>Portfolio P&amp;L</th></tr></thead>
            <tbody>
              @for (s of r.scenarios; track s.shock) {
                <tr>
                  <td [class.up]="s.shock > 0" [class.down]="s.shock < 0">{{ s.shock | pct:0 }}</td>
                  @for (a of s.assets; track a.symbol) { <td>{{ a.move | pct:1 }}</td> }
                  <td [class.up]="s.portfolio_pnl > 0" [class.down]="s.portfolio_pnl < 0"><b>{{ s.portfolio_pnl | usd }}</b></td>
                </tr>
              }
            </tbody>
          </table>
          <div class="note" style="margin-top:10px"><b>Historical stress:</b> the portfolio on the 5 worst {{ r.benchmark }} periods in the window</div>
          <table style="margin-top:4px">
            <thead><tr><th>Date</th><th>{{ r.benchmark }}</th><th>Portfolio</th><th>P&amp;L</th></tr></thead>
            <tbody>
              @for (s of r.stress_days; track s.time) {
                <tr><td>{{ s.time | dt:showTime() }}</td><td class="down">{{ s.benchmark | pct:2 }}</td>
                  <td [class.down]="s.portfolio < 0" [class.up]="s.portfolio > 0">{{ s.portfolio | pct:2 }}</td>
                  <td>{{ s.portfolio * r.portfolio_value | usd }}</td></tr>
              }
            </tbody>
          </table>
        </app-panel>
        <app-panel title="Monte Carlo: portfolio value" [subtitle]="r.monte_carlo.n_paths + ' bootstrap paths · ' + r.monte_carlo.horizon + ' periods'">
          <div class="kpis" style="margin-bottom:8px">
            <app-kpi label="P(loss)" [value]="(r.monte_carlo.prob_loss | pct:1:false)" />
            <app-kpi label="Median outcome" [value]="(last(r.monte_carlo.percentiles['50']) | usd)" />
            <app-kpi label="VaR 95% @ horizon" [value]="(r.monte_carlo.var_95 | usd)" />
            <app-kpi label="VaR 99% @ horizon" [value]="(r.monte_carlo.var_99 | usd)" />
          </div>
          <app-chart [options]="mcChart()" height="240px" />
          <div class="note">Resamples whole historical periods (all assets together), which keeps correlations and fat tails without assuming normal returns.</div>
        </app-panel>
      </div>
      <div class="note">Data sources: @for (e of sourceList(); track e[0]) { <span class="badge" style="margin-right:4px">{{ e[0] }}: {{ e[1].source }}@if (e[1].excluded_bad_bars) { · {{ e[1].excluded_bad_bars }} flagged bars excluded }</span> }</div>
    } @else if (busy()) { <div class="loading">Computing…</div> }
  </div>`,
  styles: [`
    .weights { display: flex; flex-direction: column; gap: 6px; padding-right: 24px; border-right: 1px solid var(--border); }
    .wrow { display: flex; gap: 6px; align-items: center; }
  `],
})
export class RiskPage {
  private api = inject(Api);
  rows = signal<Row[]>([
    { symbol: 'BTCUSDT', weight: 0.4 }, { symbol: 'ETHUSDT', weight: 0.25 }, { symbol: 'SOLUSDT', weight: 0.15 },
    { symbol: 'BNBUSDT', weight: 0.1 }, { symbol: 'LINKUSDT', weight: 0.1 },
  ]);
  lookback = signal(365);
  interval = signal('1d');
  value = signal(1_000_000);
  horizon = signal(1);
  mcHorizon = signal(30);
  rep = signal<any>(null);
  busy = signal(false);
  error = signal('');
  dt = dt;

  gross = computed(() => this.rows().reduce((s, r) => s + Math.abs(+r.weight || 0), 0) || 1);
  showTime = computed(() => this.rep()?.interval !== '1d');
  sourceList = computed(() => Object.entries(this.rep()?.data_sources ?? {}) as [string, any][]);

  constructor() { this.run(); }

  normWeight(w: number) { return (+w || 0) / this.gross(); }
  setRow(i: number, k: keyof Row, v: any) {
    this.rows.update((rs) => rs.map((r, j) => (j === i ? { ...r, [k]: k === 'symbol' ? String(v).toUpperCase() : +v } : r)));
  }
  add() { this.rows.update((rs) => [...rs, { symbol: 'XRPUSDT', weight: 0.1 }]); }
  remove(i: number) { this.rows.update((rs) => rs.filter((_, j) => j !== i)); }
  last(a: number[]) { return a[a.length - 1]; }

  run() {
    const weights: Record<string, number> = {};
    for (const r of this.rows()) if (r.symbol && +r.weight) weights[r.symbol.trim()] = (weights[r.symbol.trim()] || 0) + +r.weight;
    this.busy.set(true);
    this.error.set('');
    this.api.post('/risk/portfolio', {
      weights, lookback_days: this.lookback(), interval: this.interval(), portfolio_value: +this.value(),
      var_horizon: +this.horizon(), mc_horizon: +this.mcHorizon(),
    }).subscribe({
      next: (r) => { this.rep.set(r); this.busy.set(false); },
      error: (e) => { this.error.set(e.message); this.busy.set(false); },
    });
  }

  private x = computed(() => { const r = this.rep(); return r ? r.timeline.time.map((t: number) => dt(t, r.interval !== '1d')) : []; });

  equityChart = computed(() => {
    const r = this.rep();
    if (!r) return null;
    const lines = [
      { name: 'Portfolio', data: r.timeline.portfolio_equity, color: SERIES[0], width: 2.5 },
      { name: r.benchmark + ' (benchmark)', data: r.timeline.benchmark_equity, color: '#8a8a8a', width: 1.5, dashed: true },
    ];
    return {
      legend: { data: lines.map((l) => l.name), textStyle: { color: INK2 } },
      grid: { left: 50, right: 16, top: 30, bottom: 28 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => v?.toFixed(3) }),
      xAxis: { type: 'category', data: this.x(), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', scale: true, ...axisStyle() },
      series: lines.map((l) => ({
        name: l.name, type: 'line', showSymbol: false, data: l.data,
        lineStyle: { width: l.width, color: l.color, type: l.dashed ? 'dashed' : 'solid' }, itemStyle: { color: l.color },
      })),
    };
  });

  contribChart = computed(() => {
    const r = this.rep();
    if (!r) return null;
    const names = r.assets.map((a: any) => a.symbol.replace('USDT', ''));
    return {
      legend: { data: ['Weight', 'Risk contribution'], textStyle: { color: INK2 } },
      grid: { left: 56, right: 16, top: 30, bottom: 24 },
      tooltip: tooltipStyle({ trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v: number) => pct(v, 1, false) }),
      xAxis: { type: 'value', ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      yAxis: { type: 'category', data: names, inverse: true, ...axisStyle({ splitLine: { show: false } }) },
      series: [
        { name: 'Weight', type: 'bar', data: r.assets.map((a: any) => a.weight), itemStyle: { color: SERIES[0], borderRadius: [0, 4, 4, 0] }, barGap: '15%', barMaxWidth: 14 },
        { name: 'Risk contribution', type: 'bar', data: r.assets.map((a: any) => a.risk_contribution), itemStyle: { color: SERIES[1], borderRadius: [0, 4, 4, 0] }, barMaxWidth: 14 },
      ],
    };
  });

  ddChart = computed(() => {
    const r = this.rep();
    if (!r) return null;
    const x = this.x();
    return {
      grid: [{ left: 56, right: 16, top: 22, height: '36%' }, { left: 56, right: 16, top: '62%', height: '30%' }],
      title: [
        { text: 'Drawdown', textStyle: { color: INK2, fontSize: 11, fontWeight: 'normal' }, left: 56, top: 0 },
        { text: 'Rolling vol (ann.)', textStyle: { color: INK2, fontSize: 11, fontWeight: 'normal' }, left: 56, top: '54%' },
      ],
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => pct(v, 1, false) }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      xAxis: [
        { type: 'category', data: x, gridIndex: 0, ...axisStyle({ axisLabel: { show: false }, splitLine: { show: false } }) },
        { type: 'category', data: x, gridIndex: 1, ...axisStyle({ splitLine: { show: false } }) },
      ],
      yAxis: [
        { type: 'value', gridIndex: 0, max: 0, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
        { type: 'value', gridIndex: 1, splitNumber: 2, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      ],
      series: [
        { name: 'Drawdown', type: 'line', showSymbol: false, data: r.timeline.portfolio_drawdown, xAxisIndex: 0, yAxisIndex: 0,
          lineStyle: { width: 1.5, color: '#eb6263' }, itemStyle: { color: '#eb6263' }, areaStyle: { color: 'rgba(235,98,99,.15)' } },
        { name: 'Rolling vol', type: 'line', showSymbol: false, data: r.timeline.portfolio_rolling_vol, xAxisIndex: 1, yAxisIndex: 1,
          lineStyle: { width: 1.5, color: SERIES[6] }, itemStyle: { color: SERIES[6] } },
      ],
    };
  });

  corrChart = computed(() => {
    const r = this.rep();
    if (!r) return null;
    const names = r.symbols.map((s: string) => s.replace('USDT', ''));
    const data: any[] = [];
    r.correlation.forEach((row: number[], i: number) => row.forEach((v, j) => data.push([j, i, v])));
    return {
      grid: { left: 60, right: 70, top: 8, bottom: 30 },
      tooltip: tooltipStyle({ formatter: (p: any) => `${names[p.value[1]]} / ${names[p.value[0]]}: <b>${p.value[2].toFixed(2)}</b>` }),
      xAxis: { type: 'category', data: names, ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'category', data: names, inverse: true, ...axisStyle({ splitLine: { show: false } }) },
      // diverging: blue (negative) <-> neutral gray <-> orange (positive)
      visualMap: { min: -1, max: 1, calculable: false, orient: 'vertical', right: 0, top: 'center', itemHeight: 140,
        textStyle: { color: INK2 }, inRange: { color: ['#338ced', '#383838', '#e76624'] } },
      series: [{ type: 'heatmap', data, label: { show: names.length <= 8, color: INK, fontSize: 11, formatter: (p: any) => p.value[2].toFixed(2) },
        itemStyle: { borderColor: '#191919', borderWidth: 2 } }],
    };
  });

  mcChart = computed(() => {
    const r = this.rep();
    if (!r) return null;
    const p = r.monte_carlo.percentiles;
    const x = p['50'].map((_: number, i: number) => i + 1);
    const band = (lo: number[], hi: number[], name: string, alpha: number) => [
      { name: name + ' lo', type: 'line', data: lo, stack: name, lineStyle: { opacity: 0 }, showSymbol: false, silent: true, tooltip: { show: false } },
      { name, type: 'line', data: hi.map((v, i) => v - lo[i]), stack: name, lineStyle: { opacity: 0 }, showSymbol: false,
        areaStyle: { color: `rgba(51,140,237,${alpha})` }, silent: true, tooltip: { show: false } },
    ];
    return {
      grid: { left: 64, right: 16, top: 12, bottom: 28 },
      tooltip: tooltipStyle({
        trigger: 'axis',
        formatter: (ps: any[]) => {
          const i = ps[0].dataIndex;
          return `Period ${i + 1}<br/>95th: ${usd(p['95'][i])}<br/>75th: ${usd(p['75'][i])}<br/><b>Median: ${usd(p['50'][i])}</b><br/>25th: ${usd(p['25'][i])}<br/>5th: ${usd(p['5'][i])}`;
        },
      }),
      xAxis: { type: 'category', data: x, ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', scale: true, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => compact(v, '$') } }) },
      series: [
        ...band(p['5'], p['95'], '5–95%', 0.14),
        ...band(p['25'], p['75'], '25–75%', 0.28),
        { name: 'Median', type: 'line', data: p['50'], showSymbol: false, lineStyle: { width: 2, color: SERIES[0] }, itemStyle: { color: SERIES[0] } },
        { name: 'Start', type: 'line', data: x.map(() => r.portfolio_value), showSymbol: false, lineStyle: { width: 1, color: '#777', type: 'dashed' }, silent: true },
      ],
    };
  });
}
