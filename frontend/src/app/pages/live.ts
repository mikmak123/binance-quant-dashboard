import { Component, OnDestroy, computed, effect, signal } from '@angular/core';
import { Chart, DOWN, INK2, SERIES, UP, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, num, price } from '../core/fmt';
import { SymbolPicker } from '../core/symbol-picker';
import { Kpi, Panel } from '../core/ui';

interface Trade { p: number; q: number; t: number; side: 'buy' | 'sell'; }
const HISTORY = 480; // ~2 minutes of book snapshots at 4/s

@Component({
  selector: 'app-live',
  imports: [Chart, Kpi, Panel, SymbolPicker, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Live Microstructure</h1>
        <p>Streaming order book and trades over WebSocket (Binance → backend hub → browser). Spread, microprice, book imbalance and
          the estimated cost of executing a market order of a given size, computed server-side.</p>
      </div>
      <span class="spacer"></span>
      <span class="badge" [class.live]="connected() && source() !== 'simulator'" [class.warn]="source() === 'simulator'" [class.bad]="!connected()">
        {{ connected() ? 'stream: ' + source() : 'disconnected - reconnecting…' }}
      </span>
    </div>
    <div class="controls"><app-symbol [(value)]="sym" /></div>

    @if (book(); as b) {
      <div class="kpis">
        <app-kpi label="Mid" [value]="(b.mid | price)" [sub]="tickerSub()" [polarity]="tickerChg()" />
        <app-kpi label="Spread" [value]="(b.spread_bps | num:2) + ' bps'" [hint]="'abs ' + (b.spread | price)" />
        <app-kpi label="Microprice" [value]="(b.microprice | price)" [hint]="microHint(b)" />
        <app-kpi label="Imbalance top 5" [value]="(b.imbalance_top5 | num:3)" [polarity]="b.imbalance_top5" sub="(bid−ask)/(bid+ask)" />
        <app-kpi label="Imbalance top 20" [value]="(b.imbalance_top20 | num:3)" [polarity]="b.imbalance_top20" sub="(bid−ask)/(bid+ask)" />
        <app-kpi label="Trade flow (last 200)" [value]="flow().buyPct.toFixed(0) + '% buys'" [polarity]="flow().buyPct - 50"
                 [sub]="'net ' + (flow().net | compact:'$')" />
      </div>

      <div class="grid" style="grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr) minmax(0, 1fr);">
        <app-panel title="Order book" subtitle="top 20 levels">
          <div class="ladder mono">
            <div class="lrow lhead"><span>Price</span><span>Size</span><span>Notional</span></div>
            @for (a of asksDesc(); track $index) {
              <div class="lrow"><i class="bar ask" [style.width.%]="a[1] / maxQty() * 100"></i>
                <span class="down">{{ a[0] | price }}</span><span>{{ a[1] | num:4 }}</span><span>{{ a[0] * a[1] | compact }}</span></div>
            }
            <div class="lrow mid"><span>{{ b.mid | price }}</span><span class="muted">spread {{ b.spread_bps | num:2 }} bps</span><span></span></div>
            @for (x of b.bids; track $index) {
              <div class="lrow"><i class="bar bid" [style.width.%]="x[1] / maxQty() * 100"></i>
                <span class="up">{{ x[0] | price }}</span><span>{{ x[1] | num:4 }}</span><span>{{ x[0] * x[1] | compact }}</span></div>
            }
          </div>
        </app-panel>
        <div class="grid">
          <app-panel title="Mid price & microprice" subtitle="rolling ~2 min">
            <app-chart [options]="midChart()" height="220px" />
          </app-panel>
          <app-panel title="Book imbalance (top 5)" subtitle="persistent positive values often lead short-term upticks">
            <app-chart [options]="imbChart()" height="160px" />
          </app-panel>
          <app-panel title="Market impact estimate" subtitle="walk the visible book for a market order">
            <table>
              <thead><tr><th>Notional</th><th>Buy avg px</th><th>Buy slip (bps)</th><th>Sell avg px</th><th>Sell slip (bps)</th><th>Levels</th></tr></thead>
              <tbody>
                @for (r of b.impact; track r.notional) {
                  <tr>
                    <td>{{ r.notional | compact:'$' }}</td>
                    <td>{{ r.buy.avg_price | price }}</td>
                    <td>{{ r.buy.filled ? (r.buy.slippage_bps | num:2) : '> book' }}</td>
                    <td>{{ r.sell.avg_price | price }}</td>
                    <td>{{ r.sell.filled ? (r.sell.slippage_bps | num:2) : '> book' }}</td>
                    <td>{{ r.buy.levels }} / {{ r.sell.levels }}</td>
                  </tr>
                }
              </tbody>
            </table>
            @if (spec(); as c) {
              <div class="note" style="margin-top:6px">Exchange rules for {{ sym() }}: tick {{ c.tick_size }} · lot step {{ c.step_size }} ·
                min order \${{ c.min_notional }}. Order sizes are rounded down to whole lots before trading.</div>
            }
            <div class="note" style="margin-top:6px">Only the top 20 levels are visible, so size beyond them shows "&gt; book". Hidden liquidity and queue dynamics are ignored.</div>
          </app-panel>
        </div>
        <app-panel title="Trade tape" subtitle="aggressor side">
          <div class="tape mono">
            <div class="trow lhead"><span>Time</span><span>Price</span><span>Size</span></div>
            @for (t of trades().slice(0, 60); track $index) {
              <div class="trow"><span class="muted">{{ time(t.t) }}</span>
                <span [class.up]="t.side === 'buy'" [class.down]="t.side === 'sell'">{{ t.p | price }}</span>
                <span [class.big]="t.p * t.q > bigTrade()">{{ t.q | num:4 }}</span></div>
            }
          </div>
        </app-panel>
      </div>
    } @else {
      <div class="loading">Connecting to stream…</div>
    }
  </div>`,
  styles: [`
    .ladder, .tape { font-size: 12px; }
    .lrow, .trow { display: grid; grid-template-columns: 1.2fr 1fr 1fr; gap: 6px; padding: 1px 4px; position: relative; }
    .lrow span, .trow span { position: relative; text-align: right; }
    .lrow span:first-of-type, .trow span:first-of-type { text-align: left; }
    .lhead { color: var(--ink-3); font-size: 11px; font-family: Inter, system-ui, sans-serif; text-transform: uppercase; padding-bottom: 4px; }
    .bar { position: absolute; right: 0; top: 1px; bottom: 1px; opacity: .18; border-radius: 2px; }
    .bar.bid { background: var(--up); } .bar.ask { background: var(--down); }
    .mid { border-top: 1px solid #333; border-bottom: 1px solid #333; margin: 3px 0; padding: 4px; font-weight: 600; }
    .tape { max-height: 690px; overflow: hidden; }
    .big { color: var(--warn); font-weight: 600; }
  `],
})
export class LivePage implements OnDestroy {
  sym = signal('BTCUSDT');
  book = signal<any>(null);
  trades = signal<Trade[]>([]);
  source = signal('');
  connected = signal(false);
  ticker = signal<any>(null);
  spec = signal<any>(null);
  midHist = signal<{ t: number; mid: number; micro: number; imb: number }[]>([]);
  private ws?: WebSocket;
  private retry?: ReturnType<typeof setTimeout>;
  private closedByUs = false;

  constructor() {
    effect(() => this.connect(this.sym()));
    effect(() => {
      const s = this.sym();
      fetch(`/api/instruments?symbol=${s}`).then((r) => r.json())
        .then((rows) => this.spec.set(rows.find((x: any) => x.market === 'spot') ?? null)).catch(() => this.spec.set(null));
    });
  }

  private connect(symbol: string) {
    this.closedByUs = true;
    this.ws?.close();
    clearTimeout(this.retry);
    this.book.set(null); this.trades.set([]); this.midHist.set([]); this.ticker.set(null);
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws/market/${symbol}`);
    this.ws = ws;
    this.closedByUs = false;
    ws.onopen = () => this.connected.set(true);
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.connected.set(false);
      if (!this.closedByUs) this.retry = setTimeout(() => this.connect(this.sym()), 2000);
    };
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.type === 'status') this.source.set(m.source);
      else if (m.type === 'book') {
        this.book.set(m);
        this.midHist.update((h) => [...h.slice(-HISTORY + 1), { t: m.ts, mid: m.mid, micro: m.microprice, imb: m.imbalance_top5 }]);
      } else if (m.type === 'trades') {
        this.trades.update((ts) => [...[...m.trades].reverse(), ...ts].slice(0, 200));
      } else if (m.type === 'ticker') this.ticker.set(m);
    };
  }

  asksDesc = computed(() => [...(this.book()?.asks ?? [])].reverse());
  maxQty = computed(() => {
    const b = this.book();
    if (!b) return 1;
    return Math.max(...b.bids.map((x: number[]) => x[1]), ...b.asks.map((x: number[]) => x[1]), 1e-12);
  });
  flow = computed(() => {
    let buy = 0, sell = 0;
    for (const t of this.trades()) (t.side === 'buy' ? (buy += t.p * t.q) : (sell += t.p * t.q));
    return { buyPct: buy + sell ? (buy / (buy + sell)) * 100 : 50, net: buy - sell };
  });
  bigTrade = computed(() => {
    const n = this.trades().map((t) => t.p * t.q).sort((a, b) => a - b);
    return n.length > 20 ? n[Math.floor(n.length * 0.95)] : Infinity; // highlight top-5% prints
  });
  tickerChg = computed(() => { const t = this.ticker(); return t ? t.last / t.open - 1 : null; });
  tickerSub = computed(() => { const c = this.tickerChg(); return c == null ? '' : `${(c * 100).toFixed(2)}% 24h`; });

  midChart = computed(() => {
    const h = this.midHist();
    if (h.length < 2) return null;
    return {
      legend: { data: ['Mid', 'Microprice'], textStyle: { color: INK2 }, right: 0 },
      grid: { left: 70, right: 12, top: 24, bottom: 24 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => price(v) }),
      xAxis: { type: 'category', data: h.map((x) => this.time(x.t)), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', scale: true, ...axisStyle() },
      series: [
        { name: 'Mid', type: 'line', showSymbol: false, data: h.map((x) => x.mid), lineStyle: { width: 2, color: SERIES[0] }, itemStyle: { color: SERIES[0] } },
        { name: 'Microprice', type: 'line', showSymbol: false, data: h.map((x) => x.micro), lineStyle: { width: 1.5, color: SERIES[1] }, itemStyle: { color: SERIES[1] } },
      ],
    };
  });

  imbChart = computed(() => {
    const h = this.midHist();
    if (h.length < 2) return null;
    return {
      grid: { left: 70, right: 12, top: 8, bottom: 24 },
      tooltip: tooltipStyle({ trigger: 'axis', valueFormatter: (v: number) => num(v, 3) }),
      xAxis: { type: 'category', data: h.map((x) => this.time(x.t)), ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', min: -1, max: 1, interval: 0.5, ...axisStyle() },
      series: [{
        type: 'line', showSymbol: false, data: h.map((x) => x.imb), lineStyle: { width: 1.5, color: SERIES[2] },
        itemStyle: { color: SERIES[2] }, areaStyle: { color: 'rgba(0,168,136,.15)' },
      }],
    };
  });

  microHint(b: any) {
    const d = (b.microprice / b.mid - 1) * 1e4;
    return `${d >= 0 ? '+' : ''}${d.toFixed(2)} bps vs mid · size-weighted fair value`;
  }
  time(ms: number) { return new Date(ms).toISOString().slice(11, 19); }

  ngOnDestroy() {
    this.closedByUs = true;
    clearTimeout(this.retry);
    this.ws?.close();
  }
}
