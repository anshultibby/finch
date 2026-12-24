'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Sparkles, ChevronRight, ArrowUp, Plus, Feather, CalendarDays, Clock,
  ArrowUpRight, Link2,
} from 'lucide-react';
import { useAuth } from '@/contexts/AuthContext';
import { useNavigation } from '@/contexts/NavigationContext';
import {
  activityApi, insightsApi, marketApi, watchlistApi, jobsApi, ideasApi, thesesApi, accountApi,
  type ActivityRecap, type PortfolioDigest, type ScheduledJob, type TradeIdea, type MoveVerdict,
  VERDICT_META, THESIS_STATUS_META, type ThesisStatus, type Thesis, type UserPreferences,
} from '@/lib/api';
import { usePendingTrades } from '@/hooks/usePendingTrades';
import TickerLogo from '@/components/ui/TickerLogo';
import ThesisModal from '@/components/insights/ThesisModal';
import {
  dayDiff, whenLabel, marketStatus, greeting, earningsPreviewPrompt,
  fmtUsd, fmtPct, shortWhen, EARNINGS_SLOT, ymd,
} from './shared';

// ── Today (Home) ─────────────────────────────────────────────────────────────
// Calm, above-the-fold investor desk:
//   1. Single-row header: greeting + book value on left, market pulse on right
//   2. Compact Ask Finch bar
//   3. Compact "Today's brief" strip (max 2 real investing signals, no noise)
//   4. Immediately above the fold: Your stocks & theses table + Earnings/Checks rail

const PULSE = [
  { symbol: 'SPY', label: 'S&P 500' },
  { symbol: 'QQQ', label: 'Nasdaq' },
  { symbol: 'DIA', label: 'Dow' },
];

const QUICK_ADD_SUGGESTIONS = ['AAPL', 'NVDA', 'MSFT', 'META', 'AMZN'];
const TOGGLED_SYSTEM_JOBS = new Set(['morning_brief', 'heartbeat', 'heartbeat_trigger']);

// Filter out passive operational housekeeping (e.g. idle day-trading bot stood
// down) so it stays in Portfolio → Trading activity instead of hogging Today.
function isHousekeepingEvent(title: string): boolean {
  const t = (title || '').toLowerCase();
  return t.includes('stood down') || t.includes('paused for inactivity') || t.includes('automations paused');
}

type BriefItem = {
  key: string;
  tone: 'action' | 'alert' | 'info';
  tag?: { text: string; fg: string; bg: string };
  title: string;
  body?: string;
  cta?: string;
  onClick: () => void;
};

type StockFilter = 'all' | 'held' | 'with-thesis' | 'movers';
type QuoteRow = { price?: number; changePct?: number; name?: string };

