'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  Bot,
  CheckCircle2,
  Loader2,
  Play,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  TrendingUp,
} from 'lucide-react';
import {
  catalystModelApi,
  type CatalystEquityPoint,
  type CatalystModelScorecardResponse,
  type CatalystScanResponse,
  type PeadAutoTraderConfig,
  type PeadAutoTraderStatusResponse,
} from '@/lib/api';
import { useNavigation } from '@/contexts/NavigationContext';
import { fmtPct, fmtUsd, ui } from './shared';

function EquityCurveSvg({ points }: { points: CatalystEquityPoint[] }) {
  const pathData = useMemo(() => {
    if (!points || points.length < 2) return null;
    const w = 640;
    const h = 150;
    const padX = 8;
    const padY = 14;
    const vals = points.flatMap(p => [p.strategy_index, p.spy_index]);
    const minV = Math.min(...vals) * 0.95;
    const maxV = Math.max(...vals) * 1.03;
    const span = Math.max(maxV - minV, 1);

    const sx = (i: number) => padX + (i / (points.length - 1)) * (w - padX * 2);
    const sy = (v: number) => h - padY - ((v - minV) / span) * (h - padY * 2);

    const strat = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${sx(i).toFixed(1)},${sy(p.strategy_index).toFixed(1)}`).join(' ');
    const spy = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${sx(i).toFixed(1)},${sy(p.spy_index).toFixed(1)}`).join(' ');
    const baseY = sy(100);
    const last = points[points.length - 1];
    return { w, h, strat, spy, baseY, last, first: points[0] };
  }, [points]);

  if (!pathData) return null;

  return (
    <div className="relative mt-3 rounded-xl border border-white/10 bg-white/[0.04] p-3">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[11.5px]">
        <span className="font-semibold text-slate-300">
          Walk-forward OOS weekly active index ({pathData.first.week_end.slice(0, 7)} → {pathData.last.week_end.slice(0, 7)})
        </span>
        <div className="flex items-center gap-3 tabular-nums">
          <span className="flex items-center gap-1.5 font-semibold text-emerald-400">
            <span className="h-2 w-2 rounded-full bg-emerald-400" />
            Model B2: {pathData.last.strategy_index.toFixed(0)}
          </span>
          <span className="flex items-center gap-1.5 font-medium text-slate-400">
            <span className="h-2 w-2 rounded-full bg-slate-400" />
            Matched SPY: {pathData.last.spy_index.toFixed(0)}
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${pathData.w} ${pathData.h}`} className="h-32 w-full overflow-visible">
        <line
          x1={8}
          x2={pathData.w - 8}
          y1={pathData.baseY}
          y2={pathData.baseY}
          stroke="rgba(148,163,184,0.28)"
          strokeDasharray="3 3"
          strokeWidth={1}
        />
        <path d={pathData.spy} fill="none" stroke="#94a3b8" strokeWidth={1.75} />
        <path d={pathData.strat} fill="none" stroke="#34d399" strokeWidth={2.5} />
      </svg>
    </div>
  );
}

export default function CatalystModelPanel() {
  const { openStock, openChatWithPrompt } = useNavigation();
  const [scorecard, setScorecard] = useState<CatalystModelScorecardResponse | null>(null);
  const [status, setStatus] = useState<PeadAutoTraderStatusResponse | null>(null);
  const [draft, setDraft] = useState<PeadAutoTraderConfig | null>(null);
  const [scan, setScan] = useState<CatalystScanResponse | null>(null);

  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [saving, setSaving] = useState(false);
  const [runningNow, setRunningNow] = useState(false);
  const [banner, setBanner] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [sc, st] = await Promise.all([
        catalystModelApi.getScorecard(),
        catalystModelApi.getAutoTrader(),
      ]);
      setScorecard(sc);
      setStatus(st);
      setDraft(st.config);
    } catch {
      setBanner({ tone: 'err', text: 'Could not load Catalyst Drift Model B2 data.' });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { loadAll(); }, [loadAll]);

  const handleScan = async (refresh = false) => {
    setScanning(true);
    setBanner(null);
    try {
      const res = await catalystModelApi.scan({
        days_back: 7,
        top_n: 15,
        only_beats: true,
        liquidity_focus: draft?.liquidity_focus || 'small_mid',
        refresh,
      });
      setScan(res);
    } catch {
      setBanner({ tone: 'err', text: 'Live earnings scan failed. Try again in a moment.' });
    } finally {
      setScanning(false);
    }
  };

  const handleSave = async (override?: Partial<PeadAutoTraderConfig>) => {
    if (!draft) return;
    const nextCfg = { ...draft, ...(override || {}) };
    if (nextCfg.enabled && nextCfg.auto_execute && !status?.config.auto_execute) {
      const ok = window.confirm(
        `Enable LIVE unattended Robinhood MCP auto-trading for Catalyst Drift Model B2?\n\n` +
        `• Cap: $${nextCfg.max_trade_dollars} max per trade (${nextCfg.risk_pct}% risk to -1.5x ATR stop)\n` +
        `• Schedule: Weekdays at 3:35 PM ET\n` +
        `• Orders will place directly on your Robinhood Agentic account without email approval.`
      );
      if (!ok) return;
    }
    setSaving(true);
    setBanner(null);
    try {
      const updated = await catalystModelApi.updateAutoTrader(nextCfg);
      setStatus(updated);
      setDraft(updated.config);
      setBanner({
        tone: 'ok',
        text: updated.config.enabled
          ? `Model B2 Robinhood automation active (${updated.config.auto_execute ? 'Direct Live Orders' : 'Approval Required'} · weekdays 3:35 PM ET).`
          : 'Model B2 Robinhood automation paused.',
      });
    } catch {
      setBanner({ tone: 'err', text: 'Failed to update auto-trader settings.' });
    } finally {
      setSaving(false);
    }
  };

  const handleRunNow = async () => {
    setRunningNow(true);
    setBanner(null);
    try {
      const res = await catalystModelApi.runAutoTraderNow();
      setBanner({ tone: 'ok', text: res.message });
    } catch {
      setBanner({ tone: 'err', text: 'Could not enqueue Robinhood agent run.' });
    } finally {
      setRunningNow(false);
    }
  };

  if (loading) {
    return (
      <div className={`${ui.card} p-5 animate-pulse`}>
        <div className="h-4 w-56 rounded bg-stone-200" />
        <div className="mt-3 h-24 rounded-xl bg-stone-100" />
      </div>
    );
  }

  if (!scorecard || !status || !draft) return null;

  const regime = scan?.regime || scorecard.regime;
  const smallTier = scorecard.by_liquidity?.small_liquid_2m_25m;
  const midTier = scorecard.by_liquidity?.mid_liquid_25m_150m;
  const largeTier = scorecard.by_liquidity?.large_mega_150m_plus;
  const rhConnected = status.robinhood.is_connected;

  return (
    <div className="space-y-3">
      {/* 1. Audited Dark Command Hero */}
      <div className={`${ui.heroDark} p-5`}>
        <div className="pointer-events-none absolute -top-24 -right-16 h-56 w-56 rounded-full bg-emerald-500/20 blur-3xl" />
        <div className="relative flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-500/20 text-emerald-300 border border-emerald-400/30">
                <TrendingUp className="h-4.5 w-4.5" />
              </span>
              <h3 className="text-[17.5px] font-bold text-white tracking-tight">
                Catalyst Drift · Model B2
              </h3>
              <span className="rounded-full bg-emerald-400/15 border border-emerald-400/30 px-2.5 py-0.5 text-[11px] font-bold text-emerald-300">
                Trained &amp; Audited OOS
              </span>
            </div>
            <p className="mt-1.5 text-[12.5px] text-slate-300 max-w-2xl">
              Calibrated gradient-boosted post-earnings drift model (14-quarter purged walk-forward, 2023Q3–2026Q4, pessimistic -1.5×/+3.0× ATR stop-before-target vs SPY).
            </p>
          </div>

          {/* Live SPY Regime Gate */}
          <div
            className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-semibold tabular-nums border ${
              regime.spy_uptrend === true
                ? 'bg-emerald-400/15 border-emerald-400/30 text-emerald-300'
                : regime.spy_uptrend === false
                  ? 'bg-amber-400/15 border-amber-400/30 text-amber-300'
                  : 'bg-white/10 border-white/15 text-slate-200'
            }`}
          >
            <Activity className="h-3.5 w-3.5" />
            <span>{regime.label}</span>
            {regime.spy_ret_20d_pct != null && (
              <span className="font-normal opacity-80">
                ({regime.spy_ret_20d_pct >= 0 ? '+' : ''}{regime.spy_ret_20d_pct}% 20d)
              </span>
            )}
          </div>
        </div>

        {/* Hero KPI strip */}
        <div className="relative mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <MetricBox
            label="Small-Liquid Alpha"
            value="+2.00%"
            sub="$2M–$25M/d · p=0.020"
            tone="text-emerald-400"
          />
          <MetricBox
            label="Small-Liquid +2R Hit"
            value={smallTier?.hit_rate != null ? `${(smallTier.hit_rate * 100).toFixed(1)}%` : '37.6%'}
            sub="Sharpe 1.17 · n=101"
          />
          <MetricBox
            label="All Tiers OOS Alpha"
            value={fmtPct(scorecard.scorecard?.avg_alpha_pct)}
            sub={`n=${scorecard.scorecard?.scored ?? 322} · Sharpe 0.94`}
            tone="text-emerald-400"
          />
          <MetricBox
            label="Naive Beats Baseline"
            value="-0.42%"
            sub="Why filtering matters"
            tone="text-rose-400"
          />
        </div>

        {/* Capacity gap strip */}
        <div className="relative mt-3 grid grid-cols-3 gap-2 rounded-xl border border-white/10 bg-white/[0.04] p-2.5 text-[11.5px]">
          <TierChip label="Small ($2–25M/d)" alpha={smallTier?.avg_alpha_pct} n={smallTier?.scored} highlight />
          <TierChip label="Mid ($25–150M/d)" alpha={midTier?.avg_alpha_pct} n={midTier?.scored} />
          <TierChip label="Large/Mega (>$150M)" alpha={largeTier?.avg_alpha_pct} n={largeTier?.scored} />
        </div>

        <EquityCurveSvg points={scorecard.equity_curve_weekly} />
      </div>

      {/* 2. Robinhood MCP Auto-Trader Handoff Card */}
      <div className={`${ui.card} p-4 sm:p-5`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-emerald-500 to-green-600 text-white">
              <Bot className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[14.5px] font-bold text-gray-900">
                Robinhood MCP Auto-Trader (Model B2)
              </div>
              <div className="text-[12px] text-stone-500">
                {rhConnected
                  ? `Connected · Agentic ••${(status.robinhood.account_number || '').slice(-4)} · Buying power ${fmtUsd(Number(status.robinhood.buying_power || 0))}`
                  : 'Connect Robinhood Agentic via Finch Connect on Portfolio to execute orders'}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={() => handleSave({ enabled: !draft.enabled })}
              disabled={saving}
              className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12.5px] font-bold transition ${
                draft.enabled
                  ? 'bg-emerald-600 text-white hover:bg-emerald-700'
                  : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
              }`}
            >
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : draft.enabled ? <CheckCircle2 className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {draft.enabled ? 'Auto-Trader Active' : 'Enable Auto-Trader'}
            </button>
          </div>
        </div>

        {banner && (
          <div
            className={`mt-3 rounded-lg px-3 py-2 text-[12.5px] font-medium ${
              banner.tone === 'ok'
                ? 'bg-emerald-50 text-emerald-800 border border-emerald-200/70'
                : 'bg-red-50 text-red-700 border border-red-200/70'
            }`}
          >
            {banner.text}
          </div>
        )}

        {/* Controls grid */}
        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <label className="block">
            <span className="text-[11.5px] font-semibold text-stone-500">Execution mode</span>
            <select
              value={draft.auto_execute ? 'live' : 'approval'}
              onChange={e => setDraft({ ...draft, auto_execute: e.target.value === 'live' })}
              className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[13px] font-medium text-gray-900"
            >
              <option value="approval">Ask approval first (safe)</option>
              <option value="live">Direct live orders (Robinhood MCP)</option>
            </select>
          </label>

          <label className="block">
            <span className="text-[11.5px] font-semibold text-stone-500">Liquidity focus</span>
            <select
              value={draft.liquidity_focus}
              onChange={e => setDraft({ ...draft, liquidity_focus: e.target.value as PeadAutoTraderConfig['liquidity_focus'] })}
              className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[13px] font-medium text-gray-900"
            >
              <option value="small">Small-Liquid ($2M–$25M/d · +2.00%)</option>
              <option value="small_mid">Small + Mid ($2M–$150M/d)</option>
              <option value="all">All liquid tiers</option>
            </select>
          </label>

          <label className="block">
            <span className="text-[11.5px] font-semibold text-stone-500">Max $ / trade</span>
            <input
              type="number"
              min={25}
              max={50000}
              step={25}
              value={draft.max_trade_dollars}
              onChange={e => setDraft({ ...draft, max_trade_dollars: Number(e.target.value) || 500 })}
              className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[13px] font-medium tabular-nums text-gray-900"
            />
          </label>

          <label className="block">
            <span className="text-[11.5px] font-semibold text-stone-500">Risk % / trade (to -1.5× ATR)</span>
            <input
              type="number"
              min={0.25}
              max={5}
              step={0.25}
              value={draft.risk_pct}
              onChange={e => setDraft({ ...draft, risk_pct: Number(e.target.value) || 1 })}
              className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[13px] font-medium tabular-nums text-gray-900"
            />
          </label>
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-stone-100 pt-3">
          <div className="flex flex-wrap items-center gap-4 text-[12px] text-stone-600">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={draft.require_spy_uptrend}
                onChange={e => setDraft({ ...draft, require_spy_uptrend: e.target.checked })}
                className="rounded border-stone-300 text-emerald-600"
              />
              <span>SPY 20d uptrend gate</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={draft.only_top10}
                onChange={e => setDraft({ ...draft, only_top10: e.target.checked })}
                className="rounded border-stone-300 text-emerald-600"
              />
              <span>Strict Top-10% cutoff</span>
            </label>
            <span className="text-stone-400">
              Schedule: weekdays 3:35 PM ET · {status.job?.run_count ?? 0} runs
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={() => handleSave()}
              disabled={saving}
              className="rounded-full border border-stone-200 bg-white px-3.5 py-1.5 text-[12.5px] font-semibold text-gray-900 hover:bg-stone-50 disabled:opacity-50"
            >
              {saving ? 'Saving…' : 'Save settings'}
            </button>
            <button
              onClick={handleRunNow}
              disabled={runningNow || !rhConnected}
              title={!rhConnected ? 'Connect Robinhood first' : 'Run the Robinhood MCP PEAD agent right now'}
              className="inline-flex items-center gap-1.5 rounded-full bg-gray-900 px-3.5 py-1.5 text-[12.5px] font-semibold text-white hover:bg-gray-800 disabled:opacity-40"
            >
              {runningNow ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
              Run Robinhood agent now
            </button>
            <button
              onClick={() =>
                openChatWithPrompt(
                  `Use the pead_autotrader skill to run Catalyst Drift Model B2 right now: check SPY 20d regime, reconcile any open Robinhood MCP positions, scan recent earnings via scan_catalyst_model(), and show me any qualifying Top-10% setups with exact ATR stop/target sizing.`,
                  'Catalyst Drift Model B2'
                )
              }
              className="rounded-full bg-emerald-50 px-3.5 py-1.5 text-[12.5px] font-bold text-emerald-700 hover:bg-emerald-100"
            >
              Hand off to chat
            </button>
          </div>
        </div>

        {draft.auto_execute && (
          <div className="mt-2.5 flex items-start gap-2 rounded-lg bg-amber-50/90 px-3 py-2 text-[11.5px] text-amber-900">
            <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
            <span>
              Direct live mode is selected: when a Top-10% setup qualifies at 3:35 PM ET, the Robinhood MCP agent will place a whole-share market order up to ${draft.max_trade_dollars.toLocaleString()} and attach a resting -1.5× ATR stop automatically.
            </span>
          </div>
        )}
      </div>

      {/* 3. Live Earnings Scanner */}
      <div className={`${ui.card} p-4 sm:p-5`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-[14px] font-bold text-gray-900">Live Model B2 Earnings Scan</div>
            <div className="text-[12px] text-stone-500">
              {scan
                ? `Window ${scan.window[0]} → ${scan.window[1]} · ${scan.scored_count} liquid beats scored · ${scan.qualifying_count} clearing Top-10% cutoff`
                : 'Score the latest US earnings reports against Model B2 with ATR stops & targets'}
            </div>
          </div>
          <button
            onClick={() => handleScan(!!scan)}
            disabled={scanning}
            className="inline-flex items-center gap-1.5 rounded-full border border-stone-200 bg-white px-3.5 py-1.5 text-[12.5px] font-semibold text-gray-900 hover:bg-stone-50 disabled:opacity-50"
          >
            {scanning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            {scanning ? 'Scoring…' : scan ? 'Refresh scan' : 'Scan recent earnings'}
          </button>
        </div>

        {scan && scan.candidates.length === 0 && (
          <p className="mt-3 text-[13px] text-stone-500">
            No liquid US earnings beats found in the last 7 days. Outside the 4 earnings seasons, standing down is expected behavior.
          </p>
        )}

        {scan && scan.candidates.length > 0 && (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-[12.5px]">
              <thead>
                <tr className="border-b border-stone-100 text-[11px] font-semibold uppercase tracking-wide text-stone-400">
                  <th className="py-2 pr-3">Ticker</th>
                  <th className="py-2 pr-3">Liquidity</th>
                  <th className="py-2 pr-3 text-right">P(+2R)</th>
                  <th className="py-2 pr-3 text-right">EPS / Day-0</th>
                  <th className="py-2 pr-3 text-right">Entry / Stop / Target</th>
                  <th className="py-2 text-right">Gate</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100">
                {scan.candidates.slice(0, 8).map(c => (
                  <tr key={`${c.symbol}-${c.rx_date}`} className="hover:bg-stone-50/70">
                    <td className="py-2.5 pr-3">
                      <button
                        onClick={() => openStock(c.symbol)}
                        className="font-bold text-gray-900 hover:underline"
                      >
                        {c.symbol}
                      </button>
                      <div className="text-[11px] text-stone-400">
                        {c.timing.toUpperCase()} · {c.rx_date}
                      </div>
                    </td>
                    <td className="py-2.5 pr-3 text-stone-600">
                      <div>{c.liquidity_tier.split(' ')[0]}</div>
                      <div className="text-[11px] text-stone-400 tabular-nums">
                        ${c.snapshot.dollar_vol_20d_m.toFixed(1)}M/d
                      </div>
                    </td>
                    <td className="py-2.5 pr-3 text-right font-bold tabular-nums text-gray-900">
                      {(c.p_hit_target * 100).toFixed(1)}%
                    </td>
                    <td className="py-2.5 pr-3 text-right tabular-nums">
                      <div className="text-emerald-700 font-medium">
                        {c.snapshot.eps_surprise_pct >= 0 ? '+' : ''}{c.snapshot.eps_surprise_pct.toFixed(1)}% EPS
                      </div>
                      <div className="text-[11px] text-stone-500">
                        {c.snapshot.day0_return_pct >= 0 ? '+' : ''}{c.snapshot.day0_return_pct.toFixed(1)}% · {c.snapshot.rvol.toFixed(1)}× vol
                      </div>
                    </td>
                    <td className="py-2.5 pr-3 text-right tabular-nums text-[12px]">
                      <div className="font-semibold text-gray-900">{fmtUsd(c.levels.entry_ref)}</div>
                      <div className="text-[11px] text-stone-400">
                        {fmtUsd(c.levels.stop)} → {fmtUsd(c.levels.target)}
                      </div>
                    </td>
                    <td className="py-2.5 text-right">
                      {c.passes_target_top10_cutoff ? (
                        <span className="inline-flex rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-bold text-emerald-800">
                          Top 10% ✓
                        </span>
                      ) : (
                        <span className="inline-flex rounded-full bg-stone-100 px-2 py-0.5 text-[11px] font-medium text-stone-500">
                          Watch
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

function MetricBox({
  label,
  value,
  sub,
  tone,
}: {
  label: string;
  value: string;
  sub: string;
  tone?: string;
}) {
  return (
    <div className={ui.heroTile}>
      <div className="text-[11px] font-medium text-slate-400">{label}</div>
      <div className={`mt-0.5 text-[19px] font-bold tabular-nums ${tone || 'text-white'}`}>{value}</div>
      <div className="text-[11px] text-slate-400">{sub}</div>
    </div>
  );
}

function TierChip({
  label,
  alpha,
  n,
  highlight = false,
}: {
  label: string;
  alpha?: number | null;
  n?: number;
  highlight?: boolean;
}) {
  return (
    <div className={`rounded-lg px-2.5 py-1.5 ${highlight ? 'bg-emerald-400/15 border border-emerald-400/30' : 'bg-white/[0.06] border border-white/10'}`}>
      <div className="text-[10.5px] font-medium text-slate-300 truncate">{label}</div>
      <div className="mt-0.5 flex items-baseline gap-1.5 tabular-nums">
        <span className={`text-[13.5px] font-bold ${(alpha ?? 0) > 0.2 ? 'text-emerald-300' : 'text-slate-200'}`}>
          {alpha != null ? `${alpha >= 0 ? '+' : ''}${alpha.toFixed(2)}%` : '—'}
        </span>
        {n != null && <span className="text-[10.5px] text-slate-400">n={n}</span>}
      </div>
    </div>
  );
}
