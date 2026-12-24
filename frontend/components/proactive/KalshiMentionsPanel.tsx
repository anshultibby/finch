'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertCircle,
  Award,
  BookmarkPlus,
  Check,
  ChevronDown,
  ChevronUp,
  Clock,
  ExternalLink,
  Filter,
  Loader2,
  Mic,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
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

type StrategyPreset = 'balanced' | 'high_alpha' | 'steady';

const PRESETS: Record<
  StrategyPreset,
  {
    label: string;
    tagline: string;
    minYes: number;
    maxYes: number;
    minRoi: number;
    badge: string;
  }
> = {
  balanced: {
    label: 'Balanced M1',
    tagline: 'YES 15–85¢ · Best balance of volume & alpha',
    minYes: 15,
    maxYes: 85,
    minRoi: 4.0,
    badge: '+29.6% OOS',
  },
  high_alpha: {
    label: 'High-Alpha',
    tagline: 'YES 35–85¢ · Biggest overpricing, higher swings',
    minYes: 35,
    maxYes: 85,
    minRoi: 6.0,
    badge: '~46% win · Big ROI',
  },
  steady: {
    label: 'Steady Grinder',
    tagline: 'YES 15–35¢ · Buy ~75¢ NO for smooth wins',
    minYes: 15,
    maxYes: 35,
    minRoi: 2.5,
    badge: '84% win rate',
  },
};

const KILL_SWITCH_THEME: Record<
  string,
  { bg: string; text: string; border: string; bar: string; dot: string }
> = {
  healthy: {
    bg: 'bg-emerald-50/80',
    text: 'text-emerald-800',
    border: 'border-emerald-200/80',
    bar: 'bg-emerald-500',
    dot: 'bg-emerald-500',
  },
  watch: {
    bg: 'bg-amber-50/80',
    text: 'text-amber-800',
    border: 'border-amber-200/80',
    bar: 'bg-amber-500',
    dot: 'bg-amber-500',
  },
  decay_alert: {
    bg: 'bg-red-50/80',
    text: 'text-red-800',
    border: 'border-red-200/80',
    bar: 'bg-red-500',
    dot: 'bg-red-500',
  },
  calibrating: {
    bg: 'bg-stone-50',
    text: 'text-stone-700',
    border: 'border-stone-200/80',
    bar: 'bg-stone-400',
    dot: 'bg-stone-400',
  },
};

function kalshiMarketUrl(series: string, eventTicker: string): string {
  const s = (series || eventTicker.split('-')[0] || '').toLowerCase();
  const ev = (eventTicker || '').toLowerCase();
  return `https://kalshi.com/markets/${encodeURIComponent(s)}/${encodeURIComponent(ev)}`;
}

function formatEventDate(closeTime: string | null | undefined, hrs: number | null | undefined): string {
  const rel =
    hrs == null
      ? ''
      : hrs < 24
        ? `${Math.max(1, Math.round(hrs))}h left`
        : `${Math.round(hrs / 24)}d left`;
  if (closeTime) {
    try {
      const d = new Date(closeTime);
      if (!Number.isNaN(d.getTime())) {
        const label = d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
        return rel ? `${label} · ${rel}` : label;
      }
    } catch { /* fallback below */ }
  }
  return rel || 'Upcoming';
}

interface EventGroup {
  event_ticker: string;
  series: string;
  bucket: string;
  title: string;
  close_time: string | null;
  hours_to_close: number | null;
  total_risk: number;
  max_roi: number;
  signals: KalshiMentionSignal[];
}

