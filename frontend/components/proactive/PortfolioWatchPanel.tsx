'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Clock, Pause, Play, Plus, Trash2, ArrowUp, Loader2, ExternalLink, Download,
  Feather, Briefcase, CalendarDays, Bell, Zap, Link2, ChevronRight, Sparkles,
} from 'lucide-react';
import { SnapTradeReact } from 'snaptrade-react';
import { useAuth } from '@/contexts/AuthContext';
import { useNavigation, type PortfolioTab } from '@/contexts/NavigationContext';
import {
  watchlistApi, marketApi, jobsApi, accountApi, thesesApi, snaptradeApi,
  THESIS_STATUS_META, type ScheduledJob, type UserPreferences, type Thesis,
} from '@/lib/api';
import type { PortfolioResponse, Brokerage } from '@/lib/types';
import { usePendingTrades } from '@/hooks/usePendingTrades';
import PageHeader from '@/components/ui/PageHeader';
import TickerLogo from '@/components/ui/TickerLogo';
import ThesisModal from '@/components/insights/ThesisModal';
import WatchlistImportModal from '@/components/home/WatchlistImportModal';
import CalendarPanel from './CalendarPanel';
import TraderPanel from './TraderPanel';
import JobsPanel from '@/components/JobsPanel';
import { CHECK_TEMPLATES, cadenceLabel, nextRunAt, shortWhen, fmtUsd, fmtPct, ui } from './shared';
import { PORTFOLIO_REVIEW_PROMPT } from '@/lib/aiPrompts';

type Stock = { symbol: string; name?: string; price?: number; change_pct?: number };

const TOGGLED_SYSTEM_JOBS = new Set(['morning_brief', 'heartbeat', 'heartbeat_trigger']);

const TABS: { key: PortfolioTab; label: string; icon: React.ElementType }[] = [
  { key: 'book', label: 'Book & Theses', icon: Briefcase },
  { key: 'earnings', label: 'Earnings', icon: CalendarDays },
  { key: 'checks', label: 'Checks & Briefs', icon: Bell },
  { key: 'trading', label: 'Trading', icon: Zap },
];

