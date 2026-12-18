import { Component, ElementRef, OnDestroy, afterNextRender, effect, input, output, viewChild } from '@angular/core';
import * as echarts from 'echarts';

/** Validated categorical palette (dark surface #191919), assigned in fixed order. */
export const SERIES = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'];
export const UP = '#0aac23';
export const DOWN = '#eb6263';
export const INK = '#efefef';
export const INK2 = '#9c9c9c';
export const GRID = '#303030';
export const AXIS = '#474747';
export const SURFACE = '#191919';

export function axisStyle(extra: any = {}) {
  return {
    axisLine: { lineStyle: { color: AXIS } },
    axisTick: { show: false },
    axisLabel: { color: INK2, fontSize: 11 },
    splitLine: { lineStyle: { color: GRID, width: 1 } },
    ...extra,
  };
}

export function tooltipStyle(extra: any = {}) {
  return {
    backgroundColor: '#222', borderColor: '#383838', textStyle: { color: INK, fontSize: 12 },
    ...extra,
  };
}

export const baseOptions = {
  backgroundColor: 'transparent',
  color: SERIES,
  textStyle: { fontFamily: 'Inter, system-ui, -apple-system, Segoe UI, sans-serif' },
  animation: false,
};
const LEGEND = { textStyle: { color: INK2 }, itemWidth: 14, itemHeight: 3, icon: 'roundRect', top: 0, right: 8 };

/** Minimal ECharts host: re-renders when `options` changes, resizes with its container. */
@Component({
  selector: 'app-chart',
  template: `<div #el [style.height]="height()" style="width:100%"></div>`,
})
export class Chart implements OnDestroy {
  options = input.required<any>();
  height = input('320px');
  merge = input(false);
  chartClick = output<any>();
  private el = viewChild.required<ElementRef<HTMLDivElement>>('el');
  private chart?: echarts.ECharts;
  private ro?: ResizeObserver;

  constructor() {
    afterNextRender(() => {
      this.chart = echarts.init(this.el().nativeElement, undefined, { renderer: 'canvas' });
      this.chart.on('click', (p) => this.chartClick.emit(p));
      this.render(this.options());
      this.ro = new ResizeObserver(() => this.chart?.resize());
      this.ro.observe(this.el().nativeElement);
    });
    effect(() => this.render(this.options()));
  }

  private render(o: any) {
    if (!this.chart || !o) return;
    this.chart.setOption({ ...baseOptions, ...o, legend: o.legend ? { ...LEGEND, ...o.legend } : { show: false } }, { notMerge: !this.merge(), lazyUpdate: true });
  }

  ngOnDestroy() {
    this.ro?.disconnect();
    this.chart?.dispose();
  }
}
