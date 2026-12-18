import { Component, OnDestroy, computed, effect, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { Chart, DOWN, GRID, INK2, SERIES, UP, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, dt, pct, price } from '../core/fmt';
import { SymbolPicker } from '../core/symbol-picker';
import { Kpi, Panel } from '../core/ui';

@Component({
  selector: 'app-asset',
  imports: [Chart, Kpi, Panel, FormsModule, SymbolPicker, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Asset Analytics</h1>
        <p>Price action with trend, volatility and momentum indicators, plus perpetual funding rates (the cost of leverage, a common sentiment and crowding signal).</p>
      </div>
    </div>
    <div class="controls">
      <app-symbol [(value)]="sym" />
      <label class="field">Interval
        <select [(ngModel)]="interval">
          @for (i of intervals; track i) { <option [value]="i">{{ i }}</option> }
        </select>
      </label>
      <label class="field">Bars
        <select [(ngModel)]="limit">
          @for (n of [200, 500, 1000]; track n) { <option [ngValue]="n">{{ n }}</option> }
        </select>
      </label>
      <label class="field check"><input type="checkbox" [(ngModel)]="showSma" /> SMA 20/50</label>
      <label class="field check"><input type="checkbox" [(ngModel)]="showBb" /> Bollinger (20, 2σ)</label>
      <label class="field check"><input type="checkbox" [(ngModel)]="showVwap" /> VWAP</label>
      <span class="spacer"></span>
      @if (k(); as d) { <span class="badge">source: {{ d.source }}</span> }
    </div>
    @if (error()) { <div class="error">{{ error() }}</div> }
    @if (k(); as d) {
      <div class="kpis">
        <app-kpi label="Last" [value]="(d.stats.last | price)" [sub]="pctOf(d.stats.window_return) + ' over window'" [polarity]="d.stats.window_return" />
        <app-kpi label="Realized vol (ann.)" [value]="(d.stats.realized_vol_ann | pct:1:false)" [hint]="'last 20 bars: ' + (d.stats.realized_vol_ann_last20 | pct:1:false)" />
        <app-kpi label="ATR(14) / price" [value]="(d.stats.atr_pct | pct:2:false)" hint="typical bar range" />
        <app-kpi label="RSI(14)" [value]="(d.stats.rsi14 | num:1)" [hint]="rsiHint(d.stats.rsi14)" />
        <app-kpi label="Trend" [value]="d.stats.above_sma50 == null ? '—' : d.stats.above_sma50 ? 'Above SMA50' : 'Below SMA50'"
                 hint="close vs. 50-bar SMA" />
        <app-kpi label="Max drawdown (window)" [value]="(d.stats.max_drawdown | pct:1)" />
        <app-kpi label="Quote volume (window)" [value]="(d.stats.quote_volume | compact:'$')" />
      </div>
      <app-panel [title]="d.symbol + ' · ' + d.interval" subtitle="candles · volume · RSI(14) with 70/30 bands · drag the slider to zoom">
        <app-chart [options]="priceChart()" height="620px" />
      </app-panel>
    } @else if (!error()) { <div class="loading">Loading…</div> }

    <app-panel title="Contract specs" subtitle="exchange trading rules (reference data) every order must satisfy">
      @if (specs().length) {
        <table>
          <thead><tr><th>Instrument</th><th>Market</th><th>Type</th><th>Tick size</th><th>Lot step</th><th>Min qty</th>
            <th>Min order value</th><th>Multiplier</th><th>Delivery</th><th>Min order at last price</th></tr></thead>
          <tbody>
            @for (c of specs(); track c.symbol + c.market) {
              <tr><td><b>{{ c.symbol }}</b></td><td>{{ c.market === 'usdm' ? 'USD-M futures' : 'Spot' }}</td><td class="muted">{{ c.contract_type }}</td>
                <td>{{ c.tick_size }}</td><td>{{ c.step_size }}</td><td>{{ c.min_qty }}</td><td>\${{ c.min_notional }}</td>
                <td>{{ c.contract_multiplier }}</td><td>{{ c.delivery_date ? (c.delivery_date | dt:false) : '—' }}</td>
                <td class="muted">{{ minOrder(c) }}</td></tr>
            }
          </tbody>
        </table>
        <div class="note" style="margin-top:6px">Prices must be multiples of the tick size and quantities multiples of the lot step. The paper blotter
          and the live impact estimate round orders to these rules. Source: {{ specs()[0].source }}.</div>
      } @else { <div class="note">No contract specs for {{ sym() }} yet.</div> }
    </app-panel>

    <app-panel title="Perpetual funding rate" subtitle="USD-M futures, paid every 8h; positive = longs pay shorts">
      @if (funding(); as f) {
        @if (f.available) {
          <div class="kpis" style="margin-bottom:10px">
            <app-kpi label="Last funding" [value]="(f.last | pct:4)" [polarity]="f.last" />
            <app-kpi label="Annualized (last)" [value]="(f.annualized_last | pct:1)" [polarity]="f.annualized_last" />
            <app-kpi label="Annualized (avg)" [value]="(f.annualized_mean | pct:1)" [polarity]="f.annualized_mean" />
            <app-kpi label="Positive periods" [value]="(f.positive_share | pct:0:false)" />
          </div>
          <app-chart [options]="fundingChart()" height="220px" />
        } @else {
          <div class="note">{{ f.reason }}</div>
        }
      } @else { <div class="note">Loading…</div> }
    </app-panel>
  </div>`,
})
export class AssetPage implements OnDestroy {
  private api = inject(Api);
  symbol = input<string>(); // from ?symbol= query param
  sym = signal('BTCUSDT');
  interval = signal('1h');
  limit = signal(500);
  showSma = signal(true);
  showBb = signal(false);
  showVwap = signal(false);
  intervals = ['5m', '15m', '1h', '4h', '1d', '1w'];
  k = signal<any>(null);
  funding = signal<any>(null);
  specs = signal<any[]>([]);
  error = signal('');
  private timer = setInterval(() => this.load(), 30_000);

  constructor() {
    effect(() => { const s = this.symbol(); if (s) this.sym.set(s.toUpperCase()); });
    effect(() => { this.sym(); this.interval(); this.limit(); this.load(); });
    effect(() => {
      const s = this.sym();
      this.api.get<any[]>('/instruments', { symbol: s }).subscribe({ next: (x) => this.specs.set(x), error: () => this.specs.set([]) });
    });
    effect(() => {
      const s = this.sym();
      this.funding.set(null);
      this.api.get('/market/funding', { symbol: s }).subscribe({
        next: (f) => this.funding.set(f),
        error: (e) => this.funding.set({ available: false, reason: e.message }),
      });
    });
  }

  load() {
    this.api.get('/market/klines', { symbol: this.sym(), interval: this.interval(), limit: this.limit() }).subscribe({
      next: (d) => { this.k.set(d); this.error.set(''); },
      error: (e) => { this.error.set(e.message); this.k.set(null); },
    });
  }

  priceChart = computed(() => {
    const d = this.k();
    if (!d) return null;
    const daily = ['1d', '1w'].includes(d.interval);
    const x = d.time.map((t: number) => dt(t, !daily));
    const candles = d.time.map((_: number, i: number) => [d.open[i], d.close[i], d.low[i], d.high[i]]);
    const overlays: any[] = [];
    const line = (name: string, data: any[], color: string, dashed = false) => ({
      name, type: 'line', data, showSymbol: false, xAxisIndex: 0, yAxisIndex: 0,
      lineStyle: { width: 1.5, color, type: dashed ? 'dashed' : 'solid' }, itemStyle: { color }, z: 3,
    });
    if (this.showSma()) overlays.push(line('SMA 20', d.sma20, SERIES[0]), line('SMA 50', d.sma50, SERIES[1]));
    if (this.showBb()) overlays.push(line('BB upper', d.bb_upper, SERIES[6], true), line('BB lower', d.bb_lower, SERIES[6], true));
    if (this.showVwap()) overlays.push(line('VWAP', d.vwap, SERIES[3]));
    const grids = [
      { left: 70, right: 16, top: 28, height: '56%' },
      { left: 70, right: 16, top: '67%', height: '10%' },
      { left: 70, right: 16, top: '82%', height: '10%' },
    ];
    const xa = (i: number) => ({
      type: 'category', data: x, gridIndex: i, boundaryGap: true,
      ...axisStyle({ axisLabel: { show: i === 2, color: INK2, fontSize: 11 }, splitLine: { show: false } }),
    });
    return {
      legend: { data: overlays.map((o) => o.name), textStyle: { color: INK2 }, top: 0, right: 16 },
      tooltip: tooltipStyle({
        trigger: 'axis', axisPointer: { type: 'cross', lineStyle: { color: '#555' }, crossStyle: { color: '#555' } },
        formatter: (ps: any[]) => {
          const i = ps[0].dataIndex;
          const chg = d.close[i] / d.open[i] - 1;
          return `<b>${x[i]}</b><br/>O ${price(d.open[i])} &nbsp;H ${price(d.high[i])}<br/>L ${price(d.low[i])} &nbsp;C ${price(d.close[i])}` +
            ` <span style="color:${chg >= 0 ? UP : DOWN}">${pct(chg)}</span><br/>Vol ${d.volume[i]?.toLocaleString()}` +
            `<br/>RSI ${d.rsi14[i]?.toFixed(1) ?? '—'}`;
        },
      }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: grids,
      xAxis: [xa(0), xa(1), xa(2)],
      yAxis: [
        { scale: true, gridIndex: 0, ...axisStyle(), name: '', position: 'left' },
        { scale: true, gridIndex: 1, ...axisStyle({ axisLabel: { show: false }, splitLine: { show: false } }), name: 'Volume', nameTextStyle: { color: INK2, align: 'left' } },
        { min: 0, max: 100, gridIndex: 2, interval: 50, ...axisStyle(), name: 'RSI', nameTextStyle: { color: INK2, align: 'left' } },
      ],
      dataZoom: [
        { type: 'inside', xAxisIndex: [0, 1, 2], start: Math.max(0, 100 - (300 / d.time.length) * 100), end: 100 },
        { type: 'slider', xAxisIndex: [0, 1, 2], bottom: 4, height: 16, borderColor: GRID, textStyle: { color: INK2 },
          fillerColor: 'rgba(51,140,237,.15)', dataBackground: { lineStyle: { color: '#555' }, areaStyle: { color: '#2a2a2a' } } },
      ],
      series: [
        { name: 'Price', type: 'candlestick', data: candles, xAxisIndex: 0, yAxisIndex: 0,
          itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN } },
        ...overlays,
        { name: 'Volume', type: 'bar', xAxisIndex: 1, yAxisIndex: 1,
          data: d.volume.map((v: number, i: number) => ({ value: v, itemStyle: { color: d.close[i] >= d.open[i] ? 'rgba(10,172,35,.55)' : 'rgba(235,98,99,.55)' } })) },
        { name: 'RSI', type: 'line', data: d.rsi14, xAxisIndex: 2, yAxisIndex: 2, showSymbol: false,
          lineStyle: { width: 1.5, color: SERIES[6] }, itemStyle: { color: SERIES[6] },
          markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: '#555', type: 'dashed' },
            data: [{ yAxis: 70 }, { yAxis: 30 }] } },
      ],
    };
  });

  fundingChart = computed(() => {
    const f = this.funding();
    if (!f?.available) return null;
    return {
      grid: { left: 60, right: 16, top: 12, bottom: 28 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => pct(v, 4) }),
      xAxis: { type: 'category', data: f.time.map((t: number) => dt(t)), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(3) + '%' } }) },
      series: [{
        type: 'bar', name: 'Funding', barMaxWidth: 6,
        data: f.rate.map((r: number) => ({ value: r, itemStyle: { color: r >= 0 ? UP : DOWN } })),
      }],
    };
  });

  pctOf(v: number | null) { return pct(v); }
  minOrder(c: any) {
    const last = this.k()?.stats?.last;
    if (!last) return '—';
    const lots = Math.max(Math.ceil(c.min_qty / c.step_size), Math.ceil(c.min_notional / (last * c.step_size)));
    const qty = lots * c.step_size;
    return `${+qty.toFixed(10)} ${c.base_asset ?? ''} ≈ $${(qty * last).toFixed(2)}`;
  }
  rsiHint(v: number | null) { return v == null ? '' : v >= 70 ? 'overbought zone' : v <= 30 ? 'oversold zone' : 'neutral'; }
  ngOnDestroy() { clearInterval(this.timer); }
}
