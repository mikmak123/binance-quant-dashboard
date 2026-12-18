import { Routes } from '@angular/router';

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'overview' },
  { path: 'overview', title: 'Market Overview', loadComponent: () => import('./pages/overview').then((m) => m.OverviewPage) },
  { path: 'asset', title: 'Asset Analytics', loadComponent: () => import('./pages/asset').then((m) => m.AssetPage) },
  { path: 'live', title: 'Live Microstructure', loadComponent: () => import('./pages/live').then((m) => m.LivePage) },
  { path: 'futures', title: 'Futures & Carry', loadComponent: () => import('./pages/futures').then((m) => m.FuturesPage) },
  { path: 'cta', title: 'Trend Portfolio (CTA)', loadComponent: () => import('./pages/cta').then((m) => m.CtaPage) },
  { path: 'blotter', title: 'Paper Blotter & P&L', loadComponent: () => import('./pages/blotter').then((m) => m.BlotterPage) },
  { path: 'ticks', title: 'Tick Data', loadComponent: () => import('./pages/ticks').then((m) => m.TicksPage) },
  { path: 'risk', title: 'Portfolio Risk', loadComponent: () => import('./pages/risk').then((m) => m.RiskPage) },
  { path: 'backtest', title: 'Strategy Backtester', loadComponent: () => import('./pages/backtest').then((m) => m.BacktestPage) },
  { path: 'quality', title: 'Data Quality & Pipeline', loadComponent: () => import('./pages/quality').then((m) => m.QualityPage) },
  { path: '**', redirectTo: 'overview' },
];