export default function KalshiMentionsPanel() {
  const { openChatWithPrompt } = useNavigation();
  const [overview, setOverview] = useState<KalshiMentionsOverviewResponse | null>(null);
  const [picksData, setPicksData] = useState<KalshiMentionPicksResponse | null>(null);
  const [scanData, setScanData] = useState<KalshiMentionsScanResponse | null>(null);

  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [loggingTicker, setLoggingTicker] = useState<string | null>(null);
  const [loggingEvent, setLoggingEvent] = useState<string | null>(null);
  const [loggedTickers, setLoggedTickers] = useState<Record<string, boolean>>({});

  // Controls & drawers
  const [preset, setPreset] = useState<StrategyPreset>('balanced');
  const [sortBy, setSortBy] = useState<'soonest' | 'roi'>('soonest');
  const [bankroll, setBankroll] = useState('10000');
  const [maxEventRiskPct, setMaxEventRiskPct] = useState('2.0');
  const [maxSpread, setMaxSpread] = useState('6');
  const [showSettings, setShowSettings] = useState(false);
  const [showAudit, setShowAudit] = useState(false);
  const [showSkipped, setShowSkipped] = useState(false);
  const [showManualForm, setShowManualForm] = useState(false);
  const [pickFilter, setPickFilter] = useState<'open' | 'settled' | 'all'>('open');

  const [error, setError] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  // Manual pick form
  const [mTicker, setMTicker] = useState('');
  const [mWord, setMWord] = useState('');
  const [mNoAsk, setMNoAsk] = useState('55');
  const [mContracts, setMContracts] = useState('100');
  const [mSubmitting, setMSubmitting] = useState(false);

  const runScan = useCallback(
    async (opts?: {
      presetOverride?: StrategyPreset;
      spreadOverride?: number;
      includeSkips?: boolean;
      forceRefresh?: boolean;
    }) => {
      const pKey = opts?.presetOverride ?? preset;
      const pCfg = PRESETS[pKey];
      const spr = opts?.spreadOverride ?? Math.max(1, Math.min(15, Number(maxSpread) || 6));
      setScanning(true);
      setError(null);
      try {
        const res = await kalshiMentionsApi.scan({
          bankroll_dollars: Math.max(100, Number(bankroll) || 10000),
          max_event_risk_pct: Math.max(0.25, Math.min(10, Number(maxEventRiskPct) || 2.0)),
          min_yes_cents: pCfg.minYes,
          max_yes_cents: pCfg.maxYes,
          max_spread_cents: spr,
          min_net_roi_pct: pCfg.minRoi,
          include_skips: opts?.includeSkips ?? true,
          refresh: opts?.forceRefresh ?? false,
        });
        setScanData(res);
      } catch (err: unknown) {
        const msg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
        setError(msg || 'Live Kalshi scan hit a temporary issue. Wait a few seconds and click Rescan.');
      } finally {
        setScanning(false);
      }
    },
    [preset, bankroll, maxEventRiskPct, maxSpread],
  );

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
      // Auto-scan immediately with Balanced preset (uses 5-min backend cache)
      const pCfg = PRESETS.balanced;
      setScanning(true);
      kalshiMentionsApi
        .scan({
          bankroll_dollars: 10000,
          max_event_risk_pct: 2.0,
          min_yes_cents: pCfg.minYes,
          max_yes_cents: pCfg.maxYes,
          max_spread_cents: 6,
          min_net_roi_pct: pCfg.minRoi,
          include_skips: true,
          refresh: false,
        })
        .then(res => setScanData(res))
        .catch(err => {
          const msg = err?.response?.data?.detail;
          if (msg) setError(msg);
        })
        .finally(() => setScanning(false));
    } catch {
      setError('Could not load Kalshi Mentions Tracker overview.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const handleSelectPreset = (next: StrategyPreset) => {
    setPreset(next);
    setStatusMsg(null);
    runScan({ presetOverride: next, forceRefresh: false });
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
      setStatusMsg(`Paper-tracked NO on "${sig.word_label}" @ ${sig.no_ask_cents}¢.`);
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(msg || `Could not log ${sig.ticker}.`);
    } finally {
      setLoggingTicker(null);
    }
  };

  const handleTrackWholeEvent = async (group: EventGroup) => {
    const untracked = group.signals.filter(s => !loggedTickers[s.ticker]);
    if (untracked.length === 0) return;
    setLoggingEvent(group.event_ticker);
    setError(null);
    let added = 0;
    try {
      for (const sig of untracked) {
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
          added += 1;
          setLoggedTickers(prev => ({ ...prev, [sig.ticker]: true }));
        } catch {
          // ignore already-open duplicates
        }
      }
      const updated = await kalshiMentionsApi.listPicks(100);
      setPicksData(updated);
      setStatusMsg(`Tracked ${added} word${added === 1 ? '' : 's'} for ${group.event_ticker} (event-capped at $${group.total_risk.toFixed(0)}).`);
    } finally {
      setLoggingEvent(null);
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
      setStatusMsg(`Logged manual NO pick on ${t} @ ${ask}¢ (${qty} contracts).`);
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
      setStatusMsg(`Updated CLV on ${res.updated ?? 0} open pick(s), settled ${res.settled ?? 0}.`);
    } catch (err: unknown) {
      const msg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(msg || 'Could not refresh live CLV from Kalshi right now.');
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
      setError('Could not remove pick.');
    }
  };

  // Group actionable signals by event_ticker (speech / earnings call)
  const eventGroups = useMemo<EventGroup[]>(() => {
    const signals = scanData?.signals || [];
    const byEvent = new Map<string, EventGroup>();
    for (const s of signals) {
      let g = byEvent.get(s.event_ticker);
      if (!g) {
        g = {
          event_ticker: s.event_ticker,
          series: s.series,
          bucket: s.bucket,
          title: s.title,
          close_time: s.close_time ?? null,
          hours_to_close: s.hours_to_close,
          total_risk: 0,
          max_roi: s.expected_net_roi_pct,
          signals: [],
        };
        byEvent.set(s.event_ticker, g);
      }
      g.signals.push(s);
      g.total_risk += s.suggested_risk_dollars || 0;
      g.max_roi = Math.max(g.max_roi, s.expected_net_roi_pct);
      if (s.hours_to_close != null && (g.hours_to_close == null || s.hours_to_close < g.hours_to_close)) {
        g.hours_to_close = s.hours_to_close;
        g.close_time = s.close_time ?? g.close_time;
      }
    }
    const groups = Array.from(byEvent.values());
    for (const g of groups) {
      g.signals.sort((a, b) => b.expected_net_roi_pct - a.expected_net_roi_pct);
    }
    if (sortBy === 'soonest') {
      return groups.sort((a, b) => {
        const ha = a.hours_to_close ?? Number.POSITIVE_INFINITY;
        const hb = b.hours_to_close ?? Number.POSITIVE_INFINITY;
        return ha !== hb ? ha - hb : b.max_roi - a.max_roi;
      });
    }
    return groups.sort((a, b) => b.max_roi - a.max_roi);
  }, [scanData, sortBy]);

  const filteredPicks = useMemo(() => {
    const all = picksData?.picks || [];
    if (pickFilter === 'all') return all;
    return all.filter(p => p.status === pickFilter);
  }, [picksData, pickFilter]);

  if (loading) {
    return (
      <div className={`${ui.card} p-6 flex items-center gap-3 text-[13.5px] text-stone-500`}>
        <Loader2 className="h-4 w-4 animate-spin text-amber-600" />
        Loading Kalshi Mentions Tracker (Model M1)…
      </div>
    );
  }

  if (!overview) return null;

  const h = overview.scorecard?.highlights;
  const summary = picksData?.summary;
  const ks = summary?.kill_switch;
  const ksTheme = KILL_SWITCH_THEME[ks?.status || 'calibrating'] || KILL_SWITCH_THEME.calibrating;
  const eventCapDollars = (Math.max(100, Number(bankroll) || 10000) * (Math.max(0.25, Number(maxEventRiskPct) || 2.0) / 100));

  return (
    <div className="space-y-4">
      {/* 1. Editorial Model Header */}
      <div className={`${ui.card} border-t-[3px] border-t-amber-600/80 p-5`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-start gap-3.5 min-w-0">
            <span className="inline-flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-xl bg-amber-50 text-amber-700 border border-amber-200/80">
              <Mic className="h-5 w-5" />
            </span>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-[18px] font-bold text-stone-950 tracking-tight">Kalshi Mentions · Model M1</h2>
                {h && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 border border-emerald-200/80 px-2.5 py-0.5 text-[11.5px] font-bold text-emerald-800">
                    +{h.oos_net_roi_pct.toFixed(1)}% OOS · Sharpe {h.oos_sharpe.toFixed(2)}
                  </span>
                )}
              </div>
              <p className="text-[13px] text-stone-500 mt-1 max-w-2xl">
                Finds overpriced pre-event <strong className="text-stone-800">YES</strong> buzzwords in speeches, interviews &amp; earnings calls so you can <strong className="text-emerald-800">Buy NO</strong> with event-capped sizing.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              onClick={() => setShowAudit(v => !v)}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-stone-200 bg-[#f8f7f4] px-3 py-2 text-[12.5px] font-semibold text-stone-700 hover:bg-stone-100 transition-colors"
            >
              <Award className="h-3.5 w-3.5 text-amber-600" />
              {showAudit ? 'Hide audit' : 'Model proof'}
              {showAudit ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
            </button>
            <button
              onClick={() =>
                openChatWithPrompt(
                  'Scan live Kalshi non-sports Mentions markets with Model M1, explain the top 2–3 upcoming events and which words look best to Buy NO (and which to avoid), and check my current CLV status.',
                  'Kalshi Mentions brief',
                )
              }
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl bg-stone-900 px-3.5 py-2 text-[12.5px] font-semibold text-white hover:bg-stone-800 shadow-sm transition-colors"
            >
              <Sparkles className="h-3.5 w-3.5 text-emerald-400" /> Ask Finch
            </button>
          </div>
        </div>

        {/* Clean Warm-Tinted KPI Strip */}
        {h && (
          <div className="mt-4 grid grid-cols-2 md:grid-cols-4 gap-2.5">
            <div className={ui.kpiTile}>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">OOS Net ROI</div>
              <div className="mt-1 text-[21px] font-bold tabular-nums text-emerald-700">+{h.oos_net_roi_pct.toFixed(1)}%</div>
              <div className="text-[11px] text-stone-500">+{h.oos_plus_1c_roi_pct.toFixed(1)}% w/ +1¢ slip · {h.oos_events} events</div>
            </div>
            <div className={ui.kpiTile}>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">Sharpe / Event t</div>
              <div className="mt-1 text-[21px] font-bold tabular-nums text-stone-950">{h.oos_sharpe.toFixed(2)} <span className="text-stone-400 text-[15px]">/ +{h.oos_event_t_stat.toFixed(2)}</span></div>
              <div className="text-[11px] text-stone-500">Win {h.oos_win_rate_pct.toFixed(1)}% vs {h.oos_avg_no_ask_cents.toFixed(0)}¢ NO ask</div>
            </div>
            <div className={ui.kpiTile}>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">Pre-Close CLV</div>
              <div className="mt-1 text-[21px] font-bold tabular-nums text-emerald-700">+{h.oos_avg_clv_drift_cents.toFixed(1)}¢</div>
              <div className="text-[11px] text-stone-500">Vol≥5k liquid: +{h.oos_liquid_5k_roi_pct.toFixed(1)}% ROI</div>
            </div>
            <div className={ui.kpiTile}>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">Auto-Exclusions</div>
              <div className="mt-1 text-[18px] font-bold text-stone-800">Sports · SAY · Fed</div>
              <div className="text-[11px] text-stone-500">Sports control: {h.sports_control_roi_pct >= 0 ? '+' : ''}{h.sports_control_roi_pct.toFixed(1)}% ROI</div>
            </div>
          </div>
        )}

        {/* Collapsible Audited Walk-Forward Proof */}
        {showAudit && h && (
          <div className="mt-4 pt-4 border-t border-stone-200/80 space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
              <div className="rounded-xl bg-[#f8f7f4] border border-stone-200/80 p-3.5">
                <div className="text-[11px] font-bold uppercase tracking-wider text-stone-500 mb-2">Walk-Forward ROI by Speaker Category</div>
                <div className="space-y-1.5">
                  {(overview.scorecard?.buckets || []).map(b => (
                    <div key={b.label} className="flex items-center justify-between text-[12.5px]">
                      <span className="text-stone-700 font-medium">{b.label} <span className="text-stone-400">({b.events} ev)</span></span>
                      <span className={`font-bold tabular-nums ${b.net_roi_pct >= 0 ? 'text-emerald-700' : 'text-rose-600'}`}>
                        {b.net_roi_pct >= 0 ? '+' : ''}{b.net_roi_pct.toFixed(1)}% · CLV {b.avg_clv_drift_cents >= 0 ? '+' : ''}{b.avg_clv_drift_cents.toFixed(1)}¢
                      </span>
                    </div>
                  ))}
                </div>
              </div>
              <div className="rounded-xl bg-[#f8f7f4] border border-stone-200/80 p-3.5">
                <div className="text-[11px] font-bold uppercase tracking-wider text-stone-500 mb-2">Empirical Calibration (≥12h Pre-Event)</div>
                <div className="space-y-1.5">
                  {(overview.scorecard?.calibration || []).map(c => (
                    <div key={c.yes_band} className="flex items-center justify-between text-[12.5px]">
                      <span className="text-stone-700 font-medium">YES {c.yes_band}¢ <span className="text-stone-400">(n={c.n_markets})</span></span>
                      <span className="tabular-nums text-stone-600">
                        actual {c.actual_yes_pct.toFixed(1)}% → <strong className="text-emerald-700">+{c.no_edge_pp.toFixed(1)}pp NO</strong>
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Main 2-Column Workspace: Opportunities (Left 7 cols) + Live CLV Paper Tracker (Right 5 cols) */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
        {/* LEFT COLUMN: Actionable Opportunities Grouped by Event */}
        <div className="xl:col-span-7 space-y-3">
          {/* Strategy Mode & Controls Card */}
          <div className={`${ui.card} p-4`}>
            <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
              <div>
                <h3 className="text-[14.5px] font-bold text-stone-900">Live Pre-Event Opportunities</h3>
                <p className="text-[12px] text-stone-500">
                  {scanning
                    ? 'Scanning Kalshi non-sports Mentions order books…'
                    : scanData
                      ? `${scanData.actionable_count} BUY NO setup${scanData.actionable_count === 1 ? '' : 's'} across ${eventGroups.length} upcoming event${eventGroups.length === 1 ? '' : 's'} (${scanData.total_open_non_sports_mentions} live markets checked)`
                      : 'Ready to scan open Kalshi Mentions'}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <div className="inline-flex rounded-xl border border-stone-200 bg-[#f5f4f0] p-0.5 text-[11.5px] font-semibold">
                  <button
                    type="button"
                    onClick={() => setSortBy('soonest')}
                    className={`rounded-lg px-2.5 py-1 transition ${
                      sortBy === 'soonest'
                        ? 'bg-white text-stone-950 shadow-sm'
                        : 'text-stone-500 hover:text-stone-800'
                    }`}
                  >
                    Soonest
                  </button>
                  <button
                    type="button"
                    onClick={() => setSortBy('roi')}
                    className={`rounded-lg px-2.5 py-1 transition ${
                      sortBy === 'roi'
                        ? 'bg-white text-stone-950 shadow-sm'
                        : 'text-stone-500 hover:text-stone-800'
                    }`}
                  >
                    Highest ROI
                  </button>
                </div>
                <button
                  onClick={() => setShowSettings(v => !v)}
                  className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-[12px] font-semibold transition ${
                    showSettings
                      ? 'border-stone-900 bg-stone-900 text-white'
                      : 'border-stone-200 bg-white text-stone-700 hover:bg-stone-50'
                  }`}
                >
                  <SlidersHorizontal className="h-3.5 w-3.5" /> Sizing
                </button>
                <button
                  onClick={() => runScan({ forceRefresh: true })}
                  disabled={scanning}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3.5 py-1.5 text-[12px] font-bold text-white hover:bg-stone-800 disabled:opacity-50"
                >
                  {scanning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                  {scanning ? 'Scanning…' : 'Rescan'}
                </button>
              </div>
            </div>

            {/* 3 One-Click Strategy Playbook Pills */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
              {(['balanced', 'high_alpha', 'steady'] as StrategyPreset[]).map(key => {
                const cfg = PRESETS[key];
                const active = preset === key;
                return (
                  <button
                    key={key}
                    onClick={() => handleSelectPreset(key)}
                    disabled={scanning}
                    className={`text-left rounded-xl border p-2.5 transition ${
                      active
                        ? 'border-stone-900 bg-stone-900 text-white shadow-xs'
                        : 'border-stone-200/80 bg-stone-50/60 text-stone-800 hover:bg-white hover:border-stone-300'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-[12.5px] font-bold">{cfg.label}</span>
                      <span
                        className={`rounded-full px-1.5 py-0.5 text-[10px] font-bold ${
                          active ? 'bg-white/15 text-emerald-300' : 'bg-emerald-50 text-emerald-700'
                        }`}
                      >
                        {cfg.badge}
                      </span>
                    </div>
                    <div className={`text-[11px] mt-0.5 ${active ? 'text-stone-300' : 'text-stone-500'}`}>
                      {cfg.tagline}
                    </div>
                  </button>
                );
              })}
            </div>

            {/* Collapsible Sizing & Spread Controls */}
            {showSettings && (
              <div className="mt-3 pt-3 border-t border-stone-100 grid grid-cols-3 gap-2.5 items-end">
                <label className="text-[11.5px] font-medium text-stone-600">
                  Bankroll ($)
                  <input
                    type="number"
                    value={bankroll}
                    onChange={e => setBankroll(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[12.5px] font-semibold text-stone-900 tabular-nums"
                  />
                </label>
                <label className="text-[11.5px] font-medium text-stone-600">
                  Max per Speech (%)
                  <input
                    type="number"
                    step="0.25"
                    value={maxEventRiskPct}
                    onChange={e => setMaxEventRiskPct(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[12.5px] font-semibold text-stone-900 tabular-nums"
                  />
                </label>
                <label className="text-[11.5px] font-medium text-stone-600">
                  Max Spread (¢)
                  <input
                    type="number"
                    value={maxSpread}
                    onChange={e => setMaxSpread(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[12.5px] font-semibold text-stone-900 tabular-nums"
                  />
                </label>
              </div>
            )}

            {error && (
              <div className="mt-3 flex items-start gap-2 rounded-xl bg-red-50 border border-red-200/80 px-3 py-2 text-[12.5px] text-red-700">
                <AlertCircle className="h-4 w-4 mt-0.5 flex-shrink-0" />
                <span>{error}</span>
              </div>
            )}
            {statusMsg && (
              <div className="mt-3 flex items-center gap-2 rounded-xl bg-emerald-50 border border-emerald-200/80 px-3 py-2 text-[12.5px] text-emerald-800">
                <Check className="h-4 w-4 flex-shrink-0" />
                <span>{statusMsg}</span>
              </div>
            )}
          </div>

          {/* Loading Skeleton */}
          {scanning && !scanData && (
            <div className={`${ui.card} p-8 flex flex-col items-center justify-center text-center gap-2`}>
              <Loader2 className="h-5 w-5 animate-spin text-amber-600" />
              <div className="text-[13.5px] font-semibold text-stone-800">Scanning live Kalshi Mentions order books…</div>
              <div className="text-[12px] text-stone-500">Filtering out 3h sports broadcasts, multi-week *SAY* contracts, wide spreads &amp; high-hit words.</div>
            </div>
          )}

          {/* Event-Grouped Signal Cards */}
          {scanData && eventGroups.length > 0 && (
            <div className="space-y-3">
              {eventGroups.map(group => {
                const allTracked = group.signals.every(s => loggedTickers[s.ticker]);
                const pctUsed = Math.min(100, Math.round((group.total_risk / Math.max(1, eventCapDollars)) * 100));
                return (
                  <div key={group.event_ticker} className={`${ui.card} overflow-hidden`}>
                    {/* Event Header */}
                    <div className="px-4 py-3 bg-stone-50/80 border-b border-stone-100 flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="rounded-full bg-white border border-stone-200 px-2 py-0.5 text-[10.5px] font-bold text-stone-700">
                            {group.bucket}
                          </span>
                          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-stone-600">
                            <Clock className="h-3 w-3 text-amber-600" /> {formatEventDate(group.close_time, group.hours_to_close)}
                          </span>
                          <span className="text-[11px] font-mono text-stone-400">{group.event_ticker}</span>
                        </div>
                        <div className="text-[13.5px] font-bold text-stone-900 mt-1 line-clamp-1" title={group.title}>
                          {group.title}
                        </div>
                      </div>

                      <div className="flex items-center gap-2">
                        <a
                          href={kalshiMarketUrl(group.series, group.event_ticker)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[11.5px] font-semibold text-stone-700 hover:bg-stone-100"
                        >
                          Kalshi <ExternalLink className="h-3 w-3" />
                        </a>
                        {group.signals.length > 1 && (
                          <button
                            onClick={() => handleTrackWholeEvent(group)}
                            disabled={allTracked || loggingEvent === group.event_ticker}
                            className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11.5px] font-bold transition ${
                              allTracked
                                ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                : 'bg-stone-900 text-white hover:bg-stone-800'
                            }`}
                          >
                            {loggingEvent === group.event_ticker ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : allTracked ? (
                              <Check className="h-3 w-3" />
                            ) : (
                              <BookmarkPlus className="h-3 w-3" />
                            )}
                            {allTracked ? 'All tracked' : `Track all (${group.signals.length})`}
                          </button>
                        )}
                      </div>
                    </div>

                    {/* Event Risk Cap Progress Strip */}
                    <div className="px-4 py-1.5 bg-white border-b border-stone-100 flex items-center justify-between gap-3 text-[11px] text-stone-500">
                      <span>
                        Correlated speech budget: <strong className="text-stone-800 tabular-nums">${group.total_risk.toFixed(0)}</strong> / ${eventCapDollars.toFixed(0)} cap ({group.signals.length} word{group.signals.length === 1 ? '' : 's'})
                      </span>
                      <div className="w-24 h-1.5 rounded-full bg-stone-100 overflow-hidden">
                        <div className="h-full rounded-full bg-amber-500" style={{ width: `${pctUsed}%` }} />
                      </div>
                    </div>

                    {/* Individual Word Rows */}
                    <div className="divide-y divide-stone-100">
                      {group.signals.map(sig => {
                        const isLogged = !!loggedTickers[sig.ticker];
                        const mktYesPct = Math.round((1 - sig.market_no_prob) * 100);
                        const modelYesPct = Math.round((1 - sig.blended_no_prob) * 100);
                        const netEdgePp = Math.max(0, mktYesPct - modelYesPct);
                        return (
                          <div key={sig.ticker} className="px-4 py-3 flex flex-wrap items-center justify-between gap-3 bg-white hover:bg-stone-50/60 transition-colors">
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="rounded-md bg-emerald-600 px-1.5 py-0.5 text-[10.5px] font-bold text-white tracking-wide">
                                  BUY NO
                                </span>
                                <span className="text-[14px] font-bold text-stone-900">&ldquo;{sig.word_label}&rdquo;</span>
                                <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-bold text-emerald-700 tabular-nums">
                                  +{sig.expected_net_roi_pct.toFixed(1)}% est. ROI
                                </span>
                              </div>

                              {/* Plain-English Payoff & Visual Market vs Model Edge Bar */}
                              <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-stone-600 tabular-nums">
                                <span>
                                  Pay <strong className="text-stone-900">{sig.no_ask_cents}¢</strong> → Win <strong>$1</strong>
                                  <span className="text-stone-400"> (spread {sig.spread_cents}¢ · fee {sig.fee_cents.toFixed(1)}¢)</span>
                                </span>
                                <span>
                                  Size <strong className="text-stone-900">{sig.suggested_contracts}</strong> contracts (${sig.suggested_risk_dollars.toFixed(0)})
                                </span>
                              </div>

                              {/* Visual Probability Bar */}
                              <div className="mt-2 flex items-center gap-2.5 text-[11px] text-stone-500">
                                <span className="tabular-nums whitespace-nowrap">
                                  Market <strong className="text-stone-700">{mktYesPct}% YES</strong> → Model <strong className="text-emerald-700">{modelYesPct}% YES</strong>
                                  <span className="text-emerald-700 font-semibold"> (+{netEdgePp}pp NO edge)</span>
                                </span>
                                <div className="hidden sm:block flex-1 max-w-[140px] h-1.5 rounded-full bg-stone-100 relative overflow-hidden">
                                  <div className="absolute inset-y-0 left-0 bg-stone-300 rounded-full" style={{ width: `${mktYesPct}%` }} />
                                  <div className="absolute inset-y-0 left-0 bg-emerald-500 rounded-full" style={{ width: `${modelYesPct}%` }} />
                                </div>
                              </div>
                            </div>

                            <button
                              onClick={() => handleLogSignal(sig)}
                              disabled={isLogged || loggingTicker === sig.ticker}
                              className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-[12px] font-bold transition ${
                                isLogged
                                  ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                  : 'bg-stone-900 text-white hover:bg-stone-800'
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
                  </div>
                );
              })}
            </div>
          )}

          {/* Friendly Actionable Empty State */}
          {scanData && !scanning && eventGroups.length === 0 && (
            <div className={`${ui.card} p-6 text-center space-y-2.5`}>
              <div className="inline-flex h-10 w-10 items-center justify-center rounded-full bg-stone-100 text-stone-500 mx-auto">
                <Activity className="h-5 w-5" />
              </div>
              <div className="text-[14.5px] font-bold text-stone-900">
                No clean BUY NO setups pass the guardrails right now
              </div>
              <p className="text-[12.5px] text-stone-500 max-w-md mx-auto leading-relaxed">
                Checked <strong>{scanData.total_open_non_sports_mentions}</strong> open non-sports Mentions. Sitting out when spreads are wide or words are fairly priced is how the edge stays positive.
              </p>
              <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                {Number(maxSpread) < 6 && (
                  <button
                    onClick={() => {
                      setMaxSpread('6');
                      runScan({ spreadOverride: 6, forceRefresh: true });
                    }}
                    className="rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-stone-700 hover:bg-stone-50"
                  >
                    Try max spread 6¢
                  </button>
                )}
                {preset !== 'balanced' && (
                  <button
                    onClick={() => handleSelectPreset('balanced')}
                    className="rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-stone-700 hover:bg-stone-50"
                  >
                    Switch to Balanced M1
                  </button>
                )}
                {(scanData.skipped?.length || 0) > 0 && (
                  <button
                    onClick={() => setShowSkipped(true)}
                    className="rounded-xl bg-stone-900 px-3 py-1.5 text-[12px] font-bold text-white hover:bg-stone-800"
                  >
                    Inspect {scanData.skipped.length} filtered markets
                  </button>
                )}
              </div>
            </div>
          )}

          {/* Transparency Drawer: Filtered / Vetoed Markets */}
          {scanData && (scanData.skipped?.length || 0) > 0 && (
            <div className={`${ui.card} overflow-hidden`}>
              <button
                onClick={() => setShowSkipped(v => !v)}
                className="w-full px-4 py-3 flex items-center justify-between text-left hover:bg-stone-50/70 transition-colors"
              >
                <span className="inline-flex items-center gap-2 text-[12.5px] font-semibold text-stone-600">
                  <Filter className="h-3.5 w-3.5 text-stone-400" />
                  Guardrails filtered out <strong>{scanData.skipped.length}</strong> contracts (high-hit words, wide spreads, price band)
                </span>
                {showSkipped ? <ChevronUp className="h-4 w-4 text-stone-400" /> : <ChevronDown className="h-4 w-4 text-stone-400" />}
              </button>
              {showSkipped && (
                <div className="divide-y divide-stone-100 border-t border-stone-100 max-h-72 overflow-y-auto">
                  {scanData.skipped.slice(0, 25).map(s => (
                    <div key={s.ticker} className="px-4 py-2 flex items-center justify-between gap-2 text-[12px] bg-white">
                      <div className="min-w-0">
                        <span className="font-semibold text-stone-800">&ldquo;{s.word_label}&rdquo;</span>
                        <span className="ml-1.5 font-mono text-[10.5px] text-stone-400">{s.ticker}</span>
                        <div className="text-[11px] text-stone-500">{s.skip_reason || s.signal}</div>
                      </div>
                      <span className="text-[11px] tabular-nums text-stone-400 whitespace-nowrap">
                        NO {s.no_ask_cents}¢ · spr {s.spread_cents}¢
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        {/* RIGHT COLUMN: Sticky Edge Health Meter & Paper-Trading Ledger */}
        <div className="xl:col-span-5 space-y-3 xl:sticky xl:top-16">
          {/* Edge Health / CLV Kill-Switch Card */}
          <div className={`${ui.card} p-4`}>
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                {ks?.status === 'decay_alert' ? (
                  <ShieldAlert className="h-4 w-4 text-red-600" />
                ) : (
                  <ShieldCheck className="h-4 w-4 text-emerald-600" />
                )}
                <h3 className="text-[14.5px] font-bold text-stone-900">Edge Health &amp; CLV Tracker</h3>
              </div>
              <button
                onClick={handleRefreshClv}
                disabled={refreshing}
                className="inline-flex items-center gap-1 rounded-xl border border-stone-200 bg-white px-2.5 py-1.5 text-[11.5px] font-semibold text-stone-700 hover:bg-stone-50 disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${refreshing ? 'animate-spin' : ''}`} />
                {refreshing ? 'Updating…' : 'Refresh CLV'}
              </button>
            </div>

            {/* Visual Kill-Switch Banner */}
            {ks && (
              <div className={`mt-3 rounded-xl border p-3 ${ksTheme.bg} ${ksTheme.border}`}>
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className={`h-2 w-2 rounded-full ${ksTheme.dot}`} />
                    <span className={`text-[12.5px] font-bold ${ksTheme.text}`}>{ks.label}</span>
                  </div>
                  {summary && ks.status === 'calibrating' && (
                    <span className="text-[11px] font-semibold text-stone-500 tabular-nums">
                      {summary.rolling_clv_count}/10 picks
                    </span>
                  )}
                </div>
                <p className="text-[11.5px] text-stone-600 mt-1 leading-relaxed">{ks.message}</p>
                {summary && ks.status === 'calibrating' && (
                  <div className="mt-2 h-1.5 rounded-full bg-stone-200/80 overflow-hidden">
                    <div
                      className="h-full rounded-full bg-amber-500 transition-all"
                      style={{ width: `${Math.min(100, (summary.rolling_clv_count / 10) * 100)}%` }}
                    />
                  </div>
                )}
              </div>
            )}

            {/* 2x2 Summary Metrics */}
            {summary && (
              <div className="mt-3 grid grid-cols-2 gap-2">
                <StatChip
                  label="Open Paper Risk"
                  value={`$${summary.open_risk_dollars.toFixed(0)}`}
                  sub={`${summary.open_count} open · ${summary.open_event_exposure.length} events`}
                  tone="neutral"
                />
                <StatChip
                  label="Realized P&L"
                  value={`${summary.realized_pnl_dollars >= 0 ? '+' : ''}$${summary.realized_pnl_dollars.toFixed(2)}`}
                  sub={summary.realized_roi_pct != null ? `${summary.realized_roi_pct >= 0 ? '+' : ''}${summary.realized_roi_pct.toFixed(1)}% ROI` : `${summary.settled_count} settled`}
                  tone={summary.realized_pnl_dollars >= 0 ? 'emerald' : 'red'}
                />
                <StatChip
                  label="Settled Win Rate"
                  value={summary.win_rate_pct != null ? `${summary.win_rate_pct.toFixed(1)}%` : '—'}
                  sub={`${summary.settled_count} resolved`}
                  tone="neutral"
                />
                <StatChip
                  label="Rolling 30-Pick CLV"
                  value={summary.avg_clv_cents != null ? `${summary.avg_clv_cents >= 0 ? '+' : ''}${summary.avg_clv_cents.toFixed(1)}¢` : '—'}
                  sub={summary.positive_clv_pct != null ? `${summary.positive_clv_pct}% positive drift` : 'Refresh ~1h pre-close'}
                  tone={(summary.avg_clv_cents ?? 0) >= 0.5 ? 'emerald' : 'muted'}
                />
              </div>
            )}

            {/* Open Event Concentration Pills */}
            {summary && summary.open_event_exposure.length > 0 && (
              <div className="mt-3 pt-3 border-t border-stone-100">
                <div className="text-[11px] font-bold uppercase tracking-wider text-stone-400 mb-1.5">
                  Open Risk by Speech
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {summary.open_event_exposure.map(ev => (
                    <span
                      key={ev.event_ticker}
                      className="inline-flex items-center gap-1 rounded-lg bg-stone-50 border border-stone-200/80 px-2 py-1 text-[11px] text-stone-700 tabular-nums"
                    >
                      <span className="font-mono font-semibold">{ev.event_ticker}</span>
                      <span className="text-stone-400">·</span>
                      <strong>${ev.risk_dollars.toFixed(0)}</strong>
                      <span className="text-stone-400">({ev.word_count}w)</span>
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Tracked Picks Ledger */}
          <div className={`${ui.card} p-4`}>
            <div className="flex items-center justify-between gap-2 mb-2.5">
              <div className="inline-flex rounded-lg bg-stone-100 p-0.5 text-[11.5px] font-semibold">
                {(['open', 'settled', 'all'] as const).map(f => (
                  <button
                    key={f}
                    onClick={() => setPickFilter(f)}
                    className={`rounded-md px-2.5 py-1 capitalize transition ${
                      pickFilter === f ? 'bg-white text-stone-900 shadow-2xs' : 'text-stone-500 hover:text-stone-800'
                    }`}
                  >
                    {f}
                  </button>
                ))}
              </div>
              <button
                onClick={() => setShowManualForm(v => !v)}
                className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11.5px] font-semibold text-stone-700 hover:bg-stone-50"
              >
                <Plus className="h-3 w-3" /> Log ticker
              </button>
            </div>

            {showManualForm && (
              <form onSubmit={handleManualLog} className="mb-3 p-3 rounded-xl bg-stone-50 border border-stone-200/80 space-y-2">
                <div className="grid grid-cols-2 gap-2">
                  <input
                    value={mTicker}
                    onChange={e => setMTicker(e.target.value)}
                    placeholder="KXTRUMPMENTION-26DEC-TAR"
                    className="col-span-2 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[12px] font-mono"
                    required
                  />
                  <input
                    value={mWord}
                    onChange={e => setMWord(e.target.value)}
                    placeholder="Word (e.g. Tariff)"
                    className="rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[12px]"
                  />
                  <div className="flex gap-1">
                    <input
                      type="number"
                      value={mNoAsk}
                      onChange={e => setMNoAsk(e.target.value)}
                      placeholder="NO ¢"
                      className="w-1/2 rounded-lg border border-stone-200 bg-white px-2 py-1.5 text-[12px] tabular-nums"
                      min={1} max={99}
                    />
                    <input
                      type="number"
                      value={mContracts}
                      onChange={e => setMContracts(e.target.value)}
                      placeholder="Qty"
                      className="w-1/2 rounded-lg border border-stone-200 bg-white px-2 py-1.5 text-[12px] tabular-nums"
                      min={1}
                    />
                  </div>
                </div>
                <button
                  type="submit"
                  disabled={mSubmitting}
                  className="w-full rounded-lg bg-stone-900 py-1.5 text-[12px] font-bold text-white hover:bg-stone-800 disabled:opacity-50"
                >
                  {mSubmitting ? 'Saving…' : 'Save Manual NO Pick'}
                </button>
              </form>
            )}

            {filteredPicks.length > 0 ? (
              <div className="divide-y divide-stone-100 -mx-4 border-t border-stone-100 max-h-[420px] overflow-y-auto">
                {filteredPicks.slice(0, 30).map(p => (
                  <div key={p.id} className="px-4 py-2.5 flex items-center justify-between gap-2 bg-white hover:bg-stone-50/50">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                            p.status === 'open'
                              ? 'bg-amber-50 text-amber-700'
                              : p.result === 'no'
                                ? 'bg-emerald-50 text-emerald-700'
                                : 'bg-red-50 text-red-700'
                          }`}
                        >
                          {p.status === 'open' ? 'OPEN' : p.result === 'no' ? 'WON' : 'LOST'}
                        </span>
                        <span className="text-[13px] font-bold text-stone-900 truncate">&ldquo;{p.word_label}&rdquo;</span>
                        {p.clv_cents != null && (
                          <span
                            className={`rounded-full px-1.5 py-0.5 text-[10.5px] font-bold tabular-nums ${
                              p.clv_cents >= 0 ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-600'
                            }`}
                          >
                            {p.clv_cents >= 0 ? '+' : ''}{p.clv_cents.toFixed(1)}¢ CLV
                          </span>
                        )}
                      </div>
                      <div className="text-[11px] text-stone-500 mt-0.5 tabular-nums flex flex-wrap gap-x-2">
                        <span className="font-mono text-stone-400">{p.ticker}</span>
                        <span>{p.entry_no_ask_cents}¢ × {p.contracts} (${p.risk_dollars.toFixed(0)})</span>
                        {p.realized_pnl_dollars != null && (
                          <strong className={p.realized_pnl_dollars >= 0 ? 'text-emerald-700' : 'text-red-600'}>
                            {p.realized_pnl_dollars >= 0 ? '+' : ''}${p.realized_pnl_dollars.toFixed(2)}
                          </strong>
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
              <div className="py-5 text-center text-[12.5px] text-stone-500">
                {pickFilter === 'open'
                  ? 'No open tracked picks yet. Click Track NO on any setup on the left to start paper-tracking with $0 risk.'
                  : 'No picks in this view yet.'}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function StatChip({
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
          : 'text-stone-900';
  return (
    <div className="rounded-xl border border-stone-100 bg-stone-50/70 px-3 py-2.5">
      <div className="text-[11px] font-medium text-stone-500">{label}</div>
      <div className={`text-[16px] font-bold tabular-nums mt-0.5 ${valueClass}`}>{value}</div>
      <div className="text-[10.5px] text-stone-400 mt-0.5 truncate" title={sub}>{sub}</div>
    </div>
  );
}
