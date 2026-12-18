import { Component, inject, input, model, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from './api';

/** Free-text symbol input with a datalist of liquid USDT pairs (fetched once, shared). */
let cache: string[] | null = null;

@Component({
  selector: 'app-symbol',
  imports: [FormsModule],
  template: `
    <label class="field">{{ label() }}
      <input [attr.list]="listId" [ngModel]="value()" (change)="commit($any($event.target).value)"
             (keydown.enter)="commit($any($event.target).value)" style="width: 130px" spellcheck="false" />
      <datalist [id]="listId">
        @for (s of symbols(); track s) { <option [value]="s"></option> }
      </datalist>
    </label>`,
})
export class SymbolPicker {
  label = input('Symbol');
  value = model('BTCUSDT');
  symbols = signal<string[]>(cache ?? []);
  listId = 'sym-' + Math.random().toString(36).slice(2, 8);

  constructor() {
    if (!cache) {
      inject(Api).get<string[]>('/market/symbols', { limit: 300 }).subscribe({
        next: (s) => { cache = s; this.symbols.set(s); },
        error: () => {},
      });
    }
  }

  commit(v: string) {
    const s = (v || '').trim().toUpperCase();
    if (s && s !== this.value()) this.value.set(s);
  }
}