export default function ProactiveHome() {
  const { user } = useAuth();
  const { navigateTo, openChatWithPrompt, loadChat, openStock } = useNavigation();
  const { trades: pending } = usePendingTrades(!!user);

  const [loading, setLoading] = useState(true);
  const [recap, setRecap] = useState<ActivityRecap | null>(null);
  const [digest, setDigest] = useState<PortfolioDigest | null>(null);
  const [earnings, setEarnings] = useState<any[] | null>(null);
  const [watchlist, setWatchlist] = useState<string[] | null>(null);
  const [jobs, setJobs] = useState<ScheduledJob[] | null>(null);
  const [prefs, setPrefs] = useState<UserPreferences | null>(null);
  const [theses, setTheses] = useState<Thesis[]>([]);
  const [owned, setOwned] = useState<string[]>([]);
  const [ideas, setIdeas] = useState<TradeIdea[]>([]);
  const [pulse, setPulse] = useState<Record<string, any>>({});
  const [quotes, setQuotes] = useState<Record<string, QuoteRow>>({});
  const [ask, setAsk] = useState('');
  const [filter, setFilter] = useState<StockFilter>('all');
  const [addTicker, setAddTicker] = useState('');
  const [addingTicker, setAddingTicker] = useState(false);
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

  const loadWatchlist = useCallback(async () => {
    if (!user) return;
    try {
      const d = await watchlistApi.getWatchlist(user.id);
      const raw = d?.symbols || d?.watchlist || [];
      setWatchlist(raw.map((i: any) => (typeof i === 'string' ? i : i.symbol)).filter(Boolean));
    } catch {
      setWatchlist([]);
    }
  }, [user]);

  useEffect(() => {
    if (!user) return;
    let alive = true;
    const set = <T,>(fn: (v: T) => void) => (v: T) => { if (alive) fn(v); };

    insightsApi.getPortfolioDigest(user.id).then(set(setDigest)).catch(() => {});
    activityApi.getRecap().then(set(setRecap)).catch(() => {});
    jobsApi.list().then(d => set(setJobs)(d.jobs || [])).catch(() => set(setJobs)([]));
    accountApi.getPreferences(user.id).then(set(setPrefs)).catch(() => {});
    ideasApi.list(20).then(d => set(setIdeas)(d.ideas || [])).catch(() => {});
    marketApi.getBatchQuotes(PULSE.map(p => p.symbol)).then(rows => {
      if (!Array.isArray(rows)) return;
      const m: Record<string, any> = {};
      rows.forEach((q: any) => { if (q?.symbol) m[q.symbol] = q; });
      set(setPulse)(m);
    }).catch(() => {});

    const from = new Date();
    const to = new Date();
    to.setDate(to.getDate() + 14);

    // Earnings calendar is slow (~2-4s); load it in parallel without blocking
    // the fast user watchlist/theses/brief render.
    marketApi.getEarnings(ymd(from), ymd(to))
      .then(d => set(setEarnings)(Array.isArray(d) ? d : d?.earnings || []))
      .catch(() => set(setEarnings)([]));

    Promise.all([
      loadWatchlist(),
      thesesApi.list().then(d => { set(setTheses)(d.theses || []); set(setOwned)(d.owned || []); }).catch(() => {}),
    ]).finally(() => alive && setLoading(false));

    return () => { alive = false; };
  }, [user, loadWatchlist]);

  const ownedSet = useMemo(() => new Set(owned.map(x => x.toUpperCase())), [owned]);
  const mySymbols = useMemo(() => {
    const s = new Set<string>();
    owned.forEach(x => s.add(x.toUpperCase()));
    (watchlist || []).forEach(x => s.add(x.toUpperCase()));
    (digest?.movers || []).forEach(m => s.add(m.symbol.toUpperCase()));
    return s;
  }, [watchlist, digest, owned]);

  const symbolsKey = Array.from(mySymbols).sort().join(',');
  useEffect(() => {
    if (!symbolsKey) return;
    let alive = true;
    marketApi.getBatchQuotes(symbolsKey.split(',').slice(0, 45)).then(rows => {
      if (!alive || !Array.isArray(rows)) return;
      const m: Record<string, QuoteRow> = {};
      rows.forEach((q: any) => {
        if (q?.symbol) {
          m[q.symbol.toUpperCase()] = {
            price: q.price,
            changePct: q.changesPercentage,
            name: q.name,
          };
        }
      });
      setQuotes(m);
    }).catch(() => {});
    return () => { alive = false; };
  }, [symbolsKey]);

  const myEarnings = useMemo(
    () => (earnings || [])
      .filter(e => e?.symbol && mySymbols.has(String(e.symbol).toUpperCase()))
      .filter(e => { const d = dayDiff(e.date); return d >= 0 && d <= 14; })
      .sort((a, b) => String(a.date).localeCompare(String(b.date))),
    [earnings, mySymbols],
  );

  const earningsBySymbol = useMemo(() => {
    const m = new Map<string, any>();
    myEarnings.forEach(e => {
      const sym = String(e.symbol).toUpperCase();
      if (!m.has(sym)) m.set(sym, e);
    });
    return m;
  }, [myEarnings]);

  const thesisBySymbol = useMemo(() => new Map(theses.map(t => [t.symbol.toUpperCase(), t])), [theses]);
  const openIdeas = useMemo(() => ideas.filter(i => i.status === 'proposed' && i.outcome === 'pending'), [ideas]);

  const thesisStatusOf = useCallback((t?: Thesis): ThesisStatus | null => {
    if (!t) return null;
    const last = [...(t.log || [])].reverse().find(e => e.status);
    return last?.status || 'intact';
  }, []);

  // ── The brief: max 2 high-signal investing items, never filler or bot housekeeping ──
  const brief: BriefItem[] = useMemo(() => {
    const items: BriefItem[] = [];

    if (pending.length > 0) {
      items.push({
        key: 'approvals',
        tone: 'action',
        tag: { text: 'Action needed', fg: '#047857', bg: '#ecfdf5' },
        title: pending.length === 1 ? 'A trade needs your approval' : `${pending.length} trades need your approval`,
        body: pending[0].summary || undefined,
        cta: 'Review',
        onClick: () => navigateTo({ type: 'portfolio', tab: 'trading' }),
      });
    }

    const signals = (recap?.events || [])
      .filter(e => (e.event_type === 'alert' || e.event_type === 'insight')
        && e.data?.verdict !== 'noise'
        && !isHousekeepingEvent(e.title));

    const shift = signals.find(e => e.data?.thesis_status === 'broken' || e.data?.thesis_status === 'weakened')
      || signals.find(e => e.data?.verdict === 'narrative_shift');
    const signal = shift || signals[0];
    const makeSignalItem = (s: typeof signal): BriefItem | null => {
      if (!s) return null;
      const ts = s.data?.thesis_status as ThesisStatus | undefined;
      const v = s.data?.verdict as MoveVerdict | undefined;
      const tag = ts && ts !== 'intact'
        ? { text: THESIS_STATUS_META[ts].label, fg: THESIS_STATUS_META[ts].fg, bg: THESIS_STATUS_META[ts].bg }
        : v && v !== 'noise'
          ? { text: VERDICT_META[v].label, fg: VERDICT_META[v].fg, bg: VERDICT_META[v].bg }
          : undefined;
      return {
        key: `evt-${s.id}`,
        tone: shift ? 'alert' : 'info',
        tag,
        title: s.title,
        body: s.body || undefined,
        onClick: () => (s.data?.chat_id ? loadChat(String(s.data.chat_id))
          : s.data?.symbol ? openStock(String(s.data.symbol)) : navigateTo({ type: 'portfolio', tab: 'book' })),
      };
    };

    const signalItem = makeSignalItem(signal);
    if (signalItem && shift) items.push(signalItem);

    const soon = myEarnings.find(e => dayDiff(e.date) <= 2);
    if (soon) {
      const sym = String(soon.symbol).toUpperCase();
      const t = thesisBySymbol.get(sym);
      items.push({
        key: `earn-${sym}`,
        tone: 'info',
        tag: { text: 'Earnings', fg: '#b45309', bg: '#fffbeb' },
        title: `${sym} reports ${whenLabel(soon.date, soon.time)}`,
        body: t?.breaks
          ? `Sell/act trigger: ${t.breaks}`
          : 'Street consensus, implied move, and what to watch in the print.',
        cta: 'Preview earnings',
        onClick: () => openChatWithPrompt(earningsPreviewPrompt(sym, t), `${sym} earnings preview`),
      });
    }

    if (signalItem && !shift && items.length < 2) items.push(signalItem);

    if (digest?.narrative && digest.mode !== 'empty' && items.length < 2) {
      items.push({
        key: 'digest',
        tone: 'info',
        tag: { text: digest.mode === 'portfolio' ? 'Your book' : 'Watchlist', fg: '#047857', bg: '#ecfdf5' },
        title: digest.mode === 'portfolio' ? 'Your book today' : 'Your watchlist today',
        body: digest.narrative,
        onClick: () => navigateTo({ type: 'portfolio', tab: 'book' }),
      });
    }

    const heldUncovered = owned.find(sym => !thesisBySymbol.has(sym.toUpperCase()));
    const firstUncovered = heldUncovered || (watchlist || []).find(sym => !thesisBySymbol.has(sym.toUpperCase()));
    if (theses.length === 0 && firstUncovered && items.length < 2) {
      items.push({
        key: 'thesis-nudge',
        tone: 'info',
        tag: { text: 'Thesis', fg: '#047857', bg: '#ecfdf5' },
        title: heldUncovered ? `Why do you own ${firstUncovered}?` : `Why are you watching ${firstUncovered}?`,
        body: 'Write one line on why and what would change your mind — every alert gets judged against your words.',
        cta: 'Write thesis',
        onClick: () => setThesisTarget({ symbol: firstUncovered.toUpperCase(), held: !!heldUncovered }),
      });
    }

    return items.slice(0, 2);
  }, [pending, myEarnings, recap, digest, navigateTo, openChatWithPrompt, loadChat, openStock, thesisBySymbol, theses, watchlist, owned]);

  const stockRows = useMemo(() => {
    const syms = Array.from(mySymbols);
    const rank = (sym: string) => {
      const st = thesisStatusOf(thesisBySymbol.get(sym));
      if (st === 'broken') return 0;
      if (st === 'weakened') return 1;
      if (thesisBySymbol.has(sym)) return 2;
      if (ownedSet.has(sym)) return 3;
      return 4;
    };
    const rows = syms.map(sym => {
      const t = thesisBySymbol.get(sym);
      const q = quotes[sym];
      return {
        symbol: sym,
        name: q?.name,
        price: q?.price,
        changePct: q?.changePct,
        held: ownedSet.has(sym),
        thesis: t,
        thesisStatus: thesisStatusOf(t),
        earnings: earningsBySymbol.get(sym),
      };
    });
    rows.sort((a, b) => {
      const r = rank(a.symbol) - rank(b.symbol);
      if (r !== 0) return r;
      return Math.abs(b.changePct ?? 0) - Math.abs(a.changePct ?? 0);
    });
    if (filter === 'held') return rows.filter(r => r.held);
    if (filter === 'with-thesis') return rows.filter(r => !!r.thesis);
    if (filter === 'movers') return [...rows].sort((a, b) => Math.abs(b.changePct ?? 0) - Math.abs(a.changePct ?? 0));
    return rows;
  }, [mySymbols, thesisBySymbol, thesisStatusOf, quotes, ownedSet, earningsBySymbol, filter]);

  const customChecks = useMemo(
    () => (jobs || []).filter(j => j.status !== 'cancelled' && j.status !== 'done' && !TOGGLED_SYSTEM_JOBS.has(j.system_key || '')),
    [jobs],
  );

  const handleAddTicker = async (raw?: string) => {
    const sym = (raw ?? addTicker).trim().toUpperCase().replace(/[^A-Z0-9.-]/g, '');
    if (!user || !sym || addingTicker) return;
    setAddingTicker(true);
    setAddTicker('');
    try {
      await watchlistApi.addSymbol(user.id, sym);
      await loadWatchlist();
    } catch { /* ignore */ } finally {
      setAddingTicker(false);
    }
  };

  const firstName = ((user?.user_metadata as any)?.full_name || (user?.user_metadata as any)?.name || '').split(' ')[0];
  const status = marketStatus();
  const submitAsk = () => {
    const q = ask.trim();
    if (q) { openChatWithPrompt(q); setAsk(''); }
  };

  return (
    <div className="h-full overflow-y-auto bg-[#f5f4f0]">
      <div className="max-w-6xl mx-auto px-5 sm:px-6 pt-5 pb-16">

        {/* ── Compact Top Header: Greeting + Book + Market Pulse ────────── */}
        <header className="flex flex-wrap items-end justify-between gap-4 pb-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2.5 text-[12px] text-stone-500 font-medium">
              {status && <span>{status}</span>}
              {digest?.mode === 'portfolio' && digest.total_value != null ? (
                <>
                  <span className="text-stone-300">·</span>
                  <button
                    onClick={() => navigateTo({ type: 'portfolio', tab: 'book' })}
                    className="inline-flex items-center gap-1.5 text-stone-700 hover:text-stone-950 font-semibold tabular-nums transition-colors"
                  >
                    <span>Book {fmtUsd(digest.total_value)}</span>
                    <span className={(digest.day_change_pct ?? 0) >= 0 ? 'text-emerald-600' : 'text-rose-500'}>
                      {fmtPct(digest.day_change_pct)}
                    </span>
                  </button>
                </>
              ) : !loading && owned.length === 0 && mySymbols.size > 0 ? (
                <>
                  <span className="text-stone-300">·</span>
                  <button
                    onClick={() => navigateTo({ type: 'portfolio', tab: 'book' })}
                    className="inline-flex items-center gap-1 text-emerald-700 hover:underline font-semibold"
                  >
                    <Link2 className="w-3 h-3" /> Connect brokerage
                  </button>
                </>
              ) : null}
            </div>
            <h1 className="text-[26px] sm:text-[28px] font-bold tracking-tight text-stone-900 leading-tight mt-0.5">
              {greeting()}{firstName ? `, ${firstName}` : ''}
            </h1>
          </div>

          {/* Market pulse strip */}
          <div className="flex flex-wrap items-center gap-2 bg-white border border-stone-200/90 shadow-[0_1px_2px_rgba(28,25,23,0.05)] rounded-xl px-3 py-2 text-[12.5px] text-stone-600 tabular-nums">
            {PULSE.map(p => {
              const chg = pulse[p.symbol]?.changesPercentage;
              return (
                <button
                  key={p.symbol}
                  onClick={() => openStock(p.symbol)}
                  className="inline-flex items-center gap-1.5 rounded-lg px-2 py-0.5 hover:bg-[#f5f4f0] transition-colors"
                >
                  <span className="font-semibold text-stone-500">{p.label}</span>
                  <span className={`font-bold px-1.5 py-0.5 rounded-md text-[11.5px] ${
                    chg == null
                      ? 'text-stone-400 bg-stone-100'
                      : chg >= 0
                        ? 'text-emerald-800 bg-emerald-50'
                        : 'text-rose-700 bg-rose-50'
                  }`}>
                    {fmtPct(chg)}
                  </span>
                </button>
              );
            })}
            <button
              onClick={() => navigateTo({ type: 'markets' })}
              className="sm:pl-2.5 sm:ml-0.5 sm:border-l sm:border-stone-200 inline-flex items-center gap-0.5 font-bold text-stone-800 hover:text-emerald-700 transition-colors"
            >
              Markets <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </header>

        {/* ── Ask Finch Bar ── */}
        <div className="flex items-center gap-2.5 bg-white border border-stone-200/90 rounded-2xl pl-4 pr-2.5 py-2.5 shadow-[0_1px_3px_rgba(28,25,23,0.06)] focus-within:border-emerald-600 focus-within:ring-2 focus-within:ring-emerald-600/15 transition-all">
          <Sparkles className="w-4 h-4 text-emerald-600 flex-shrink-0" />
          <input
            value={ask}
            onChange={e => setAsk(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && submitAsk()}
            placeholder="Ask Finch about your holdings, a thesis, or any company…"
            className="flex-1 bg-transparent text-[14.5px] py-1 focus:outline-none placeholder:text-stone-400"
          />
          <button
            onClick={submitAsk}
            disabled={!ask.trim()}
            aria-label="Send"
            className={`w-8 h-8 rounded-full flex items-center justify-center transition-colors ${
              ask.trim() ? 'bg-emerald-600 text-white hover:bg-emerald-700' : 'bg-stone-200 text-white'
            }`}
          >
            <ArrowUp className="w-4 h-4" strokeWidth={2.6} />
          </button>
        </div>

        {/* ── Compact Brief Strip (max 2 signals, side-by-side on desktop) ── */}
        <section data-testid="finch-brief" className="mt-4">
          {loading ? (
            <div className="grid md:grid-cols-2 gap-3 animate-pulse">
              <div className="h-24 bg-white border border-stone-200/80 rounded-2xl" />
              <div className="h-24 bg-white border border-stone-200/80 rounded-2xl hidden md:block" />
            </div>
          ) : brief.length > 0 ? (
            <div className={`grid gap-3 ${brief.length > 1 ? 'md:grid-cols-2' : 'grid-cols-1'}`}>
              {brief.map(b => (
                <div
                  key={b.key}
                  onClick={b.onClick}
                  role="button"
                  tabIndex={0}
                  onKeyDown={e => e.key === 'Enter' && b.onClick()}
                  className={`group bg-white border border-stone-200/80 hover:border-stone-300 rounded-2xl p-4 flex flex-col justify-between gap-2.5 transition-all cursor-pointer border-l-[3px] ${
                    b.tone === 'action' ? 'border-l-emerald-600' : b.tone === 'alert' ? 'border-l-amber-500' : 'border-l-emerald-500/70'
                  }`}
                >
                  <div>
                    <div className="flex items-center justify-between gap-2 mb-1">
                      {b.tag ? (
                        <span
                          className="inline-block px-2 py-0.5 rounded-md text-[11px] font-bold"
                          style={{ color: b.tag.fg, background: b.tag.bg }}
                        >
                          {b.tag.text}
                        </span>
                      ) : <span />}
                      {b.cta && (
                        <span className={`px-3 py-1 rounded-full text-[12px] font-bold transition-colors ${
                          b.tone === 'action'
                            ? 'bg-emerald-600 text-white group-hover:bg-emerald-700'
                            : 'bg-emerald-50 text-emerald-800 group-hover:bg-emerald-100'
                        }`}>
                          {b.cta}
                        </span>
                      )}
                    </div>
                    <div className="text-[15.5px] font-bold text-stone-900 leading-snug group-hover:text-emerald-950">
                      {b.title}
                    </div>
                    {b.body && (
                      <p className="text-[13px] text-stone-500 leading-relaxed mt-1 line-clamp-2">
                        {b.body}
                      </p>
                    )}
                  </div>
                </div>
              ))}
            </div>
          ) : mySymbols.size > 0 ? (
            <div className="bg-white border border-stone-200/80 rounded-2xl px-4 py-3 flex items-center justify-between gap-3 text-[13.5px] text-stone-600">
              <span>All quiet across your {mySymbols.size} stock{mySymbols.size === 1 ? '' : 's'}. Nothing threatens your theses right now.</span>
              {recap?.next_run?.run_at && (
                <span className="text-[12px] text-stone-400 flex-shrink-0 hidden sm:inline">
                  Next check {shortWhen(recap.next_run.run_at)}
                </span>
              )}
            </div>
          ) : null}
        </section>

        {/* ── Main Workspace (Immediately Above the Fold) ───────────────── */}
        <div className="mt-5 grid lg:grid-cols-[minmax(0,1fr)_310px] gap-5 items-start">

          {/* Left: Your Stocks & Theses */}
          <section data-testid="today-stocks-panel" className="bg-white border border-stone-200/90 rounded-2xl shadow-[0_1px_2px_rgba(28,25,23,0.05),0_4px_12px_-4px_rgba(28,25,23,0.06)] overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 sm:px-5 py-3 border-b border-stone-100">
              <div className="flex items-center gap-1.5 flex-wrap">
                <h2 className="text-[15px] font-bold text-stone-900 mr-1.5">Your stocks</h2>
                {mySymbols.size > 0 && ([
                  ['all', `All (${mySymbols.size})`],
                  ...(owned.length > 0 ? [['held', `Held (${owned.length})`]] : []),
                  ...(theses.length > 0 ? [['with-thesis', `With thesis (${theses.length})`]] : []),
                  ['movers', 'Top movers'],
                ] as [StockFilter, string][]).map(([key, label]) => (
                  <button
                    key={key}
                    onClick={() => setFilter(key)}
                    className={`px-2.5 py-1 rounded-full text-[12px] font-medium transition-colors ${
                      filter === key
                        ? 'bg-stone-900 text-white'
                        : 'text-stone-500 hover:text-stone-800 hover:bg-stone-100'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="flex items-center gap-2">
                <button
                  onClick={() => setThesisTarget({})}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-[12px] font-bold text-emerald-800 transition-colors"
                >
                  <Feather className="w-3 h-3 text-emerald-600" /> Add thesis
                </button>
                <div className="flex items-center gap-1.5 bg-stone-50 border border-stone-200/80 rounded-lg px-2.5 py-1 focus-within:border-emerald-300 focus-within:bg-white">
                  <Plus className="w-3.5 h-3.5 text-stone-400" />
                  <input
                    value={addTicker}
                    onChange={e => setAddTicker(e.target.value)}
                    onKeyDown={e => e.key === 'Enter' && handleAddTicker()}
                    placeholder="Add ticker"
                    className="w-20 bg-transparent text-[12.5px] uppercase placeholder:normal-case focus:outline-none"
                  />
                  {addTicker.trim() && (
                    <button
                      onClick={() => handleAddTicker()}
                      disabled={addingTicker}
                      className="text-[11.5px] font-bold text-emerald-700 hover:text-emerald-800"
                    >
                      Add
                    </button>
                  )}
                </div>
              </div>
            </div>

            {loading && mySymbols.size === 0 ? (
              <div className="p-4 space-y-2.5 animate-pulse">
                {[0, 1, 2, 3, 4].map(i => <div key={i} className="h-11 bg-stone-100 rounded-xl" />)}
              </div>
            ) : mySymbols.size === 0 ? (
              <div className="p-6 text-center">
                <div className="text-[15px] font-bold text-stone-900">Start with the stocks you care about</div>
                <p className="text-[13.5px] text-stone-500 mt-1 max-w-md mx-auto">
                  Add tickers to watch or sync your brokerage. Write a one-line thesis on your core positions and Finch filters out noise.
                </p>
                <div className="flex flex-wrap items-center justify-center gap-2 mt-4">
                  {QUICK_ADD_SUGGESTIONS.map(sym => (
                    <button
                      key={sym}
                      onClick={() => handleAddTicker(sym)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-stone-200 bg-white hover:border-emerald-300 hover:bg-emerald-50/40 text-[13px] font-semibold text-stone-800 transition-colors"
                    >
                      <Plus className="w-3.5 h-3.5 text-emerald-600" /> {sym}
                    </button>
                  ))}
                </div>
                <button
                  onClick={() => navigateTo({ type: 'portfolio', tab: 'book' })}
                  className="mt-4 inline-flex items-center gap-1.5 px-4 py-2 rounded-full bg-emerald-600 text-white text-[13px] font-bold hover:bg-emerald-700 transition-colors"
                >
                  Connect brokerage
                </button>
              </div>
            ) : stockRows.length === 0 ? (
              <div className="p-6 text-center text-[13.5px] text-stone-500">
                No stocks match this filter.
              </div>
            ) : (
              <div className="divide-y divide-stone-100">
                {stockRows.slice(0, 14).map(row => {
                  const statusMeta = row.thesisStatus ? THESIS_STATUS_META[row.thesisStatus] : null;
                  const isUp = (row.changePct ?? 0) >= 0;
                  return (
                    <div
                      key={row.symbol}
                      onClick={() => openStock(row.symbol)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={e => e.key === 'Enter' && openStock(row.symbol)}
                      className="flex items-center gap-3.5 px-4 sm:px-5 py-2.5 hover:bg-stone-50/90 transition-colors cursor-pointer group"
                    >
                      <TickerLogo symbol={row.symbol} size={30} />

                      {/* Ticker + Held badge + Name */}
                      <div className="w-28 sm:w-36 flex-shrink-0 min-w-0">
                        <div className="flex items-center gap-1.5">
                          <span className="text-[14px] font-bold text-stone-900">{row.symbol}</span>
                          {row.held && (
                            <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] font-bold">
                              Held
                            </span>
                          )}
                        </div>
                        {row.name && (
                          <div className="text-[11.5px] text-stone-400 truncate">{row.name}</div>
                        )}
                      </div>

                      {/* Thesis status & line — quiet ghost action when empty so 44 rows stay calm */}
                      <div className="flex-1 min-w-0 hidden sm:block">
                        {row.thesis ? (
                          <button
                            type="button"
                            onClick={e => {
                              e.stopPropagation();
                              setThesisTarget({ symbol: row.symbol, held: row.held, existing: row.thesis });
                            }}
                            className="flex items-center gap-2 min-w-0 max-w-full text-left group/t"
                          >
                            {statusMeta && (
                              <span
                                className="px-1.5 py-0.5 rounded-md text-[10.5px] font-bold flex-shrink-0"
                                style={{ color: statusMeta.fg, background: statusMeta.bg }}
                              >
                                {row.thesisStatus === 'intact' ? 'Intact' : statusMeta.label}
                              </span>
                            )}
                            <span className="text-[12.5px] text-stone-600 group-hover/t:text-stone-900 truncate">
                              {row.thesis.why}
                            </span>
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={e => {
                              e.stopPropagation();
                              setThesisTarget({ symbol: row.symbol, held: row.held });
                            }}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full border border-transparent group-hover:border-stone-200 hover:!border-emerald-300 hover:!bg-emerald-50 text-[12px] font-medium text-stone-400 hover:!text-emerald-700 transition-colors"
                          >
                            <Plus className="w-3 h-3" /> Thesis
                          </button>
                        )}
                      </div>

                      {/* Earnings date pill if reporting soon */}
                      {row.earnings && (
                        <button
                          onClick={e => {
                            e.stopPropagation();
                            openChatWithPrompt(
                              earningsPreviewPrompt(row.symbol, row.thesis),
                              `${row.symbol} earnings preview`,
                            );
                          }}
                          title={`Reports ${whenLabel(row.earnings.date, row.earnings.time)} — click for preview`}
                          className="hidden md:inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-50 text-amber-800 hover:bg-amber-100 text-[11px] font-semibold flex-shrink-0 transition-colors"
                        >
                          <CalendarDays className="w-3 h-3" />
                          {new Date(`${row.earnings.date}T12:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}
                        </button>
                      )}

                      {/* Price + 1D % */}
                      <div className="text-right flex-shrink-0 min-w-[78px] tabular-nums">
                        <div className="text-[13.5px] font-bold text-slate-900">
                          {row.price != null ? fmtUsd(row.price) : '—'}
                        </div>
                        <span className={`inline-block mt-0.5 px-1.5 py-0.5 rounded-md text-[11px] font-bold ${
                          row.changePct == null
                            ? 'text-slate-400'
                            : isUp
                              ? 'bg-emerald-50 text-emerald-700'
                              : 'bg-rose-50 text-rose-700'
                        }`}>
                          {fmtPct(row.changePct)}
                        </span>
                      </div>
                    </div>
                  );
                })}
                {stockRows.length > 14 && (
                  <button
                    onClick={() => navigateTo({ type: 'portfolio', tab: 'book' })}
                    className="w-full py-2.5 text-center text-[12.5px] font-semibold text-stone-500 hover:text-stone-900 hover:bg-stone-50 transition-colors"
                  >
                    See all {stockRows.length} stocks in Portfolio →
                  </button>
                )}
              </div>
            )}
          </section>

          {/* Right Rail: Upcoming Earnings + Theses + Active Watches */}
          <aside className="space-y-4">
            {/* Open ideas from Finch (only when present) */}
            {openIdeas.length > 0 && (
              <div className="bg-white border border-emerald-200/90 rounded-2xl shadow-[0_1px_3px_rgba(15,23,42,0.06),0_4px_14px_-4px_rgba(15,23,42,0.05)] overflow-hidden">
                <div className="flex items-center justify-between px-4 py-3 border-b border-stone-100">
                  <span className="text-[13.5px] font-bold text-stone-900 flex items-center gap-1.5">
                    <Sparkles className="w-3.5 h-3.5 text-emerald-600" />
                    Finch&apos;s ideas ({openIdeas.length})
                  </span>
                  <button
                    onClick={() => navigateTo({ type: 'portfolio', tab: 'trading' })}
                    className="text-[12px] font-semibold text-emerald-700 hover:underline"
                  >
                    Scorecard →
                  </button>
                </div>
                <div className="divide-y divide-stone-100">
                  {openIdeas.slice(0, 3).map(idea => (
                    <button
                      key={idea.id}
                      onClick={() => openChatWithPrompt(
                        `Walk me through your ${idea.direction} idea on ${idea.symbol}: "${idea.catalyst_summary}". What's the thesis, the bear case, and how would you size it for me?`,
                        `${idea.symbol} idea`,
                      )}
                      className="w-full px-4 py-3 text-left hover:bg-stone-50 transition-colors"
                    >
                      <div className="flex items-center justify-between">
                        <span className="text-[13.5px] font-bold text-stone-900">
                          <span className={idea.direction === 'long' ? 'text-emerald-600' : 'text-rose-500'}>
                            {idea.direction === 'long' ? '▲ ' : '▼ '}
                          </span>
                          {idea.symbol}
                        </span>
                        <ArrowUpRight className="w-3.5 h-3.5 text-stone-400" />
                      </div>
                      <p className="text-[12.5px] text-stone-500 line-clamp-2 mt-0.5">{idea.catalyst_summary}</p>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* Upcoming earnings for your stocks */}
            <div className="bg-white border border-stone-200/90 rounded-2xl shadow-[0_1px_2px_rgba(28,25,23,0.05),0_4px_12px_-4px_rgba(28,25,23,0.06)] overflow-hidden">
              <div className="flex items-center justify-between px-4 py-3 border-b border-stone-100">
                <span className="text-[13.5px] font-bold text-stone-900 flex items-center gap-1.5">
                  <CalendarDays className="w-3.5 h-3.5 text-stone-500" />
                  Upcoming earnings
                </span>
                <button
                  onClick={() => navigateTo({ type: 'portfolio', tab: 'earnings' })}
                  className="text-[12px] font-semibold text-emerald-700 hover:underline"
                >
                  Calendar →
                </button>
              </div>
              {myEarnings.length === 0 ? (
                <div className="px-4 py-3.5 text-[13px] text-stone-500">
                  None of your stocks report in the next two weeks.
                </div>
              ) : (
                <div className="divide-y divide-stone-100">
                  {myEarnings.slice(0, 5).map((e, i) => {
                    const sym = String(e.symbol).toUpperCase();
                    const t = thesisBySymbol.get(sym);
                    return (
                      <div key={`${sym}-${i}`} className="flex items-center gap-2.5 px-4 py-2.5 hover:bg-stone-50 transition-colors">
                        <button onClick={() => openStock(sym, 'earnings')} className="flex-1 min-w-0 text-left">
                          <div className="text-[13.5px] font-bold text-stone-900">{sym}</div>
                          <div className="text-[12px] text-stone-500 truncate">
                            {new Date(`${e.date}T12:00:00`).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' })}
                            {e.time ? ` · ${EARNINGS_SLOT[String(e.time).toLowerCase()] || e.time}` : ''}
                          </div>
                        </button>
                        <button
                          onClick={() => openChatWithPrompt(earningsPreviewPrompt(sym, t), `${sym} earnings preview`)}
                          className="px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 hover:bg-emerald-100 text-[11.5px] font-bold transition-colors flex-shrink-0"
                        >
                          Preview
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* First-thesis nudge card — only shown when the user has 0 theses (when theses exist, they are already inline in Your stocks) */}
            {theses.length === 0 && (
              <div className="bg-white border border-stone-200/90 rounded-2xl shadow-[0_1px_2px_rgba(28,25,23,0.05),0_4px_12px_-4px_rgba(28,25,23,0.06)] overflow-hidden">
                <div className="flex items-center justify-between px-4 py-3 border-b border-stone-100">
                  <span className="text-[13.5px] font-bold text-stone-900 flex items-center gap-1.5">
                    <Feather className="w-3.5 h-3.5 text-emerald-600" />
                    Your theses
                  </span>
                </div>
                <div className="px-4 py-3.5">
                  <p className="text-[12.5px] text-stone-500 leading-relaxed">
                    Start with your top 2–3 positions. One line on why you own them lets Finch ignore noise and flag real thesis breaks.
                  </p>
                  <button
                    onClick={() => setThesisTarget({ symbol: owned[0]?.toUpperCase(), held: owned.length > 0 })}
                    className="mt-2.5 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-emerald-50 hover:bg-emerald-100 text-[12px] font-bold text-emerald-800 transition-colors"
                  >
                    <Feather className="w-3 h-3" />
                    {owned[0] ? `Write ${owned[0].toUpperCase()} thesis` : 'Write first thesis'}
                  </button>
                </div>
              </div>
            )}

            {/* Active checks & check-ins */}
            <div className="bg-white border border-stone-200/90 rounded-2xl shadow-[0_1px_2px_rgba(28,25,23,0.05),0_4px_12px_-4px_rgba(28,25,23,0.06)] overflow-hidden">
              <div className="flex items-center justify-between px-4 py-3 border-b border-stone-100">
                <span className="text-[13.5px] font-bold text-stone-900 flex items-center gap-1.5">
                  <Clock className="w-3.5 h-3.5 text-stone-500" />
                  Finch is watching
                </span>
                <button
                  onClick={() => navigateTo({ type: 'portfolio', tab: 'checks' })}
                  className="text-[12px] font-semibold text-emerald-700 hover:underline"
                >
                  Manage →
                </button>
              </div>
              <div className="px-4 py-3 space-y-2 text-[12.5px]">
                {prefs && (
                  <div className="flex items-center justify-between">
                    <span className="text-stone-600">Morning brief ({prefs.morning_brief_time})</span>
                    <span className={`font-semibold ${prefs.morning_brief_enabled ? 'text-emerald-700' : 'text-stone-400'}`}>
                      {prefs.morning_brief_enabled ? 'On' : 'Off'}
                    </span>
                  </div>
                )}
                {prefs && (
                  <div className="flex items-center justify-between">
                    <span className="text-stone-600">Daily portfolio watch</span>
                    <span className={`font-semibold ${prefs.heartbeat_enabled ? 'text-emerald-700' : 'text-stone-400'}`}>
                      {prefs.heartbeat_enabled ? 'On' : 'Off'}
                    </span>
                  </div>
                )}
                {customChecks.length > 0 ? (
                  <div className="pt-2 border-t border-stone-100 space-y-1.5">
                    {customChecks.slice(0, 3).map(j => (
                      <div key={j.id} className="flex items-center justify-between gap-2">
                        <span className="text-stone-700 font-medium truncate">{j.name}</span>
                        <span className="text-[11.5px] text-stone-400 flex-shrink-0">
                          {j.status === 'paused' ? 'Paused' : j.run_at ? shortWhen(j.run_at) : 'Active'}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <button
                    onClick={() => navigateTo({ type: 'portfolio', tab: 'checks' })}
                    className="w-full pt-2 border-t border-stone-100 text-left text-emerald-700 font-semibold hover:underline"
                  >
                    + Add a custom price or thesis check
                  </button>
                )}
              </div>
            </div>
          </aside>
        </div>
      </div>

      {thesisTarget && (
        <ThesisModal
          symbol={thesisTarget.symbol}
          held={thesisTarget.held}
          existing={thesisTarget.existing}
          onClose={() => setThesisTarget(null)}
          onSaved={handleThesisSaved}
        />
      )}
    </div>
  );
}
