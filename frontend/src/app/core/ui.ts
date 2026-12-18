import { Component, computed, input } from '@angular/core';

/** KPI tile: label, headline value, optional sub-line with polarity colouring. */
@Component({
  selector: 'app-kpi',
  template: `
    <div class="kpi">
      <div class="kpi-label">{{ label() }}</div>
      <div class="kpi-value mono">{{ value() }}</div>
      @if (sub()) {
        <div class="kpi-sub mono" [class.up]="tone() === 'up'" [class.down]="tone() === 'down'">
          @if (tone() === 'up') {▲ } @else if (tone() === 'down') {▼ }{{ sub() }}
        </div>
      }
      @if (hint()) { <div class="kpi-hint">{{ hint() }}</div> }
    </div>`,
})
export class Kpi {
  label = input.required<string>();
  value = input<string>('—');
  sub = input<string>('');
  hint = input<string>('');
  polarity = input<number | null | undefined>(null);
  tone = computed(() => {
    const p = this.polarity();
    return p == null || p === 0 ? '' : p > 0 ? 'up' : 'down';
  });
}

@Component({
  selector: 'app-panel',
  template: `
    <section class="panel">
      @if (title()) {
        <header class="panel-head">
          <h3>{{ title() }}</h3>
          @if (subtitle()) { <span class="panel-sub">{{ subtitle() }}</span> }
          <span class="spacer"></span>
          <ng-content select="[actions]" />
        </header>
      }
      <ng-content />
    </section>`,
})
export class Panel {
  title = input('');
  subtitle = input('');
}
