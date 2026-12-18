import { Component, OnDestroy, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { Chart, DOWN, INK2, SERIES, UP, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, compact, num, pct, price } from '../core/fmt';
import { Kpi, Panel } from '../core/ui';

@Component({
  selector: 'app-ticks',
  imports: [Chart, Kpi, Panel, FormsModule, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Tick Data</h1>
        <p>Every aggregated trade for a few liquid markets, stored in Postgres over a rolling window and analysed with Polars:
          bars resampled from ticks, <b>order-flow imbalance</b>, <b>price impact</b> (Kyle's lambda), the <b>volatility signature</b>
          (how measured volatility depends on sampling frequency), and the trade-size distribution.</p>
      </div>
      <span class="spacer"></span>
      <button (click)="ingest()">Fetch new ticks now</button>
    </div>
    <div class="controls">
      <label class="field">Market
        <select [(ngModel)]="sym">@for (s of symbols(); track s) { <option [value]="s">{{ s }}</option> }</select>
      </label>
      <label class="field">Window
        <select [(ngModel)]="minutes">
          @for (o of [[15,'15 min'],[60,'1 hour'],[240,'4 hours'],[1440,'24 hours']]; track o[0]) { <option [ngValue]="o[0]">{{ o[1] }}</option> }
        </select>
      </label>
      <label class="field">Bar size
        <select [(ngModel)]="bucket">@for (b of ['10s','30s','1m','5m']; track b) { <option [value]="b">{{ b }}</option> }</select>
      </label>
    </div>
    @if (error()) { <div class="error">{{ error() }}</div> }

    @if (d(); as x) {
      @if (!x.enough_data) {
        <app-panel><div class="note">Only {{ x.trades }} trades stored for {{ x.symbol }} in this window so far. The tick loop runs every 30s;
          the first run backfills the last hour.</div></app-panel>
      } @else {
        <div class="kpis">
          <app-kpi label="Trades" [value]="(x.trades | num:0)" [hint]="(x.summary.trades_per_second | num:1) + ' per second'" />
          <app-kpi label="VWAP" [value]="(x.summary.vwap | price)" [hint]="'last ' + priceOf(x.summary.last_price) + ' · TWAP ' + priceOf(x.summary.twap)" />
          <app-kpi label="Aggressive buy share" [value]="(x.summary.buy_share | pct:1:false)" [polarity]="x.summary.buy_share - 0.5"
                   [sub]="'net flow ' + compactUsd(x.summary.net_flow)" />
          <app-kpi label="Kyle's lambda" [value]="(x.impact.kyle_lambda_bps_per_musd | num:2) + ' bps / $1M'"
                   [hint]="'t = ' + (x.impact.t_stat | num:1) + ' · R² ' + (x.impact.r2 | num:2)" />
          <app-kpi label="OFI ↔ return" [value]="(x.impact.ofi_ret_corr_same | num:2)" [hint]="'next bar: ' + (x.impact.ofi_ret_corr_next | num:2)" />
          <app-kpi label="Trade size" [value]="compactUsd(x.summary.median_trade) + ' median'" [hint]="'mean ' + compactUsd(x.summary.mean_trade) + ' · p99 ' + compactUsd(x.summary.p99_trade)" />
        </div>

        <div class="grid g-2-1">
          <app-panel [title]="x.symbol + ' bars built from ticks'" [subtitle]="x.bucket + ' buckets · VWAP line · aggressive buy (up) vs sell (down) notional'">
            <app-chart [options]="barsChart()" height="360px" />
          </app-panel>
          <app-panel title="Price impact" subtitle="bar return vs net aggressive flow ($M); slope = Kyle's lambda">
            <app-chart [options]="impactChart()" height="360px" />
          </app-panel>
        </div>
        <div class="grid g2">
          <app-panel title="Volatility signature" subtitle="annualised realised vol vs sampling interval">
            <app-chart [options]="sigChart()" height="240px" />
            <div class="note">Sampling every trade or second picks up bid-ask bounce (prices alternating between bid and ask), which inflates
              measured volatility. The curve flattening out is why quants usually estimate volatility from 1–5 minute returns.</div>
          </app-panel>
          <app-panel title="Trade-size distribution" subtitle="number of trades by notional (log scale bins)">
            <app-chart [options]="sizeChart()" height="240px" />
            <div class="note">Crypto trade sizes are heavy-tailed: most prints are small, and a few large ones carry much of the volume. Large prints are listed below.</div>
          </app-panel>
        </div>
        <div class="grid g2">
          <app-panel title="Largest trades" subtitle="top 1% by notional, most recent first">
            <div class="table-wrap" style="max-height:300px">
              <table>
                <thead><tr><th>Time (UTC)</th><th>Side</th><th>Price</th><th>Qty</th><th>Notional</th></tr></thead>
                <tbody>
                  @for (t of x.large_trades; track $index) {
                    <tr><td>{{ time(t.time) }}</td><td [class.up]="t.side === 'buy'" [class.down]="t.side === 'sell'">{{ t.side }}</td>
                      <td>{{ t.price | price }}</td><td>{{ t.qty | num:4 }}</td><td>{{ t.notional | compact:'$' }}</td></tr>
                  }
                </tbody>
              </table>
            </div>
          </app-panel>
          <app-panel title="Tick storage" [subtitle]="'rolling ' + (cov()?.retention_hours ?? '') + 'h window, updated every 30s'">
            <div class="table-wrap"><table>
              <thead><tr><th>Market</th><th>Trades stored</th><th>From (UTC)</th><th>To (UTC)</th><th>Lag (s)</th><th>Last run</th><th>Source</th></tr></thead>
              <tbody>
                @for (c of cov()?.coverage ?? []; track c.symbol) {
                  <tr><td><b>{{ c.symbol }}</b></td><td>{{ c.trades | num:0 }}</td><td>{{ time(c.first) }}</td><td>{{ time(c.last) }}</td>
                    <td [class.down]="c.lag_seconds > 120">{{ c.lag_seconds | num:0 }}</td>
                    <td class="muted">{{ c.last_run ? ('+' + c.last_run.inserted + (c.last_run.error ? ' · ' + c.last_run.error : '')) : '—' }}</td>
                    <td class="muted">{{ c.source?.replace('https://', '') }}</td></tr>
                }
              </tbody>
            </table></div>
            <div class="note" style="margin-top:6px">Ingestion pages forward by Binance's aggregate-trade id, so no trade is missed or stored twice.
              Older ticks are pruned automatically.</div>
          </app-panel>
        </div>
      }
    } @else if (!error()) { <div class="loading">Loading ticks…</div> }
  </div>`,
})
export class TicksPage implements OnDestroy {
  private api = inject(Api);
  sym = signal('BTCUSDT');
  minutes = signal(60);
  bucket = signal('1m');
  d = signal<any>(null);
  cov = signal<any>(null);
  error = signal('');
  symbols = computed(() => this.cov()?.symbols ?? ['BTCUSDT']);
  private timer = setInterval(() => { this.load(); this.loadCov(); }, 30_000);

  constructor() {
    this.loadCov();
    effect(() => { this.sym(); this.minutes(); this.bucket(); this.load(); });
  }

  load() {
    this.api.get('/ticks/summary', { symbol: this.sym(), minutes: this.minutes(), bucket: this.bucket() }).subscribe({
      next: (x) => { this.d.set(x); this.error.set(''); },
      error: (e) => this.error.set(e.message),
    });
  }
  loadCov() { this.api.get('/ticks/coverage').subscribe({ next: (c) => this.cov.set(c), error: () => {} }); }
  ingest() { this.api.post('/ticks/run').subscribe(() => setTimeout(() => { this.load(); this.loadCov(); }, 3000)); }

  time(ms: number | null) { return ms == null ? '—' : new Date(ms).toISOString().slice(5, 19).replace('T', ' '); }
  priceOf(v: number) { return price(v); }
  compactUsd(v: number) { return compact(v, '$'); }

  barsChart = computed(() => {
    const x = this.d();
    if (!x?.enough_data) return null;
    const b = x.bars;
    const t = b.time.map((v: number) => this.time(v).slice(6));
    return {
      legend: { data: ['VWAP', 'Buy notional', 'Sell notional'] },
      grid: [{ left: 76, right: 16, top: 30, height: '52%' }, { left: 76, right: 16, top: '72%', height: '20%' }],
      tooltip: tooltipStyle({ trigger: 'axis' }),
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      xAxis: [
        { type: 'category', data: t, gridIndex: 0, ...axisStyle({ axisLabel: { show: false }, splitLine: { show: false } }) },
        { type: 'category', data: t, gridIndex: 1, ...axisStyle({ splitLine: { show: false } }) },
      ],
      yAxis: [
        { type: 'value', scale: true, gridIndex: 0, ...axisStyle() },
        { type: 'value', gridIndex: 1, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => compact(Math.abs(v), '$') } }) },
      ],
      series: [
        { name: 'Price', type: 'candlestick', data: b.time.map((_: number, i: number) => [b.open[i], b.close[i], b.low[i], b.high[i]]),
          itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN }, tooltip: { valueFormatter: price } },
        { name: 'VWAP', type: 'line', data: b.vwap, showSymbol: false, lineStyle: { width: 1.5, color: SERIES[3] }, itemStyle: { color: SERIES[3] },
          tooltip: { valueFormatter: price } },
        { name: 'Buy notional', type: 'bar', stack: 'flow', xAxisIndex: 1, yAxisIndex: 1, data: b.buy_notional,
          itemStyle: { color: 'rgba(10,172,35,.7)' }, tooltip: { valueFormatter: (v: number) => compact(v, '$') } },
        { name: 'Sell notional', type: 'bar', stack: 'flow', xAxisIndex: 1, yAxisIndex: 1, data: b.sell_notional.map((v: number) => -v),
          itemStyle: { color: 'rgba(235,98,99,.7)' }, tooltip: { valueFormatter: (v: number) => compact(Math.abs(v), '$') } },
      ],
    };
  });

  impactChart = computed(() => {
    const x = this.d();
    if (!x?.enough_data) return null;
    const lam = x.impact.kyle_lambda_bps_per_musd ?? 0;
    const xs = x.scatter.map((p: number[]) => p[0]);
    const lo = Math.min(...xs), hi = Math.max(...xs);
    return {
      grid: { left: 56, right: 16, top: 16, bottom: 44 },
      tooltip: tooltipStyle({ formatter: (p: any) => p.seriesType === 'scatter'
        ? `net flow ${num(p.value[0], 2)} $M<br/>return ${num(p.value[1], 2)} bps` : `fit: ${num(lam, 2)} bps per $1M` }),
      xAxis: { type: 'value', name: 'net aggressive flow ($M)', nameLocation: 'middle', nameGap: 28, nameTextStyle: { color: INK2 }, ...axisStyle() },
      yAxis: { type: 'value', name: 'bar return (bps)', nameTextStyle: { color: INK2 }, ...axisStyle() },
      series: [
        { type: 'scatter', data: x.scatter, symbolSize: 7, itemStyle: { color: SERIES[0], opacity: 0.75, borderColor: '#191919', borderWidth: 1 } },
        { type: 'line', data: [[lo, lo * lam], [hi, hi * lam]], showSymbol: false, lineStyle: { color: SERIES[1], width: 2 }, silent: true },
      ],
    };
  });

  sigChart = computed(() => {
    const x = this.d();
    if (!x?.enough_data) return null;
    return {
      grid: { left: 56, right: 16, top: 14, bottom: 40 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => pct(v, 1, false) }),
      xAxis: { type: 'category', data: x.signature.map((s: any) => s.seconds < 60 ? s.seconds + 's' : s.seconds / 60 + 'm'),
        name: 'sampling interval', nameLocation: 'middle', nameGap: 26, nameTextStyle: { color: INK2 }, ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', scale: true, ...axisStyle({ axisLabel: { color: INK2, formatter: (v: number) => (v * 100).toFixed(0) + '%' } }) },
      series: [{ type: 'line', data: x.signature.map((s: any) => s.realized_vol_ann), symbolSize: 8,
        lineStyle: { width: 2, color: SERIES[6] }, itemStyle: { color: SERIES[6] } }],
    };
  });

  sizeChart = computed(() => {
    const x = this.d();
    if (!x?.enough_data) return null;
    const e = x.size_hist.log10_edges;
    return {
      grid: { left: 56, right: 16, top: 14, bottom: 40 },
      tooltip: tooltipStyle({ trigger: 'axis', axisPointer: { type: 'shadow' },
        formatter: (p: any) => `${compact(10 ** e[p[0].dataIndex], '$')}–${compact(10 ** e[p[0].dataIndex + 1], '$')}: <b>${p[0].value}</b> trades` }),
      xAxis: { type: 'category', data: x.size_hist.counts.map((_: number, i: number) => compact(10 ** e[i], '$')),
        name: 'trade notional', nameLocation: 'middle', nameGap: 26, nameTextStyle: { color: INK2 }, ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', ...axisStyle() },
      series: [{ type: 'bar', data: x.size_hist.counts, barCategoryGap: '8%', itemStyle: { color: SERIES[0], borderRadius: [3, 3, 0, 0] } }],
    };
  });

  ngOnDestroy() { clearInterval(this.timer); }
}