export default function PortfolioWatchPanel({ initialTab = 'book' }: { initialTab?: PortfolioTab }) {
  const { user } = useAuth();
  const { openStock, openChatWithPrompt, loadChat } = useNavigation();
  const { trades: pendingTrades } = usePendingTrades(!!user);

  const [tab, setTab] = useState<PortfolioTab>(initialTab);
  useEffect(() => { setTab(initialTab); }, [initialTab]);

  // Book + Watchlist + Theses state
  const [portfolio, setPortfolio] = useState<PortfolioResponse | null>(null);
  const [hasBrokerage, setHasBrokerage] = useState<boolean | null>(null);
  const [stocks, setStocks] = useState<Stock[]>([]);
  const [theses, setTheses] = useState<Thesis[]>([]);
  const [owned, setOwned] = useState<string[]>([]);
  const [addSymbol, setAddSymbol] = useState('');
  const [showImport, setShowImport] = useState(false);
  const [thesisTarget, setThesisTarget] = useState<{ symbol?: string; held?: boolean; existing?: Thesis | null } | null>(null);

  const handleThesisSaved = useCallback((saved: Thesis) => {
    setTheses(prev => {
      const sym = saved.symbol.toUpperCase();
      const idx = prev.findIndex(t => t.symbol.toUpperCase() === sym);
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = saved;
        return next;
      }
      return [saved, ...prev];
    });
  }, []);

  // SnapTrade connect flow
  const [showBrokerPicker, setShowBrokerPicker] = useState(false);
  const [brokerages, setBrokerages] = useState<Brokerage[]>([]);
  const [connectingBroker, setConnectingBroker] = useState<string | null>(null);
  const [iframeUrl, setIframeUrl] = useState<string | null>(null);

  // Checks & Briefs state
  const [jobs, setJobs] = useState<ScheduledJob[]>([]);
  const [prefs, setPrefs] = useState<UserPreferences | null>(null);
  const [custom, setCustom] = useState('');
  const [adding, setAdding] = useState<string | null>(null);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [showRawJobs, setShowRawJobs] = useState(false);

  const loadStocks = useCallback(async () => {
    if (!user) return;
    const d = await watchlistApi.getWatchlist(user.id).catch(() => null);
    const raw: any[] = d?.symbols || d?.watchlist || [];
    if (raw.length && typeof raw[0] === 'object') {
      setStocks(raw.map(i => ({ symbol: i.symbol, name: i.name, price: i.price, change_pct: i.changesPercentage ?? i.change_pct })));
      return;
    }
    const syms = raw.map(String);
    if (!syms.length) { setStocks([]); return; }
    const quotes = await marketApi.getBatchQuotes(syms.slice(0, 40)).catch(() => []);
    const m = new Map((Array.isArray(quotes) ? quotes : []).map((q: any) => [q.symbol, q]));
    setStocks(syms.map(s => ({ symbol: s, name: (m.get(s) as any)?.name, price: (m.get(s) as any)?.price, change_pct: (m.get(s) as any)?.changesPercentage })));
  }, [user]);

  const loadJobs = useCallback(() => jobsApi.list()
    .then(d => setJobs((d.jobs || []).filter(j =>
      j.status !== 'cancelled' && j.status !== 'done' && !TOGGLED_SYSTEM_JOBS.has(j.system_key || ''))))
    .catch(() => {}), []);

  const loadBrokerage = useCallback(async () => {
    if (!user) return;
    const st = await snaptradeApi.checkStatus(user.id).catch(() => ({ is_connected: false }));
    const connected = Boolean((st as any)?.is_connected);
    setHasBrokerage(connected);
    if (connected) {
      snaptradeApi.getPortfolio(user.id).then(setPortfolio).catch(() => {});
    }
  }, [user]);

  useEffect(() => {
    if (!user) return;
    loadBrokerage();
    loadStocks();
    loadJobs();
    accountApi.getPreferences(user.id).then(setPrefs).catch(() => {});
    thesesApi.list().then(d => { setTheses(d.theses || []); setOwned(d.owned || []); }).catch(() => {});
  }, [user, loadBrokerage, loadStocks, loadJobs]);

  const thesisBySymbol = useMemo(() => new Map(theses.map(t => [t.symbol.toUpperCase(), t])), [theses]);

  const positions = useMemo(() => {
    const all = portfolio?.accounts?.flatMap(a => a.positions) || [];
    return [...all].sort((a, b) => (b.value || 0) - (a.value || 0));
  }, [portfolio]);

  const totals = useMemo(() => {
    const value = portfolio?.total_value || 0;
    const cost = positions.reduce((s, p) => s + (p.total_cost || p.value || 0), 0);
    const gl = positions.reduce((s, p) => s + (p.gain_loss || 0), 0);
    const glPct = cost > 0 ? (gl / cost) * 100 : 0;
    return { value, cost, gl, glPct };
  }, [portfolio, positions]);

  const openBrokerPicker = async () => {
    setShowBrokerPicker(true);
    if (brokerages.length === 0) {
      const res = await snaptradeApi.getBrokerages().catch(() => null);
      if (res?.success) setBrokerages(res.brokerages);
    }
  };

  const connectBroker = async (brokerId: string) => {
    if (!user) return;
    setConnectingBroker(brokerId);
    try {
      const redirectUri = `${window.location.origin}/snaptrade/callback`;
      const res = await snaptradeApi.connectBroker(user.id, redirectUri, brokerId);
      if (res.success && res.redirect_uri) {
        setShowBrokerPicker(false);
        setIframeUrl(res.redirect_uri);
      }
    } catch { /* ignore */ } finally {
      setConnectingBroker(null);
    }
  };

  const handleSnapTradeSuccess = async () => {
    setIframeUrl(null);
    if (!user) return;
    try { await snaptradeApi.handleCallback(user.id); } catch {}
    await loadBrokerage();
    snaptradeApi.buildPortfolioHistory(user.id, undefined, true).catch(() => {});
  };

  if (!user) return null;

  const addTemplate = async (t: typeof CHECK_TEMPLATES[number]) => {
    setAdding(t.name);
    setCheckError(null);
    try {
      await jobsApi.create({ name: t.name, message: t.message, recurrence: t.recurrence, run_at: nextRunAt(t.hour, t.recurrence === 'weekly') });
      await loadJobs();
    } catch (e: any) {
      setCheckError(e?.response?.data?.detail || "Couldn't add that check — you may be at your plan's limit.");
    } finally {
      setAdding(null);
    }
  };

  const submitCustom = () => {
    const t = custom.trim();
    if (!t) return;
    setCustom('');
    openChatWithPrompt(
      `Set up a recurring check for me: "${t}". Restate it as a precise rule, pick a sensible schedule, confirm with me, then schedule it. Only notify me when the rule actually fires.`,
      'New check',
    );
  };

  const setPref = async (patch: Partial<UserPreferences>) => {
    if (!prefs) return;
    const prev = prefs;
    setPrefs({ ...prefs, ...patch });
    try { setPrefs(await accountApi.updatePreferences(user.id, patch)); } catch { setPrefs(prev); }
  };

  const addStock = async () => {
    const sym = addSymbol.trim().toUpperCase().replace(/[^A-Z0-9.-]/g, '');
    if (!sym) return;
    setAddSymbol('');
    await watchlistApi.addSymbol(user.id, sym).catch(() => {});
    loadStocks();
  };

  const removeStock = async (sym: string) => {
    setStocks(s => s.filter(x => x.symbol !== sym));
    await watchlistApi.removeSymbol(user.id, sym).catch(() => loadStocks());
  };

  const activeChecks = jobs.filter(j => j.status !== 'paused').length;

  return (
    <div className="h-full min-h-0 overflow-y-auto bg-[#f5f4f0]">
      {/* Portfolio Title + Segmented Tabs (scrolls cleanly with page — nothing sticky) */}
      <div className="bg-white border-b border-stone-200/90 px-5 sm:px-6 py-4">
        <div className="max-w-6xl mx-auto">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <h1 className="text-[20px] font-bold text-stone-900 tracking-tight">Portfolio &amp; Watch</h1>
              <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] font-medium">
                {positions.length > 0 && (
                  <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-800 border border-emerald-200/70 font-semibold">
                    {positions.length} holdings
                  </span>
                )}
                <span className="px-2 py-0.5 rounded-full bg-[#f5f4f0] text-stone-600 border border-stone-200/70">
                  {stocks.length} watched
                </span>
                <span className="px-2 py-0.5 rounded-full bg-[#f5f4f0] text-stone-600 border border-stone-200/70">
                  {theses.length} {theses.length === 1 ? 'thesis' : 'theses'}
                </span>
                <span className="px-2 py-0.5 rounded-full bg-[#f5f4f0] text-stone-600 border border-stone-200/70">
                  {activeChecks} active {activeChecks === 1 ? 'check' : 'checks'}
                </span>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {hasBrokerage && (
                <button
                  onClick={() => openChatWithPrompt(PORTFOLIO_REVIEW_PROMPT, 'Portfolio health check')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-emerald-50 border border-emerald-200/80 text-emerald-800 hover:bg-emerald-100 text-[12.5px] font-semibold transition-colors"
                >
                  <Sparkles className="w-3.5 h-3.5 text-emerald-700" /> Review my book
                </button>
              )}
              <button
                onClick={() => setThesisTarget({})}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-stone-900 text-white hover:bg-stone-800 shadow-sm text-[12.5px] font-semibold transition-colors"
              >
                <Feather className="w-3.5 h-3.5" /> Add thesis
              </button>
            </div>
          </div>
          <nav className="mt-3.5 inline-flex flex-wrap items-center gap-1 rounded-xl bg-[#efece6] p-1 border border-stone-200/90">
            {TABS.map(({ key, label, icon: Icon }) => {
              const active = tab === key;
              const badge = key === 'trading' && pendingTrades.length > 0;
              return (
                <button
                  key={key}
                  data-testid={`portfolio-tab-${key}`}
                  onClick={() => { setTab(key); setShowRawJobs(false); }}
                  className={`flex items-center gap-1.5 whitespace-nowrap px-3.5 py-1.5 rounded-lg text-[13px] font-semibold transition-all ${
                    active
                      ? 'bg-white text-stone-950 shadow-sm ring-1 ring-stone-900/[0.06]'
                      : 'text-stone-600 hover:text-stone-900 hover:bg-white/60'
                  }`}
                >
                  <Icon className={`w-3.5 h-3.5 ${active ? 'text-emerald-700' : 'text-stone-400'}`} />
                  <span>{label}</span>
                  {badge && (
                    <span className="ml-0.5 px-1.5 py-0.2 rounded-full bg-emerald-600 text-white text-[10.5px] font-bold">
                      {pendingTrades.length}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>
      </div>

      {/* Tab Body */}
      {tab === 'checks' && showRawJobs ? (
        <div className="min-h-[600px] flex flex-col">
          <div className="shrink-0 bg-stone-50 border-b border-stone-200 px-5 py-2 flex items-center justify-between">
            <span className="text-[12.5px] font-semibold text-stone-600">All scheduled automations (advanced view)</span>
            <button onClick={() => setShowRawJobs(false)} className="text-[12.5px] font-bold text-emerald-700 hover:underline">
              ← Back to Checks &amp; Briefs
            </button>
          </div>
          <div className="flex-1">
            <JobsPanel />
          </div>
        </div>
      ) : (
        <div className="pb-12">
          {tab === 'book' && (
            <div className="max-w-6xl mx-auto px-5 sm:px-6 py-6 space-y-7">
              {/* Brokerage Holdings */}
              <section>
                <div className="flex items-center justify-between mb-2.5">
                  <h2 className="text-[15px] font-bold text-stone-900">Your book</h2>
                  {hasBrokerage && (
                    <div className="flex items-center gap-3">
                      <button onClick={openBrokerPicker} className="text-[12.5px] font-semibold text-stone-500 hover:text-stone-900">
                        + Add account
                      </button>
                      <a href="/portfolio" className="inline-flex items-center gap-0.5 text-[12.5px] font-bold text-emerald-700 hover:underline">
                        Full history &amp; accounts <ChevronRight className="w-3.5 h-3.5" />
                      </a>
                    </div>
                  )}
                </div>

                {hasBrokerage === false ? (
                  <div className={`${ui.card} p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4`}>
                    <div>
                      <div className="text-[15px] font-bold text-stone-900">Connect your brokerage (read-only)</div>
                      <p className="text-[13px] text-stone-500 mt-1 max-w-lg">
                        Sync Robinhood, Fidelity, Schwab, Interactive Brokers, and 30+ others via SnapTrade so Finch tracks your real positions, concentration, and thesis risks.
                      </p>
                    </div>
                    <button
                      onClick={openBrokerPicker}
                      className="shrink-0 px-4 py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-[13px] font-bold transition-colors"
                    >
                      Connect account
                    </button>
                  </div>
                ) : hasBrokerage && portfolio ? (
                  <div className="space-y-3">
                    <div className={`${ui.card} p-5 grid grid-cols-2 sm:grid-cols-4 gap-3`}>
                      <div className={ui.kpiTile}>
                        <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">Total Value</div>
                        <div className="text-[22px] font-bold text-stone-950 tabular-nums mt-1">{fmtUsd(totals.value)}</div>
                        <div className="text-[11.5px] text-stone-400">{portfolio.account_count || 1} account{(portfolio.account_count || 1) === 1 ? '' : 's'}</div>
                      </div>
                      <div className={ui.kpiTile}>
                        <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">Total Gain / Loss</div>
                        <div className={`text-[21px] font-bold tabular-nums mt-1 ${totals.gl >= 0 ? 'text-emerald-700' : 'text-rose-600'}`}>
                          {totals.gl >= 0 ? '+' : ''}{fmtUsd(totals.gl)}
                        </div>
                        <div className={`text-[12px] font-semibold tabular-nums ${totals.glPct >= 0 ? 'text-emerald-700' : 'text-rose-600'}`}>
                          {fmtPct(totals.glPct)}
                        </div>
                      </div>
                      <div className={ui.kpiTile}>
                        <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">Positions</div>
                        <div className="text-[21px] font-bold text-stone-950 tabular-nums mt-1">{positions.length}</div>
                        <div className="text-[11.5px] text-stone-400">
                          {positions.filter(p => thesisBySymbol.has(p.symbol.toUpperCase())).length} with thesis
                        </div>
                      </div>
                      <div className={ui.kpiTile}>
                        <div className="text-[11px] font-semibold uppercase tracking-wider text-stone-500">Cost Basis</div>
                        <div className="text-[21px] font-bold text-stone-950 tabular-nums mt-1">{fmtUsd(totals.cost)}</div>
                      </div>
                    </div>

                    {positions.length > 0 && (
                      <div className={`${ui.card} overflow-hidden`}>
                        {positions.slice(0, 12).map((p, i) => {
                          const sym = p.symbol.toUpperCase();
                          const t = thesisBySymbol.get(sym);
                          const last = t ? [...(t.log || [])].reverse().find(e => e.status) : null;
                          const gl = p.gain_loss || 0;
                          const glPct = p.gain_loss_percent || 0;
                          return (
                            <div
                              key={`${sym}-${i}`}
                              onClick={() => openStock(sym)}
                              role="button"
                              tabIndex={0}
                              onKeyDown={e => e.key === 'Enter' && openStock(sym)}
                              className={`${ui.row} cursor-pointer`}
                            >
                              <TickerLogo symbol={sym} size={30} />
                              <div className="w-28 flex-shrink-0 min-w-0">
                                <div className="text-[14px] font-bold text-stone-900">{sym}</div>
                                <div className="text-[12px] text-stone-400">
                                  {p.quantity % 1 === 0 ? p.quantity : p.quantity.toFixed(2)} sh
                                </div>
                              </div>
                              <div className="flex-1 min-w-0 hidden sm:block">
                                {t ? (
                                  <div className="flex items-center gap-1.5 min-w-0">
                                    {last?.status && (
                                      <span
                                        className="px-1.5 py-0.5 rounded text-[10.5px] font-bold flex-shrink-0"
                                        style={{ color: THESIS_STATUS_META[last.status].fg, background: THESIS_STATUS_META[last.status].bg }}
                                      >
                                        {last.status}
                                      </span>
                                    )}
                                    <span className="text-[12.5px] text-stone-500 truncate">{t.why}</span>
                                  </div>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={e => {
                                      e.stopPropagation();
                                      setThesisTarget({ symbol: sym, held: true });
                                    }}
                                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full border border-stone-200/80 hover:border-emerald-300 hover:bg-emerald-50 text-[12px] font-medium text-stone-500 hover:text-emerald-700 transition-colors"
                                  >
                                    <Plus className="w-3 h-3" /> Thesis
                                  </button>
                                )}
                              </div>
                              <div className="text-right flex-shrink-0 tabular-nums">
                                <div className="text-[14px] font-semibold text-stone-900">{fmtUsd(p.value)}</div>
                                <div className={`text-[12px] font-medium ${gl >= 0 ? 'text-emerald-600' : 'text-rose-500'}`}>
                                  {gl >= 0 ? '+' : ''}{fmtUsd(gl)} ({fmtPct(glPct)})
                                </div>
                              </div>
                            </div>
                          );
                        })}
                        {positions.length > 12 && (
                          <a href="/portfolio" className="block w-full py-2.5 text-center text-[12.5px] font-semibold text-stone-500 hover:text-stone-900 border-t border-stone-100 hover:bg-stone-50">
                            View all {positions.length} holdings →
                          </a>
                        )}
                      </div>
                    )}
                  </div>
                ) : (
                  <div className={`${ui.card} p-4 animate-pulse space-y-2.5`}>
                    <div className="h-5 w-40 bg-stone-100 rounded" />
                    <div className="h-4 w-72 bg-stone-100 rounded" />
                  </div>
                )}
              </section>

              {/* Theses */}
              <section>
                <div className="flex items-center justify-between mb-2.5">
                  <h2 className="text-[15px] font-bold text-stone-900">Your theses</h2>
                  <button
                    onClick={() => setThesisTarget({})}
                    className="inline-flex items-center gap-1 text-[12.5px] font-bold text-emerald-700 hover:underline"
                  >
                    <Plus className="w-3.5 h-3.5" /> Add thesis
                  </button>
                </div>
                {theses.length === 0 ? (
                  <div className={`${ui.card} p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3`}>
                    <p className="text-[13.5px] text-stone-500">
                      Write down why you own or watch each stock and what would make you sell. Finch judges every move, earnings report, and news item against your words.
                    </p>
                    <button
                      onClick={() => setThesisTarget({})}
                      className="shrink-0 inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-emerald-50 text-emerald-800 hover:bg-emerald-100 text-[13px] font-bold transition-colors"
                    >
                      <Feather className="w-3.5 h-3.5 text-emerald-600" /> Write first thesis
                    </button>
                  </div>
                ) : (
                  <div className={`${ui.card} overflow-hidden mb-2.5`}>
                    {theses.map(t => {
                      const last = [...(t.log || [])].reverse().find(e => e.status);
                      return (
                        <button key={t.symbol} onClick={() => openStock(t.symbol)} className={ui.row}>
                          <TickerLogo symbol={t.symbol} size={28} />
                          <div className="flex-1 min-w-0">
                            <div className="flex items-center gap-2">
                              <span className="text-[14.5px] font-bold text-stone-900">{t.symbol}</span>
                              {owned.includes(t.symbol.toUpperCase()) && (
                                <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] font-bold">Held</span>
                              )}
                            </div>
                            <div className="text-[13px] text-stone-700 truncate mt-0.5">{t.why}</div>
                            {t.breaks && (
                              <div className="text-[12px] text-stone-400 truncate mt-0.5">
                                {t.stance === 'own' ? 'Sell if: ' : 'Act if: '}{t.breaks}
                              </div>
                            )}
                          </div>
                          {last?.status && (
                            <span
                              className="rounded-md px-2 py-0.5 text-[11px] font-bold flex-shrink-0"
                              style={{ color: THESIS_STATUS_META[last.status].fg, background: THESIS_STATUS_META[last.status].bg }}
                            >
                              {last.status}
                            </span>
                          )}
                        </button>
                      );
                    })}
                  </div>
                )}

                {(() => {
                  const has = (sym: string) => theses.some(t => t.symbol.toUpperCase() === sym.toUpperCase());
                  const uncovered = Array.from(new Set([...owned.map(x => x.toUpperCase()), ...stocks.map(s => s.symbol.toUpperCase())])).filter(sym => !has(sym));
                  if (!uncovered.length) return null;
                  return (
                    <div className="mt-2.5">
                      <p className="text-[12.5px] text-stone-500 mb-1.5">No thesis yet — click to write one:</p>
                      <div className="flex flex-wrap gap-1.5">
                        {uncovered.slice(0, 12).map(sym => (
                          <button
                            key={sym}
                            onClick={() => setThesisTarget({ symbol: sym, held: owned.includes(sym) })}
                            className={`${ui.chip} ${ui.chipOff} font-bold`}
                          >
                            + {sym}{owned.includes(sym) ? ' · held' : ''}
                          </button>
                        ))}
                      </div>
                    </div>
                  );
                })()}
              </section>

              {/* Watchlist */}
              <section>
                <div className="flex items-center justify-between mb-2.5">
                  <h2 className="text-[15px] font-bold text-stone-900">Watchlist</h2>
                  <button onClick={() => setShowImport(true)} className="flex items-center gap-1.5 text-[12.5px] font-bold text-emerald-700 hover:underline">
                    <Download className="w-3.5 h-3.5" /> Import
                  </button>
                </div>
                <div className={`${ui.card} overflow-hidden`}>
                  <div className="flex items-center gap-2 px-4 py-2.5 border-b border-stone-100">
                    <input
                      value={addSymbol}
                      onChange={e => setAddSymbol(e.target.value)}
                      onKeyDown={e => e.key === 'Enter' && addStock()}
                      placeholder="Add a ticker…"
                      className="flex-1 bg-transparent text-[14px] py-1 uppercase placeholder:normal-case focus:outline-none"
                    />
                    <button onClick={addStock} disabled={!addSymbol.trim()} className="text-[13px] font-bold text-emerald-700 disabled:text-stone-300">
                      Add
                    </button>
                  </div>
                  {stocks.length === 0 ? (
                    <p className="px-4 py-4 text-[13.5px] text-stone-500">
                      No stocks yet. Add a few, or import from a screenshot or Robinhood, and Finch starts watching them.
                    </p>
                  ) : stocks.map(s => (
                    <div key={s.symbol} className="group flex items-center gap-3 px-4 py-2.5 border-t first:border-t-0 border-stone-100 hover:bg-stone-50">
                      <button onClick={() => openStock(s.symbol)} className="flex-1 min-w-0 flex items-center gap-3 text-left">
                        <TickerLogo symbol={s.symbol} size={28} />
                        <div className="min-w-0">
                          <div className="text-[14.5px] font-bold text-stone-900">{s.symbol}</div>
                          {s.name && <div className="text-[12px] text-stone-500 truncate">{s.name}</div>}
                        </div>
                      </button>
                      <div className="text-right tabular-nums">
                        <div className="text-[14px] font-medium text-stone-900">{fmtUsd(s.price)}</div>
                        {s.change_pct != null && (
                          <div className={`text-[12px] ${s.change_pct >= 0 ? 'text-emerald-600' : 'text-rose-500'}`}>
                            {fmtPct(s.change_pct)}
                          </div>
                        )}
                      </div>
                      <button onClick={() => removeStock(s.symbol)} title="Remove" className="p-1 text-stone-300 opacity-0 group-hover:opacity-100 hover:text-red-500">
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>
                  ))}
                </div>
              </section>
            </div>
          )}

          {tab === 'earnings' && <CalendarPanel embedded />}

          {tab === 'checks' && (
            <div className="max-w-3xl mx-auto px-5 sm:px-6 py-6">
              {prefs && (
                <>
                  <div className="text-[15px] font-bold text-stone-900 mb-2.5">Daily check-ins</div>
                  <div className={`${ui.card} overflow-hidden mb-6`}>
                    <Toggle
                      title="Morning brief"
                      sub={`What changed overnight, before the open · ${prefs.morning_brief_time}`}
                      on={prefs.morning_brief_enabled}
                      onChange={v => setPref({ morning_brief_enabled: v, morning_brief_timezone: localTimeZone() })}
                    />
                    <Toggle
                      title="Daily portfolio watch"
                      sub="Finch reviews your book and the news, and pings you only if it matters"
                      on={prefs.heartbeat_enabled}
                      onChange={v => setPref({ heartbeat_enabled: v })}
                    />
                  </div>
                </>
              )}

              <div className="flex items-end justify-between mb-2.5">
                <div className="text-[15px] font-bold text-stone-900">Checks Finch runs for you</div>
                <button onClick={() => setShowRawJobs(true)} className="text-[12.5px] font-bold text-emerald-700 hover:underline">
                  All automations →
                </button>
              </div>

              {jobs.length > 0 && (
                <div className={`${ui.card} overflow-hidden mb-3`}>
                  {jobs.map(j => {
                    const isPaused = j.status === 'paused';
                    return (
                      <div key={j.id} className="flex items-center gap-3 px-4 py-3 border-t first:border-t-0 border-stone-100">
                        {isPaused ? <Pause className="w-4 h-4 text-stone-400" /> : <Clock className="w-4 h-4 text-emerald-600" />}
                        <div className="flex-1 min-w-0" title={j.message}>
                          <div className={`text-[14.5px] font-bold truncate ${isPaused ? 'text-stone-400' : 'text-stone-900'}`}>{j.name}</div>
                          <div className="text-[12.5px] text-stone-500 truncate">
                            {cadenceLabel(j.recurrence as string)}
                            {isPaused ? ' · paused' : j.run_at ? ` · next ${shortWhen(j.run_at)}` : ''}
                            {j.last_run_at ? ` · last ran ${new Date(j.last_run_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}` : ''}
                          </div>
                        </div>
                        {j.run_chat_id && (
                          <button onClick={() => loadChat(j.run_chat_id!)} title="See last run" className="p-1.5 text-stone-400 hover:text-stone-700">
                            <ExternalLink className="w-4 h-4" />
                          </button>
                        )}
                        <button
                          onClick={() => (isPaused ? jobsApi.resume(j.id) : jobsApi.pause(j.id)).then(loadJobs).catch(() => {})}
                          title={isPaused ? 'Resume' : 'Pause'}
                          className="p-1.5 text-stone-400 hover:text-stone-700"
                        >
                          {isPaused ? <Play className="w-4 h-4" /> : <Pause className="w-4 h-4" />}
                        </button>
                        {!j.system_key && (
                          <button
                            onClick={() => window.confirm(`Delete "${j.name}"?`) && jobsApi.cancel(j.id).then(loadJobs).catch(() => {})}
                            title="Delete"
                            className="p-1.5 text-stone-400 hover:text-red-600"
                          >
                            <Trash2 className="w-4 h-4" />
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}

              <div className="bg-white border border-emerald-100 rounded-2xl p-3">
                <div className="flex items-center gap-2 pl-2">
                  <input
                    value={custom}
                    onChange={e => setCustom(e.target.value)}
                    onKeyDown={e => e.key === 'Enter' && submitCustom()}
                    placeholder="Tell Finch what to watch for…"
                    className="flex-1 bg-transparent text-[15px] py-2 focus:outline-none"
                  />
                  <button
                    onClick={submitCustom}
                    disabled={!custom.trim()}
                    aria-label="Set up check"
                    className={`w-8 h-8 rounded-full flex items-center justify-center ${custom.trim() ? 'bg-emerald-600 text-white' : 'bg-stone-200 text-white'}`}
                  >
                    <ArrowUp className="w-4 h-4" strokeWidth={2.6} />
                  </button>
                </div>
                {CHECK_TEMPLATES.filter(t => !jobs.some(j => j.name === t.name)).map(t => (
                  <button
                    key={t.name}
                    onClick={() => addTemplate(t)}
                    disabled={!!adding}
                    className="w-full flex items-center gap-2 px-2 py-2 text-left text-[13.5px] font-medium text-stone-700 hover:text-stone-900"
                  >
                    {adding === t.name ? <Loader2 className="w-3.5 h-3.5 animate-spin text-emerald-600" /> : <Plus className="w-3.5 h-3.5 text-emerald-600" />}
                    {t.label}
                  </button>
                ))}
              </div>
              {checkError && <div className="text-[12.5px] text-red-600 mt-2">{checkError}</div>}
            </div>
          )}

          {tab === 'trading' && <TraderPanel embedded />}
        </div>
      )}

      {showImport && (
        <WatchlistImportModal
          userId={user.id}
          listId={null}
          listName="Watchlist"
          onClose={() => setShowImport(false)}
          onImported={() => { setShowImport(false); loadStocks(); }}
        />
      )}

      {/* Lightweight Broker Connect Picker */}
      {showBrokerPicker && (
        <div className="fixed inset-0 z-50 bg-black/30 flex items-center justify-center p-4" onClick={() => setShowBrokerPicker(false)}>
          <div className="bg-white rounded-2xl border border-stone-200 shadow-xl w-full max-w-md max-h-[80vh] flex flex-col overflow-hidden" onClick={e => e.stopPropagation()}>
            <div className="px-5 py-4 border-b border-stone-100 flex items-center justify-between">
              <div>
                <div className="text-[16px] font-bold text-stone-900">Connect a brokerage</div>
                <div className="text-[12px] text-stone-500">Read-only sync via SnapTrade · 256-bit encryption</div>
              </div>
              <button onClick={() => setShowBrokerPicker(false)} className="text-stone-400 hover:text-stone-700 text-lg px-2">✕</button>
            </div>
            <div className="overflow-y-auto divide-y divide-stone-100 p-2">
              {brokerages.length === 0 ? (
                <div className="py-10 flex justify-center">
                  <Loader2 className="w-5 h-5 animate-spin text-stone-400" />
                </div>
              ) : brokerages.map(b => (
                <button
                  key={b.id}
                  onClick={() => connectBroker(b.id)}
                  disabled={!!connectingBroker}
                  className="w-full flex items-center justify-between px-3 py-2.5 rounded-xl hover:bg-stone-50 text-left transition-colors"
                >
                  <span className="text-[14px] font-semibold text-stone-900">{b.name}</span>
                  {connectingBroker === b.id ? (
                    <Loader2 className="w-4 h-4 animate-spin text-emerald-600" />
                  ) : (
                    <ChevronRight className="w-4 h-4 text-stone-300" />
                  )}
                </button>
              ))}
            </div>
          </div>
        </div>
      )}

      {thesisTarget && (
        <ThesisModal
          symbol={thesisTarget.symbol}
          held={thesisTarget.held}
          existing={thesisTarget.existing}
          onClose={() => setThesisTarget(null)}
          onSaved={handleThesisSaved}
        />
      )}

      <SnapTradeReact
        loginLink={iframeUrl || ''}
        isOpen={!!iframeUrl}
        close={() => setIframeUrl(null)}
        onSuccess={handleSnapTradeSuccess}
        onError={() => setIframeUrl(null)}
        onExit={() => setIframeUrl(null)}
      />
    </div>
  );
}

function Toggle({ title, sub, on, onChange }: { title: string; sub: string; on: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className="flex items-center gap-3 px-4 py-3 border-t first:border-t-0 border-stone-100">
      <div className="flex-1">
        <div className="text-[14.5px] font-bold text-stone-900">{title}</div>
        <div className="text-[12.5px] text-stone-500">{sub}</div>
      </div>
      <button
        role="switch"
        aria-checked={on}
        onClick={() => onChange(!on)}
        className={`relative w-10 h-6 rounded-full transition-colors ${on ? 'bg-emerald-500' : 'bg-stone-300'}`}
      >
        <span className={`absolute top-0.5 w-5 h-5 rounded-full bg-white shadow transition-all ${on ? 'left-[18px]' : 'left-0.5'}`} />
      </button>
    </div>
  );
}

function localTimeZone(): string {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch { return 'UTC'; }
}
