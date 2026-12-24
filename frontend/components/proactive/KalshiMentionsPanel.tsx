'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  AlertCircle,
  BookmarkPlus,
  Check,
  ChevronDown,
  ChevronUp,
  Loader2,
  Mic,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
} from 'lucide-react';
import {
  kalshiMentionsApi,
  type KalshiMentionPick,
  type KalshiMentionPicksResponse,
  type KalshiMentionSignal,
  type KalshiMentionsOverviewResponse,
  type KalshiMentionsScanResponse,
} from '@/lib/api';
import { useNavigation } from '@/contexts/NavigationContext';
import { ui } from './shared';

const KILL_SWITCH_STYLES: Record<string, { bg: string; text: string; border: string }> = {
  healthy: { bg: 'bg-emerald-50', text: 'text-emerald-700', border: 'border-emerald-200' },
  watch: { bg: 'bg-amber-50', text: 'text-amber-700', border: 'border-amber-200' },
  decay_alert: { bg: 'bg-red-50', text: 'text-red-700', border: 'border-red-200' },
  calibrating: { bg: 'bg-stone-50', text: 'text-stone-700', border: 'border-stone-200' },
};

export default function KalshiMentionsPanel() {
  const { openChatWithPrompt } = useNavigation();
  const [overview, setOverview] = useState<KalshiMentionsOverviewResponse | null>(null);
  const [picksData, setPicksData] = useState<KalshiMentionPicksResponse | null>(null);
  const [scanData, setScanData] = useState<KalshiMentionsScanResponse | null>(null);

  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [loggingTicker, setLoggingTicker] = useState<string | null>(null);
  const [loggedTickers, setLoggedTickers] = useState<Record<string, boolean>>({});
  const [showResearch, setShowResearch] = useState(false);
  const [showManualForm, setShowManualForm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  // Scanner settings
  const [bankroll, setBankroll] = useState('10000');
  const [maxEventRiskPct, setMaxEventRiskPct] = useState('2.0');
  const [maxSpread, setMaxSpread] = useState('4');

  // Manual pick logging form (useful when user checks Kalshi UI directly)
  const [mTicker, setMTicker] = useState('');
  const [mWord, setMWord] = useState('');
  const [mNoAsk, setMNoAsk] = useState('55');
  const [mContracts, setMContracts] = useState('100');
  const [mSubmitting, setMSubmitting] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [ov, pk] = await Promise.all([
        kalshiMentionsApi.getOverview(),
        kalshiMentionsApi.listPicks(100).catch(() => null),
      ]);
      setOverview(ov);
      if (pk) {
        setPicksData(pk);
        const openMap: Record<string, boolean> = {};
        for (const p of pk.picks) {
          if (p.status === 'open') openMap[p.ticker] = true;
        }
        setLoggedTickers(openMap);
      }
      // Auto-load today's top setups immediately (uses 5-min backend cache so it's fast & rate-limit-safe)
      setScanning(true);
      kalshiMentionsApi
        .scan({ bankroll_dollars: 10000, max_event_risk_pct: 2.0, max_spread_cents: 4, refresh: false })
        .then(res => setScanData(res))
        .catch(() => {})
        .finally(() => setScanning(false));
    } catch {
      setError('Could not load Kalshi Mentions Tracker overview.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const handleScan = async (forceRefresh = false) => {
    setScanning(true);
    setError(null);
    setStatusMsg(null);
    try {
      const res = await kalshiMentionsApi.scan({
        bankroll_dollars: Math.max(100, Number(bankroll) || 10000),
        max_event_risk_pct: Math.max(0.25, Math.min(10, Number(maxEventRiskPct) || 2.0)),
        max_spread_cents: Math.max(1, Math.min(15, Number(maxSpread) || 4)),
        refresh: forceRefresh,
      });
      setScanData(res);
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(msg || 'Live Kalshi orderbook scan failed — check Kalshi API connectivity from backend.');
    } finally {
      setScanning(false);
    }
  };

  const handleLogSignal = async (sig: KalshiMentionSignal) => {
    setLoggingTicker(sig.ticker);
    setError(null);
    try {
      await kalshiMentionsApi.logPick({
        ticker: sig.ticker,
        event_ticker: sig.event_ticker,
        bucket: sig.bucket,
        title: sig.title,
        word_label: sig.word_label,
        entry_no_ask_cents: sig.no_ask_cents,
        entry_yes_bid_cents: sig.yes_bid_cents,
        entry_spread_cents: sig.spread_cents,
        model_no_prob: sig.blended_no_prob,
        expected_net_roi_pct: sig.expected_net_roi_pct,
        contracts: Math.max(100, sig.suggested_contracts || 100),
        event_close_time: sig.close_time,
      });
      setLoggedTickers(prev => ({ ...prev, [sig.ticker]: true }));
      const updated = await kalshiMentionsApi.listPicks(100);
      setPicksData(updated);
      setStatusMsg(`Tracked BUY NO on ${sig.ticker} (${sig.word_label}) @ ${sig.no_ask_cents}c.`);
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(msg || `Could not log ${sig.ticker}.`);
    } finally {
      setLoggingTicker(null);
    }
  };

  const handleManualLog = async (e: React.FormEvent) => {
    e.preventDefault();
    const t = mTicker.trim().toUpperCase();
    const ask = Math.max(1, Math.min(99, parseInt(mNoAsk, 10) || 55));
    const qty = Math.max(1, parseInt(mContracts, 10) || 100);
    if (!t) return;
    setMSubmitting(true);
    setError(null);
    try {
      await kalshiMentionsApi.logPick({
        ticker: t,
        word_label: mWord.trim() || undefined,
        entry_no_ask_cents: ask,
        entry_yes_bid_cents: 100 - ask,
        entry_spread_cents: 2,
        contracts: qty,
      });
      setMTicker('');
      setMWord('');
      setShowManualForm(false);
      const updated = await kalshiMentionsApi.listPicks(100);
      setPicksData(updated);
      setStatusMsg(`Logged manual NO pick on ${t} @ ${ask}c (${qty} contracts).`);
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(msg || `Could not log ${t}.`);
    } finally {
      setMSubmitting(false);
    }
  };

  const handleRefreshClv = async () => {
    setRefreshing(true);
    setError(null);
    setStatusMsg(null);
    try {
      const res = await kalshiMentionsApi.refreshPicks();
      setPicksData(res);
      setStatusMsg(`Refreshed ${res.updated ?? 0} open pick(s), settled ${res.settled ?? 0}.`);
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(msg || 'Could not refresh live CLV from Kalshi.');
    } finally {
      setRefreshing(false);
    }
  };

  const handleDeletePick = async (pick: KalshiMentionPick) => {
    try {
      await kalshiMentionsApi.deletePick(pick.id);
      const updated = await kalshiMentionsApi.listPicks(100);
      setPicksData(updated);
      setLoggedTickers(prev => {
        const next = { ...prev };
        delete next[pick.ticker];
        return next;
      });
    } catch {
      setError('Could not delete pick.');
    }
  };

  if (loading) {
    return (
      <div className={`${ui.card} p-5 flex items-center gap-3 text-[13.5px] text-stone-500`}>
        <Loader2 className="h-4 w-4 animate-spin text-amber-600" />
        Loading Kalshi Non-Sports Mentions Tracker (Model M1)…
      </div>
    );
  }

  if (!overview) return null;

  const h = overview.scorecard?.highlights;
  const summary = picksData?.summary;
  const ks = summary?.kill_switch;
  const ksStyle = KILL_SWITCH_STYLES[ks?.status || 'calibrating'] || KILL_SWITCH_STYLES.calibrating;

  return (
    <div className="space-y-3">
      {/* 1. Audited OOS Scorecard Header */}
      <div className={`${ui.card} p-4 sm:p-5`}>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-amber-600 text-white">
                <Mic className="h-4 w-4" />
              </span>
              <h3 className="text-[15px] font-bold text-gray-900">
                Kalshi Mentions Tracker · Model M1
              </h3>
              <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-700 border border-amber-200/70">
                Engine 3 · True NO-Ask Audited
              </span>
            </div>
            <p className="mt-1.5 text-[12.5px] text-stone-600 max-w-2xl leading-relaxed">
              Pre-event <strong>Buy NO</strong> on finite-time non-sports speech, press briefing, interview, and earnings Mentions
              using an Empirical Bayes speaker/word base-rate filter (excludes 3h sports broadcasts &amp; vetoes high-hit words).
            </p>
          </div>
          <button
            onClick={() => openChatWithPrompt(
              'Scan live Kalshi non-sports Mentions markets with Model M1, check my tracked picks and CLV kill-switch status, and highlight the best event-capped NO setups.',
              'Kalshi Mentions scan',
            )}
            className="inline-flex items-center gap-1.5 rounded-full bg-amber-50 px-3 py-1.5 text-[12px] font-bold text-amber-800 hover:bg-amber-100"
          >
            <Sparkles className="h-3.5 w-3.5" /> Ask Finch
          </button>
        </div>

        {h && (
          <div className="mt-4 grid grid-cols-2 sm:grid-cols-4 gap-2.5">
            <MetricTile
              label="OOS Net ROI (True Ask)"
              value={`+${h.oos_net_roi_pct.toFixed(1)}%`}
              sub={`+${h.oos_plus_1c_roi_pct.toFixed(1)}% w/ +1c slip · ${h.oos_events} events`}
              tone="emerald"
            />
            <MetricTile
              label="OOS Sharpe / Event t"
              value={`${h.oos_sharpe.toFixed(2)} / ${h.oos_event_t_stat.toFixed(2)}`}
              sub={`Win ${h.oos_win_rate_pct.toFixed(1)}% vs ${h.oos_avg_no_ask_cents.toFixed(0)}c ask`}
              tone="neutral"
            />
            <MetricTile
              label="OOS Pre-Close CLV"
              value={`+${h.oos_avg_clv_drift_cents.toFixed(1)}c`}
              sub={`Vol>=5k ROI: +${h.oos_liquid_5k_roi_pct.toFixed(1)}%`}
              tone="emerald"
            />
            <MetricTile
              label="Controls (Sports / Veto)"
              value={`${h.sports_control_roi_pct.toFixed(1)}% / ${(h.vetoed_words_roi_pct ?? 0).toFixed(1)}%`}
              sub="3h Sports & skipped high-hit words"
              tone="muted"
            />
          </div>
        )}

        {/* Expandable calibration & speaker-bucket breakdown */}
        <button
          onClick={() => setShowResearch(v => !v)}
          className="mt-3 inline-flex items-center gap-1 text-[12px] font-semibold text-stone-500 hover:text-gray-900"
        >
          {showResearch ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          {showResearch ? 'Hide 7-shard walk-forward audit' : 'Show 7-shard walk-forward buckets & calibration'}
        </button>

        {showResearch && (
          <div className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-3 pt-3 border-t border-stone-100">
            <div>
              <div className="text-[11.5px] font-bold uppercase tracking-wider text-stone-400 mb-1.5">
                Walk-Forward ROI by Speaker Bucket (True NO Ask)
              </div>
              <div className="space-y-1">
                {(overview.scorecard?.buckets || []).map(b => (
                  <div key={b.label} className="flex items-center justify-between text-[12px] py-1 border-b border-stone-50 last:border-0">
                    <span className="font-medium text-stone-700">{b.label} <span className="text-stone-400">({b.events} ev)</span></span>
                    <span className={`font-bold tabular-nums ${b.net_roi_pct >= 0 ? 'text-emerald-700' : 'text-red-600'}`}>
                      {b.net_roi_pct >= 0 ? '+' : ''}{b.net_roi_pct.toFixed(1)}% · CLV {b.avg_clv_drift_cents >= 0 ? '+' : ''}{b.avg_clv_drift_cents.toFixed(1)}c
                    </span>
                  </div>
                ))}
              </div>
            </div>
            <div>
              <div className="text-[11.5px] font-bold uppercase tracking-wider text-stone-400 mb-1.5">
                Pre-Event Calibration Curve (Non-Sports ≥12h)
              </div>
              <div className="space-y-1">
                {(overview.scorecard?.calibration || []).map(c => (
                  <div key={c.yes_band} className="flex items-center justify-between text-[12px] py-1 border-b border-stone-50 last:border-0">
                    <span className="font-medium text-stone-700">YES {c.yes_band}¢ <span className="text-stone-400">(n={c.n_markets})</span></span>
                    <span className="tabular-nums text-stone-600">
                      actual {c.actual_yes_pct.toFixed(1)}% · <strong className="text-emerald-700">+{c.no_edge_pp.toFixed(1)}pp NO</strong>
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 2 + 3. Responsive 2-Column Workspace: Live Scanner (left) + CLV Tracker (right) */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
      {/* 2. Live Pre-Event L2 Orderbook Scanner */}
      <div className={`${ui.card} p-4 sm:p-5 xl:col-span-7`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-[14px] font-bold text-gray-900">Live Pre-Event L2 Orderbook Scanner</div>
            <div className="text-[12px] text-stone-500">
              Scores open non-sports Mentions at true NO ask (100 − YES bid) with exact 0.07× fees &amp; per-event correlation caps.
            </div>
          </div>
          <button
            onClick={() => handleScan(true)}
            disabled={scanning}
            className="inline-flex items-center gap-1.5 rounded-full bg-gray-900 px-3.5 py-1.5 text-[12.5px] font-bold text-white hover:bg-gray-800 disabled:opacity-50"
          >
            {scanning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Activity className="h-3.5 w-3.5" />}
            {scanning ? 'Scanning L2 books…' : 'Scan live markets'}
          </button>
        </div>

        <div className="mt-3 grid grid-cols-3 gap-2">
          <label className="text-[11.5px] text-stone-500">
            Bankroll ($)
            <input
              type="number"
              value={bankroll}
              onChange={e => setBankroll(e.target.value)}
              className="mt-1 w-full rounded-lg border border-stone-200 px-2.5 py-1.5 text-[12.5px] font-semibold text-gray-900 tabular-nums"
            />
          </label>
          <label className="text-[11.5px] text-stone-500">
            Max Event Cap (%)
            <input
              type="number"
              step="0.25"
              value={maxEventRiskPct}
              onChange={e => setMaxEventRiskPct(e.target.value)}
              className="mt-1 w-full rounded-lg border border-stone-200 px-2.5 py-1.5 text-[12.5px] font-semibold text-gray-900 tabular-nums"
            />
          </label>
          <label className="text-[11.5px] text-stone-500">
            Max Spread (¢)
            <input
              type="number"
              value={maxSpread}
              onChange={e => setMaxSpread(e.target.value)}
              className="mt-1 w-full rounded-lg border border-stone-200 px-2.5 py-1.5 text-[12.5px] font-semibold text-gray-900 tabular-nums"
            />
          </label>
        </div>

        {error && (
          <div className="mt-3 flex items-start gap-2 rounded-xl bg-red-50 border border-red-200/70 px-3 py-2 text-[12.5px] text-red-700">
            <AlertCircle className="h-4 w-4 mt-0.5 flex-shrink-0" />
            <span>{error}</span>
          </div>
        )}
        {statusMsg && (
          <div className="mt-3 flex items-center gap-2 rounded-xl bg-emerald-50 border border-emerald-200/70 px-3 py-2 text-[12.5px] text-emerald-800">
            <Check className="h-4 w-4 flex-shrink-0" />
            <span>{statusMsg}</span>
          </div>
        )}

        {scanData && (
          <div className="mt-3 pt-3 border-t border-stone-100">
            <div className="flex items-center justify-between text-[12px] text-stone-500 mb-2">
              <span>
                Checked <strong>{scanData.orderbooks_checked}</strong> L2 books across{' '}
                <strong>{scanData.total_open_non_sports_mentions}</strong> open non-sports contracts →{' '}
                <strong className="text-emerald-700">{scanData.actionable_count} BUY NO setups</strong> ({scanData.unique_events_actionable} events)
              </span>
            </div>
            {scanData.signals.length === 0 ? (
              <p className="text-[12.5px] text-stone-500 py-2">
                No qualifying setups met the spread, price-band, and high-hit-word veto filters right now.
              </p>
            ) : (
              <div className="divide-y divide-stone-100 rounded-xl border border-stone-100 overflow-hidden">
                {scanData.signals.slice(0, 15).map(sig => {
                  const isLogged = !!loggedTickers[sig.ticker];
                  return (
                    <div key={sig.ticker} className="p-3 flex flex-wrap items-center justify-between gap-2 bg-white hover:bg-stone-50/70">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10.5px] font-bold text-emerald-700">BUY NO</span>
                          <span className="text-[13px] font-bold text-gray-900">{sig.word_label}</span>
                          <span className="text-[11px] text-stone-400 font-mono">{sig.ticker}</span>
                          <span className="rounded-full bg-stone-100 px-2 py-0.5 text-[10.5px] font-medium text-stone-600">{sig.bucket}</span>
                        </div>
                        <div className="text-[11.5px] text-stone-500 mt-0.5 truncate" title={sig.title}>{sig.title}</div>
                        <div className="text-[11.5px] text-stone-600 mt-1 tabular-nums flex flex-wrap gap-x-3">
                          <span>NO ask <strong>{sig.no_ask_cents}¢</strong> (spread {sig.spread_cents}¢)</span>
                          <span>Model NO <strong>{(sig.blended_no_prob * 100).toFixed(1)}%</strong></span>
                          <span className="text-emerald-700 font-bold">Exp ROI +{sig.expected_net_roi_pct.toFixed(1)}%</span>
                          <span>Size <strong>{sig.suggested_contracts}c</strong> (${sig.suggested_risk_dollars.toFixed(0)}{sig.event_cap_applied ? ', ev-capped' : ''})</span>
                          {sig.hours_to_close != null && <span>{sig.hours_to_close}h left</span>}
                        </div>
                      </div>
                      <button
                        onClick={() => handleLogSignal(sig)}
                        disabled={isLogged || loggingTicker === sig.ticker}
                        className={`inline-flex items-center gap-1 rounded-full px-3 py-1.5 text-[12px] font-bold transition ${
                          isLogged
                            ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                            : 'bg-gray-900 text-white hover:bg-gray-800'
                        }`}
                      >
                        {loggingTicker === sig.ticker ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : isLogged ? (
                          <Check className="h-3.5 w-3.5" />
                        ) : (
                          <BookmarkPlus className="h-3.5 w-3.5" />
                        )}
                        {isLogged ? 'Tracked' : 'Track NO'}
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 3. Personal CLV Decay Monitor & Tracked Picks Ledger */}
      <div className={`${ui.card} p-4 sm:p-5 xl:col-span-5`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div className="text-[14px] font-bold text-gray-900">CLV Decay Monitor &amp; Tracked Picks</div>
            {ks && (
              <span className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-bold ${ksStyle.bg} ${ksStyle.text} ${ksStyle.border}`}>
                {ks.status === 'decay_alert' ? <ShieldAlert className="h-3 w-3" /> : <ShieldCheck className="h-3 w-3" />}
                {ks.label}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <button
              onClick={() => setShowManualForm(v => !v)}
              className="inline-flex items-center gap-1 rounded-full border border-stone-200 px-3 py-1.5 text-[12px] font-semibold text-stone-700 hover:bg-stone-50"
            >
              <Plus className="h-3.5 w-3.5" /> Log ticker
            </button>
            <button
              onClick={handleRefreshClv}
              disabled={refreshing}
              className="inline-flex items-center gap-1 rounded-full border border-stone-200 px-3 py-1.5 text-[12px] font-semibold text-stone-700 hover:bg-stone-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
              Refresh CLV &amp; Settle
            </button>
          </div>
        </div>

        {ks && (
          <p className="mt-1.5 text-[12px] text-stone-500">{ks.message}</p>
        )}

        {showManualForm && (
          <form onSubmit={handleManualLog} className="mt-3 p-3 rounded-xl bg-stone-50 border border-stone-200/70 grid grid-cols-2 sm:grid-cols-5 gap-2 items-end">
            <label className="text-[11px] text-stone-600 col-span-2 sm:col-span-2">
              Kalshi Ticker
              <input
                value={mTicker}
                onChange={e => setMTicker(e.target.value)}
                placeholder="KXFEDMENTION-26JAN29-TAR"
                className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[12px] font-mono"
                required
              />
            </label>
            <label className="text-[11px] text-stone-600">
              Word Label
              <input
                value={mWord}
                onChange={e => setMWord(e.target.value)}
                placeholder="Tariff"
                className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[12px]"
              />
            </label>
            <label className="text-[11px] text-stone-600">
              NO Ask (¢) / Qty
              <div className="mt-1 flex gap-1">
                <input
                  type="number"
                  value={mNoAsk}
                  onChange={e => setMNoAsk(e.target.value)}
                  className="w-1/2 rounded-lg border border-stone-200 bg-white px-2 py-1.5 text-[12px] tabular-nums"
                  min={1} max={99}
                />
                <input
                  type="number"
                  value={mContracts}
                  onChange={e => setMContracts(e.target.value)}
                  className="w-1/2 rounded-lg border border-stone-200 bg-white px-2 py-1.5 text-[12px] tabular-nums"
                  min={1}
                />
              </div>
            </label>
            <button
              type="submit"
              disabled={mSubmitting}
              className="rounded-lg bg-gray-900 px-3 py-1.5 text-[12px] font-bold text-white hover:bg-gray-800 disabled:opacity-50"
            >
              {mSubmitting ? 'Saving…' : 'Save NO'}
            </button>
          </form>
        )}

        {summary && (
          <div className="mt-3 grid grid-cols-2 sm:grid-cols-4 gap-2">
            <MetricTile label="Open Risk" value={`$${summary.open_risk_dollars.toFixed(0)}`} sub={`${summary.open_count} open · ${summary.open_event_exposure.length} events`} tone="neutral" />
            <MetricTile
              label="Realized P&L"
              value={`${summary.realized_pnl_dollars >= 0 ? '+' : ''}$${summary.realized_pnl_dollars.toFixed(2)}`}
              sub={summary.realized_roi_pct != null ? `${summary.realized_roi_pct >= 0 ? '+' : ''}${summary.realized_roi_pct.toFixed(1)}% ROI` : `${summary.settled_count} settled`}
              tone={summary.realized_pnl_dollars >= 0 ? 'emerald' : 'red'}
            />
            <MetricTile
              label="Settled Win Rate"
              value={summary.win_rate_pct != null ? `${summary.win_rate_pct.toFixed(1)}%` : '—'}
              sub={`${summary.settled_count} resolved picks`}
              tone="neutral"
            />
            <MetricTile
              label="Rolling 30-Pick CLV"
              value={summary.avg_clv_cents != null ? `${summary.avg_clv_cents >= 0 ? '+' : ''}${summary.avg_clv_cents.toFixed(1)}c` : '—'}
              sub={summary.positive_clv_pct != null ? `${summary.positive_clv_pct}% positive drift` : 'Refresh before close'}
              tone={(summary.avg_clv_cents ?? 0) >= 0.5 ? 'emerald' : 'muted'}
            />
          </div>
        )}

        {picksData && picksData.picks.length > 0 ? (
          <div className="mt-3 divide-y divide-stone-100 rounded-xl border border-stone-100 overflow-hidden">
            {picksData.picks.slice(0, 25).map(p => (
              <div key={p.id} className="px-3 py-2.5 flex items-center justify-between gap-2 bg-white">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className={`rounded px-1.5 py-0.5 text-[10.5px] font-bold uppercase ${
                      p.status === 'open'
                        ? 'bg-amber-50 text-amber-700'
                        : p.result === 'no'
                          ? 'bg-emerald-50 text-emerald-700'
                          : 'bg-red-50 text-red-700'
                    }`}>
                      {p.status === 'open' ? 'OPEN NO' : p.result === 'no' ? 'WON NO' : 'LOST'}
                    </span>
                    <span className="text-[13px] font-bold text-gray-900">{p.word_label}</span>
                    <span className="text-[11px] font-mono text-stone-400">{p.ticker}</span>
                  </div>
                  <div className="text-[11.5px] text-stone-500 mt-0.5 tabular-nums flex flex-wrap gap-x-3">
                    <span>Entry {p.entry_no_ask_cents}¢ × {p.contracts} (${p.risk_dollars.toFixed(0)})</span>
                    <span>Model {(p.model_no_prob * 100).toFixed(0)}%</span>
                    {p.clv_cents != null && (
                      <span className={p.clv_cents >= 0 ? 'text-emerald-700 font-semibold' : 'text-red-600 font-semibold'}>
                        CLV {p.clv_cents >= 0 ? '+' : ''}{p.clv_cents.toFixed(1)}¢
                      </span>
                    )}
                    {p.realized_pnl_dollars != null && (
                      <span className={p.realized_pnl_dollars >= 0 ? 'text-emerald-700 font-bold' : 'text-red-600 font-bold'}>
                        {p.realized_pnl_dollars >= 0 ? '+' : ''}${p.realized_pnl_dollars.toFixed(2)} ({p.realized_roi_pct?.toFixed(1)}%)
                      </span>
                    )}
                  </div>
                </div>
                <button
                  onClick={() => handleDeletePick(p)}
                  title="Remove tracked pick"
                  className="p-1.5 rounded-lg text-stone-400 hover:text-red-600 hover:bg-red-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            ))}
          </div>
        ) : (
          <p className="mt-3 text-[12.5px] text-stone-500">
            No tracked Kalshi Mentions picks yet. Run a live scan above or log any ticker to begin tracking live CLV drift and settlement P&amp;L.
          </p>
        )}
      </div>
      </div>
    </div>
  );
}

function MetricTile({
  label,
  value,
  sub,
  tone,
}: {
  label: string;
  value: string;
  sub: string;
  tone: 'emerald' | 'red' | 'neutral' | 'muted';
}) {
  const valueClass =
    tone === 'emerald'
      ? 'text-emerald-700'
      : tone === 'red'
        ? 'text-red-600'
        : tone === 'muted'
          ? 'text-stone-600'
          : 'text-gray-900';
  return (
    <div className="rounded-xl border border-stone-100 bg-stone-50/60 px-3 py-2.5">
      <div className="text-[11px] font-medium text-stone-500">{label}</div>
      <div className={`text-[16px] font-bold tabular-nums mt-0.5 ${valueClass}`}>{value}</div>
      <div className="text-[11px] text-stone-400 mt-0.5 truncate" title={sub}>{sub}</div>
    </div>
  );
}
