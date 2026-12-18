import { Pipe, PipeTransform } from '@angular/core';

const nf = (d: number) => new Intl.NumberFormat('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });

export function price(v: number | null | undefined): string {
  if (v == null || isNaN(v)) return '—';
  const a = Math.abs(v);
  const d = a >= 1000 ? 2 : a >= 1 ? 4 : a >= 0.01 ? 5 : 8;
  return nf(d).format(v);
}
export function pct(v: number | null | undefined, d = 2, signed = true): string {
  if (v == null || isNaN(v)) return '—';
  const s = (v * 100).toFixed(d);
  return (signed && v > 0 ? '+' : '') + s + '%';
}
export function compact(v: number | null | undefined, prefix = ''): string {
  if (v == null || isNaN(v)) return '—';
  return prefix + new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 }).format(v);
}
export function num(v: number | null | undefined, d = 2): string {
  if (v == null || isNaN(v)) return '—';
  return nf(d).format(v);
}
export function usd(v: number | null | undefined): string {
  if (v == null || isNaN(v)) return '—';
  return (v < 0 ? '-$' : '$') + nf(0).format(Math.abs(v));
}
export function dt(ms: number | null | undefined, withTime = true): string {
  if (ms == null) return '—';
  const s = new Date(ms).toISOString();
  return withTime ? s.slice(0, 16).replace('T', ' ') : s.slice(0, 10);
}

@Pipe({ name: 'price' }) export class PricePipe implements PipeTransform { transform = price; }
@Pipe({ name: 'pct' }) export class PctPipe implements PipeTransform { transform = pct; }
@Pipe({ name: 'compact' }) export class CompactPipe implements PipeTransform { transform = compact; }
@Pipe({ name: 'num' }) export class NumPipe implements PipeTransform { transform = num; }
@Pipe({ name: 'usd' }) export class UsdPipe implements PipeTransform { transform = usd; }
@Pipe({ name: 'dt' }) export class DtPipe implements PipeTransform { transform = dt; }

export const FMT = [PricePipe, PctPipe, CompactPipe, NumPipe, UsdPipe, DtPipe];
