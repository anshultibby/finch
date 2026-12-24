'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  RefreshCw,
  Shield,
  ShieldAlert,
  Sparkles,
  TrendingUp,
} from 'lucide-react';
import {
  tradeAutopsyApi,
  type MistakeGuardResponse,
  type TradeAutopsyResponse,
} from '@/lib/api';
import { useNavigation } from '@/contexts/NavigationContext';
import { fmtPct, fmtUsd, ui } from './shared';

function fmtSignedUsd(v?: number | null): string {
  if (v == null || Number.isNaN(v)) return '—';
  const abs = new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(Math.abs(v));
  return `${v >= 0 ? '+' : '−'}${abs}`;
}

export default function TradeAutopsyPanel() {
  const { openStock, openChatWithPrompt } = useNavigation();
  const [data, setData] = useState<TradeAutopsyResponse | null>(null);
  const [source, setSource] = useState<'auto' | 'db'>('auto');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Interactive Pre-Trade Mistake Guard tester
  const [symbol, setSymbol] = useState('NVDA');
  const [side, setSide] = useState<'BUY' | 'SELL'>('BUY');
  const [amount, setAmount] = useState('2500');
  const [dayMove, setDayMove] = useState('');
  const [checking, setChecking] = useState(false);
  const [guardRes, setGuardRes] = useState<MistakeGuardResponse | null>(null);

  const load = useCallback(async (src: 'auto' | 'db' = source, refresh = false) => {
    setLoading(true);
    setError(null);
    try {
      const res = await tradeAutopsyApi.get({ limit: 500, source: src, refresh });
      setData(res);
    } catch {
      setError('Could not run Trade Autopsy right now.');
    } finally {
      setLoading(false);
    }
  }, [source]);

  useEffect(() => { load(source, false); }, [load, source]);

  const runGuard = async (e: React.FormEvent) => {
    e.preventDefault();
    const sym = symbol.trim().toUpperCase();
    const amt = Number(amount);
    if (!sym || !amt || amt <= 0) return;
    setChecking(true);
    try {
      const res = await tradeAutopsyApi.evaluateGuard({
        symbol: sym,
        side,
        amount: amt,
        current_day_change_pct: dayMove !== '' ? Number(dayMove) : undefined,
      });
      setGuardRes(res);
    } catch {
      setError('Could not run Pre-Trade Mistake Guard.');
    } finally {
      setChecking(false);
    }
  };

  if (loading) {
    return (
      <div className={`${ui.card} p-5 flex items-center gap-3 text-[13.5px] text-stone-500`}>
        <Loader2 className="h-4 w-4 animate-spin text-emerald-600" />
        Running 60-Second FIFO Trade Autopsy against SPY…
      </div>
    );
  }

  const s = data?.summary;
  const hasClosed = (s?.closed_trade_count ?? 0) > 0;

  return (
    <div className="space-y-3">
      {/* Main Autopsy Dark Command Hero */}
      <div className={`${ui.heroDark} p-5`}>
        <div className="pointer-events-none absolute -top-24 -right-16 h-56 w-56 rounded-full bg-rose-500/15 blur-3xl" />
        <div className="relative flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl bg-rose-500/20 text-rose-300 border border-rose-400/30">
                <Shield className="h-4.5 w-4.5" />
              </span>
              <h3 className="text-[17.5px] font-bold text-white tracking-tight">
                60-Second Brokerage Trade Autopsy
              </h3>
              {data?.broker && (
                <span className="rounded-full bg-white/10 border border-white/15 px-2.5 py-0.5 text-[11px] font-bold uppercase text-slate-200">
                  {data.broker}
                </span>
              )}
            </div>
            <p className="mt-1.5 text-[12.5px] text-slate-300 max-w-2xl">
              FIFO round-trip reconstruction + exact-window SPY alpha + 6 quantified behavioral leak detectors on your real fills.
            </p>
          </div>

          <div className="flex items-center gap-2">
            <select
              value={source}
              onChange={e => setSource(e.target.value as 'auto' | 'db')}
              className="rounded-xl border border-white/15 bg-white/[0.08] px-3 py-1.5 text-[12px] font-semibold text-white focus:outline-none"
            >
              <option value="auto" className="text-slate-900">Connected broker (auto)</option>
              <option value="db" className="text-slate-900">Full SnapTrade DB history</option>
            </select>
            <button
              onClick={() => load(source, true)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-white/15 bg-white/[0.08] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-white/[0.15] transition-colors"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
          </div>
        </div>

        {error && <div className="relative mt-3 rounded-xl bg-rose-500/20 border border-rose-400/30 px-3 py-2 text-[12.5px] text-rose-200">{error}</div>}

        {!hasClosed ? (
          <div className="relative mt-4 rounded-xl border border-white/10 bg-white/[0.06] p-4 text-[13px] text-slate-300">
            No closed BUY→SELL round-trips found in this broker source yet. Connect SnapTrade or switch to <strong className="text-white">Full SnapTrade DB history</strong> above if your historical fills live in your synced brokerage ledger.
          </div>
        ) : s && (
          <div className="relative mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            <StatTile
              label="Realized P&L"
              value={fmtSignedUsd(s.total_realized_pnl_dollars)}
              sub={`${s.closed_trade_count} closed · ${s.open_lot_count} open`}
              tone={s.total_realized_pnl_dollars >= 0 ? 'text-emerald-400' : 'text-rose-400'}
            />
            <StatTile
              label="Total SPY Alpha $"
              value={fmtSignedUsd(s.total_alpha_dollars)}
              sub={`${fmtPct(s.avg_alpha_pct)} avg/trade`}
              tone={s.total_alpha_dollars >= 0 ? 'text-emerald-400' : 'text-rose-400'}
            />
            <StatTile
              label="Win Rate / PF"
              value={`${s.win_rate_pct.toFixed(1)}%`}
              sub={`PF ${s.profit_factor != null ? s.profit_factor.toFixed(2) : '—'} · avg ${s.avg_holding_days.toFixed(1)}d`}
            />
            <StatTile
              label="Median Size"
              value={fmtUsd(s.median_position_size)}
              sub={`${s.unique_symbols_closed} tickers traded`}
            />
          </div>
        )}
      </div>

      {/* Leaks & Personal Edge White Elevated Breakdown Card */}
      {hasClosed && s && data && (
        <div className={`${ui.card} p-4 sm:p-5`}>
          <div>
              <div className="flex items-center justify-between">
                <span className="text-[12px] font-bold uppercase tracking-wider text-stone-500">
                  Top Dollar Leaks
                </span>
                <button
                  onClick={() =>
                    openChatWithPrompt(
                      `Run get_trade_autopsy() on my account and build a concrete action plan to plug my top 2 dollar leaks while protecting my personal edge.`,
                      'Trade Autopsy Plan'
                    )
                  }
                  className="inline-flex items-center gap-1 text-[12px] font-semibold text-emerald-700 hover:underline"
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  Build fix plan in chat
                </button>
              </div>

              {data.top_dollar_leaks.length === 0 ? (
                <div className="mt-2 flex items-center gap-2 rounded-xl border border-emerald-200/70 bg-emerald-50/70 p-3 text-[13px] text-emerald-800">
                  <CheckCircle2 className="h-4 w-4 shrink-0" />
                  No statistically material behavioral dollar leaks detected in your closed ledger.
                </div>
              ) : (
                <div className="mt-2 space-y-2">
                  {data.top_dollar_leaks.slice(0, 4).map(leak => (
                    <div
                      key={leak.leak_id}
                      className="rounded-xl border border-stone-100 bg-stone-50/60 p-3.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <AlertTriangle className="h-4 w-4 text-amber-600 shrink-0" />
                          <span className="text-[13.5px] font-bold text-gray-900">{leak.title}</span>
                          <span className="rounded-full bg-white border border-stone-200 px-2 py-0.5 text-[10.5px] font-semibold text-stone-500">
                            {leak.confidence_level} conf · n={leak.n}
                          </span>
                        </div>
                        <span className="text-[13.5px] font-bold tabular-nums text-red-600">
                          −{fmtUsd(Math.abs(leak.dollar_cost || leak.alpha_drag_dollars))}
                        </span>
                      </div>
                      <p className="mt-1 text-[12.5px] text-stone-700">{leak.headline}</p>
                      <p className="mt-1 text-[11.5px] text-stone-500">
                        <strong>Rule:</strong> {leak.actionable_rule}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Personal Edge + Best/Worst Symbols */}
            {(data.personal_edge.strengths.length > 0 || data.personal_edge.top_symbols.length > 0) && (
              <div className="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="rounded-xl border border-emerald-100 bg-emerald-50/40 p-3.5">
                  <div className="flex items-center gap-1.5 text-[11.5px] font-bold uppercase tracking-wider text-emerald-800">
                    <TrendingUp className="h-3.5 w-3.5" />
                    Where You Beat SPY
                  </div>
                  {data.personal_edge.strengths.length === 0 ? (
                    <p className="mt-2 text-[12.5px] text-stone-500">Keep logging trades to isolate your highest-alpha setup.</p>
                  ) : (
                    <ul className="mt-2 space-y-1.5 text-[12.5px] text-stone-700">
                      {data.personal_edge.strengths.slice(0, 3).map(st => (
                        <li key={st.edge_id}>
                          <span className="font-semibold text-gray-900">{st.title}:</span> {st.headline}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="rounded-xl border border-stone-100 bg-stone-50/50 p-3.5">
                  <div className="text-[11.5px] font-bold uppercase tracking-wider text-stone-500">
                    Best &amp; Worst Tickers
                  </div>
                  <div className="mt-2 space-y-1 text-[12px] tabular-nums">
                    {data.personal_edge.top_symbols.slice(0, 2).map(sym => (
                      <div key={`top-${sym.symbol}`} className="flex items-center justify-between">
                        <button onClick={() => openStock(sym.symbol)} className="font-bold text-gray-900 hover:underline">
                          {sym.symbol} <span className="font-normal text-stone-400">(n={sym.n})</span>
                        </button>
                        <span className="font-semibold text-emerald-600">{fmtSignedUsd(sym.total_pnl_dollars)}</span>
                      </div>
                    ))}
                    {data.personal_edge.worst_symbols.slice(0, 2).map(sym => (
                      <div key={`bad-${sym.symbol}`} className="flex items-center justify-between">
                        <button onClick={() => openStock(sym.symbol)} className="font-bold text-gray-900 hover:underline">
                          {sym.symbol} <span className="font-normal text-stone-400">(n={sym.n})</span>
                        </button>
                        <span className="font-semibold text-red-600">{fmtSignedUsd(sym.total_pnl_dollars)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}
        </div>
      )}

      {/* Interactive Pre-Trade Mistake Guard */}
      <div className={`${ui.card} p-4 sm:p-5`}>
        <div className="text-[14px] font-bold text-gray-900">Pre-Trade Mistake Guard</div>
        <p className="mt-0.5 text-[12px] text-stone-500">
          Test any trade before you place it — scores strictly against <em>your</em> own losing patterns (zero false positives on styles you profit from).
        </p>

        <form onSubmit={runGuard} className="mt-3 grid grid-cols-2 gap-2.5 sm:grid-cols-5">
          <input
            value={symbol}
            onChange={e => setSymbol(e.target.value.toUpperCase())}
            placeholder="Ticker (NVDA)"
            className="rounded-lg border border-stone-200 px-2.5 py-1.5 text-[13px] font-semibold uppercase text-gray-900"
          />
          <select
            value={side}
            onChange={e => setSide(e.target.value as 'BUY' | 'SELL')}
            className="rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[13px] font-medium text-gray-900"
          >
            <option value="BUY">BUY</option>
            <option value="SELL">SELL</option>
          </select>
          <input
            type="number"
            min={10}
            value={amount}
            onChange={e => setAmount(e.target.value)}
            placeholder="Amount $"
            className="rounded-lg border border-stone-200 px-2.5 py-1.5 text-[13px] tabular-nums text-gray-900"
          />
          <input
            type="number"
            step="0.1"
            value={dayMove}
            onChange={e => setDayMove(e.target.value)}
            placeholder="Day % (auto)"
            className="rounded-lg border border-stone-200 px-2.5 py-1.5 text-[13px] tabular-nums text-gray-900"
          />
          <button
            type="submit"
            disabled={checking}
            className="col-span-2 sm:col-span-1 inline-flex items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-3 py-1.5 text-[12.5px] font-bold text-white hover:bg-gray-800 disabled:opacity-50"
          >
            {checking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ShieldAlert className="h-3.5 w-3.5" />}
            Check trade
          </button>
        </form>

        {guardRes && (
          <div
            className={`mt-3 rounded-xl border p-3.5 ${
              guardRes.guard.verdict === 'clear'
                ? 'border-emerald-200 bg-emerald-50/70'
                : guardRes.guard.verdict === 'caution'
                  ? 'border-amber-200 bg-amber-50/70'
                  : 'border-red-200 bg-red-50/70'
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[13.5px] font-bold text-gray-900">{guardRes.guard.summary}</span>
              <span className="rounded-full bg-white px-2.5 py-0.5 text-[11.5px] font-bold tabular-nums text-gray-800 border border-stone-200">
                Risk {guardRes.guard.risk_score}/100
              </span>
            </div>
            {guardRes.guard.suggested_position_size != null && (
              <div className="mt-1 text-[12px] font-semibold text-red-700">
                Suggested risk-capped size: {fmtUsd(guardRes.guard.suggested_position_size)}
              </div>
            )}
            {guardRes.guard.warnings.length > 0 && (
              <ul className="mt-2 space-y-1 text-[12px] text-stone-700">
                {guardRes.guard.warnings.map(w => (
                  <li key={w.leak_id}>• {w.message}</li>
                ))}
              </ul>
            )}
            {guardRes.guard.edge_alignments.length > 0 && (
              <ul className="mt-2 space-y-1 text-[12px] text-emerald-800">
                {guardRes.guard.edge_alignments.map(ea => (
                  <li key={ea.edge_id}>✓ {ea.message}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function StatTile({ label, value, sub, tone }: { label: string; value: string; sub: string; tone?: string }) {
  return (
    <div className={ui.heroTile}>
      <div className="text-[11px] font-medium text-slate-400">{label}</div>
      <div className={`mt-0.5 text-[19px] font-bold tabular-nums ${tone || 'text-white'}`}>{value}</div>
      <div className="text-[11px] text-slate-400">{sub}</div>
    </div>
  );
}
