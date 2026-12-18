import { Component, OnDestroy, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { Chart, INK2, SERIES, axisStyle, tooltipStyle } from '../core/chart';
import { FMT, dt, price } from '../core/fmt';
import { Kpi, Panel } from '../core/ui';

const SEV_COLOR: Record<string, string> = { high: '#dc3c3d', medium: '#fbb315', low: '#9c9c9c' };
const TYPE_LABEL: Record<string, string> = {
  gap: 'Missing bars', duplicate: 'Duplicate', ohlc_integrity: 'OHLC integrity', zero_volume: 'Zero volume',
  return_outlier: 'Return outlier', stale_price: 'Stale price',
};

@Component({
  selector: 'app-quality',
  imports: [Chart, Kpi, Panel, FormsModule, ...FMT],
  template: `
  <div class="page">
    <div class="page-head">
      <div>
        <h1>Data Quality &amp; Pipeline</h1>
        <p>The ingestion job loads the configured universe from Binance into Postgres on a schedule, incrementally and idempotently.
          Validation rules flag gaps, broken OHLC bars, zero volume, stale prices and statistical outliers. Analysts can mark a bar
          <b>bad</b> (excluded from risk and backtests) or <b>good</b> (a real move, stop flagging it).</p>
      </div>
      <span class="spacer"></span>
      <button class="primary" (click)="trigger()" [disabled]="running()">{{ running() ? 'Ingestion running…' : 'Run ingestion now' }}</button>
    </div>
    @if (error()) { <div class="error">{{ error() }}</div> }

    <div class="grid g2">
      <app-panel title="Warehouse coverage" subtitle="per symbol & interval">
        <div class="table-wrap" style="max-height:300px">
          <table>
            <thead><tr><th>Symbol</th><th>Interval</th><th>Rows</th><th>Complete</th><th>Last bar</th><th>Lag (min)</th><th>Source</th></tr></thead>
            <tbody>
              @for (c of coverage(); track c.symbol + c.interval) {
                <tr class="clickable" (click)="sym.set(c.symbol); interval.set(c.interval)">
                  <td><b>{{ c.symbol }}</b></td><td>{{ c.interval }}</td><td>{{ c.rows | num:0 }}</td>
                  <td [class.up]="c.completeness >= 0.999" [class.down]="c.completeness < 0.99">{{ c.completeness | pct:2:false }}</td>
                  <td>{{ c.last | dt }}</td>
                  <td [class.down]="c.staleness_minutes > lagLimit(c.interval)">{{ c.staleness_minutes | num:0 }}</td>
                  <td class="muted">{{ short(c.source) }}</td>
                </tr>
              } @empty { <tr><td colspan="7" class="left muted">No data yet. The first ingestion run starts automatically at boot.</td></tr> }
            </tbody>
          </table>
        </div>
      </app-panel>
      <app-panel title="Ingestion runs" subtitle="most recent first · auto-refresh">
        <div class="table-wrap" style="max-height:300px">
          <table>
            <thead><tr><th>#</th><th>Started (UTC)</th><th>Status</th><th>Rows</th><th>Duration</th><th class="left">Source / message</th></tr></thead>
            <tbody>
              @for (r of runs(); track r.id) {
                <tr>
                  <td>{{ r.id }}</td><td>{{ r.started_at?.slice(0, 19).replace('T', ' ') }}</td>
                  <td><span class="badge" [class.ok]="r.status === 'success'" [class.warn]="r.status === 'partial' || r.status === 'skipped' || r.status === 'running'" [class.bad]="r.status === 'failed'">{{ r.status }}</span></td>
                  <td>{{ r.rows_upserted | num:0 }}</td><td>{{ r.duration_s != null ? r.duration_s + 's' : '…' }}</td>
                  <td class="left muted" [title]="r.message || ''">{{ short(r.source) }}{{ r.message ? ' · ' + r.message.slice(0, 80) : '' }}</td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      </app-panel>
    </div>

    <app-panel title="Reference data: instruments" subtitle="exchange trading rules, refreshed by every pipeline run">
      <div class="table-wrap" style="max-height:260px">
        <table>
          <thead><tr><th>Instrument</th><th>Market</th><th>Type</th><th>Status</th><th>Tick size</th><th>Lot step</th><th>Min qty</th><th>Min order value</th><th>Updated (UTC)</th><th>Source</th></tr></thead>
          <tbody>
            @for (c of instruments(); track c.symbol + c.market) {
              <tr><td><b>{{ c.symbol }}</b></td><td>{{ c.market }}</td><td class="muted">{{ c.contract_type }}</td><td>{{ c.status }}</td>
                <td>{{ c.tick_size }}</td><td>{{ c.step_size }}</td><td>{{ c.min_qty }}</td><td>\${{ c.min_notional }}</td>
                <td class="muted">{{ c.updated_at?.slice(0, 16).replace('T', ' ') }}</td><td class="muted">{{ short(c.source) }}</td></tr>
            } @empty { <tr><td colspan="10" class="left muted">Loaded by the first pipeline run.</td></tr> }
          </tbody>
        </table>
      </div>
    </app-panel>

    <app-panel title="Validation report">
      <div class="controls" style="margin-bottom:10px">
        <label class="field">Symbol
          <select [(ngModel)]="sym">@for (s of symbols(); track s) { <option [value]="s">{{ s }}</option> }</select>
        </label>
        <label class="field">Interval
          <select [(ngModel)]="interval"><option value="1d">1d</option><option value="1h">1h</option></select>
        </label>
        <label class="field">Outlier threshold (robust z)
          <input type="number" [(ngModel)]="z" min="2" max="20" step="0.5" style="width:80px" />
        </label>
      </div>
      @if (rep(); as r) {
        @if (r.rows) {
          <div class="kpis" style="margin-bottom:10px">
            <app-kpi label="Quality score" [value]="(r.score | num:1) + ' / 100'" [polarity]="r.score >= 95 ? 1 : r.score < 80 ? -1 : null" [sub]="r.score >= 95 ? 'healthy' : r.score < 80 ? 'needs attention' : ''" />
            <app-kpi label="Completeness" [value]="(r.completeness | pct:2:false)" [hint]="r.rows + ' of ' + r.expected_rows + ' bars'" />
            <app-kpi label="Open issues" [value]="openIssues() + ''" />
            <app-kpi label="Bars flagged bad" [value]="r.bad_flags + ''" hint="excluded from analytics" />
            @for (s of summaryList(); track s[0]) { <app-kpi [label]="label(s[0])" [value]="s[1] + ''" /> }
          </div>
          <app-chart [options]="chart()" height="280px" />
          <div class="table-wrap" style="max-height:360px;margin-top:10px">
            <table>
              <thead><tr><th>Bar (UTC)</th><th class="left">Check</th><th class="left">Severity</th><th class="left">Detail</th><th class="left">Override</th><th></th></tr></thead>
              <tbody>
                @for (i of r.issues; track i.type + i.open_time) {
                  <tr [style.opacity]="i.flag === 'good' ? 0.5 : 1">
                    <td>{{ i.open_time | dt:r.interval !== '1d' }}</td>
                    <td class="left">{{ label(i.type) }}</td>
                    <td class="left"><span class="sev" [style.background]="sevColor(i.severity)"></span>{{ i.severity }}</td>
                    <td class="left">{{ i.detail }}</td>
                    <td class="left">@if (i.flag) { <span class="badge" [class.bad]="i.flag === 'bad'" [class.ok]="i.flag === 'good'">{{ i.flag }}</span> }</td>
                    <td>
                      <button class="small" (click)="flag(i.open_time, 'bad')" title="exclude this bar from analytics">Mark bad</button>
                      <button class="small" (click)="flag(i.open_time, 'good')" title="legitimate move, stop flagging">Mark good</button>
                      @if (i.flag) { <button class="small" (click)="clear(i.open_time)">Clear</button> }
                    </td>
                  </tr>
                } @empty { <tr><td colspan="6" class="left muted">No issues at this threshold. Lower the robust-z threshold to see smaller anomalies.</td></tr> }
              </tbody>
            </table>
          </div>
        } @else { <div class="note">No stored data for {{ r.symbol }} {{ r.interval }} yet.</div> }
      } @else { <div class="loading">Loading…</div> }
    </app-panel>
  </div>`,
  styles: [`.sev { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }`],
})
export class QualityPage implements OnDestroy {
  private api = inject(Api);
  coverage = signal<any[]>([]);
  instruments = signal<any[]>([]);
  runs = signal<any[]>([]);
  rep = signal<any>(null);
  sym = signal('BTCUSDT');
  interval = signal('1d');
  z = signal(6);
  error = signal('');
  running = computed(() => this.runs()[0]?.status === 'running' || this.pending());
  private pending = signal(false);
  private timer = setInterval(() => this.refresh(), 5_000);

  symbols = computed(() => [...new Set(this.coverage().map((c) => c.symbol))].sort());
  summaryList = computed(() => Object.entries(this.rep()?.summary ?? {}) as [string, number][]);
  openIssues = computed(() => (this.rep()?.issues ?? []).filter((i: any) => i.flag !== 'good').length);

  constructor() {
    this.refresh();
    effect(() => { this.sym(); this.interval(); this.z(); this.loadReport(); });
  }

  refresh() {
    this.api.get<any[]>('/instruments').subscribe({ next: (x) => this.instruments.set(x), error: () => {} });
    this.api.get('/quality/coverage').subscribe({ next: (c) => this.coverage.set(c.coverage), error: (e) => this.error.set(e.message) });
    this.api.get('/quality/runs', { limit: 30 }).subscribe({
      next: (r) => {
        const finished = this.runs()[0]?.status === 'running' && r[0]?.status !== 'running';
        this.runs.set(r);
        if (r[0]?.status !== 'running') this.pending.set(false);
        if (finished) this.loadReport();
      },
    });
  }

  loadReport() {
    this.api.get('/quality/report', { symbol: this.sym(), interval: this.interval(), z: this.z() }).subscribe({
      next: (r) => { this.rep.set(r); this.error.set(''); },
      error: (e) => this.error.set(e.message),
    });
  }

  trigger() {
    this.pending.set(true);
    this.api.post('/quality/runs').subscribe({ next: () => setTimeout(() => this.refresh(), 500), error: (e) => this.error.set(e.message) });
  }

  flag(open_time: number, flag: 'bad' | 'good') {
    this.api.post('/quality/flags', { symbol: this.sym(), interval: this.interval(), open_time, flag, note: 'set from UI' })
      .subscribe(() => this.loadReport());
  }
  clear(open_time: number) {
    this.api.delete('/quality/flags', { symbol: this.sym(), interval: this.interval(), open_time }).subscribe(() => this.loadReport());
  }

  chart = computed(() => {
    const r = this.rep();
    if (!r?.series) return null;
    const idx = new Map<number, number>(r.series.time.map((t: number, i: number) => [t, i]));
    const pts = r.issues.filter((i: any) => i.flag !== 'good').map((i: any) => {
      const j = idx.get(i.open_time);
      return { value: [i.open_time, j != null ? r.series.close[j] : null], itemStyle: { color: SEV_COLOR[i.severity] }, issue: i };
    }).filter((p: any) => p.value[1] != null);
    return {
      grid: { left: 70, right: 16, top: 16, bottom: 28 },
      tooltip: tooltipStyle({
        trigger: 'item',
        formatter: (p: any) => p.data?.issue
          ? `<b>${TYPE_LABEL[p.data.issue.type]}</b><br/>${dt(p.data.issue.open_time)}<br/>${p.data.issue.detail}`
          : `${dt(p.value[0])}<br/>close ${price(p.value[1])}`,
      }),
      xAxis: { type: 'time', ...axisStyle({ splitLine: { show: false } }) },
      yAxis: { type: 'value', scale: true, ...axisStyle() },
      series: [
        { name: 'Close', type: 'line', showSymbol: false, data: r.series.time.map((t: number, i: number) => [t, r.series.close[i]]),
          lineStyle: { width: 1.5, color: SERIES[0] }, itemStyle: { color: SERIES[0] } },
        { name: 'Issues', type: 'scatter', data: pts, symbolSize: 10, itemStyle: { borderColor: '#191919', borderWidth: 2 }, z: 5 },
      ],
      legend: { show: false },
      textStyle: { color: INK2 },
    };
  });

  label(t: string) { return TYPE_LABEL[t] ?? t; }
  sevColor(s: string) { return SEV_COLOR[s]; }
  short(s: string | null) { return (s ?? '').replace('https://', ''); }
  lagLimit(iv: string) { return iv === '1d' ? 60 * 26 : 90; }
  ngOnDestroy() { clearInterval(this.timer); }
}
