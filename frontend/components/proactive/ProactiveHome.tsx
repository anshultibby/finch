'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Sparkles, ChevronRight, ArrowUp, Plus, Feather, CalendarDays, Clock,
  ArrowUpRight, CheckCircle2, AlertTriangle, Link2,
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
// A functional investor desk built around the thesis-driven loop:
//   1. Finch's Brief — what actually changed for *you*, ranked, zero filler
//   2. Inline Ask bar with contextual starters tied to your own stocks
//   3. Your Stocks & Theses — scannable holdings + watchlist with live quotes,
//      thesis status, and 1-click thesis drafting
//   4. Right rail — Your upcoming earnings (with 1-click thesis-aware preview)
//      and active checks/briefs Finch is running for you.

const PULSE = [
  { symbol: 'SPY', label: 'S&P 500' },
  { symbol: 'QQQ', label: 'Nasdaq' },
  { symbol: 'DIA', label: 'Dow' },
];

const QUICK_ADD_SUGGESTIONS = ['AAPL', 'NVDA', 'MSFT', 'META', 'AMZN'];
const TOGGLED_SYSTEM_JOBS = new Set(['morning_brief', 'heartbeat', 'heartbeat_trigger']);

type BriefItem = {
  key: string;
  action?: boolean;
  verdict?: MoveVerdict;
  thesis?: ThesisStatus;
  title: string;
  body?: string;
  cta?: string;
  onClick: () => void;
};

type StockFilter = 'all' | 'held' | 'needs-thesis' | 'movers';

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
  const [thesisTarget, setThesisTarget] = useState<{ symbol: string; held: boolean; existing?: Thesis | null } | null>(null);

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
    thesesApi.list().then(d => { set(setTheses)(d.theses || []); set(setOwned)(d.owned || []); }).catch(() => {});
    marketApi.getBatchQuotes(PULSE.map(p => p.symbol)).then(rows => {
      if (!Array.isArray(rows)) return;
      const m: Record<string, any> = {};
      rows.forEach((q: any) => { if (q?.symbol) m[q.symbol] = q; });
      set(setPulse)(m);
    }).catch(() => {});

    const from = new Date();
    const to = new Date();
    to.setDate(to.getDate() + 14);

    Promise.all([
      marketApi.getEarnings(ymd(from), ymd(to))
        .then(d => set(setEarnings)(Array.isArray(d) ? d : d?.earnings || []))
        .catch(() => set(setEarnings)([])),
      loadWatchlist(),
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
    marketApi.getBatchQuotes(symbolsKey.split(',').slice(0, 40)).then(rows => {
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

  // Thesis status helper (latest logged check status, defaulting to 'intact' when written)
  const thesisStatusOf = useCallback((t?: Thesis): ThesisStatus | null => {
    if (!t) return null;
    const last = [...(t.log || [])].reverse().find(e => e.status);
    return last?.status || 'intact';
  }, []);

  // Thesis coverage stats for the desk right-side health panel
  const health = useMemo(() => {
    const total = mySymbols.size;
    let covered = 0;
    let intact = 0;
    let attention = 0;
    mySymbols.forEach(sym => {
      const t = thesisBySymbol.get(sym);
      if (t) {
        covered++;
        const st = thesisStatusOf(t);
        if (st === 'weakened' || st === 'broken') attention++;
        else intact++;
      }
    });
    return { total, covered, uncovered: Math.max(0, total - covered), intact, attention };
  }, [mySymbols, thesisBySymbol, thesisStatusOf]);

  // ── The brief: ranked, capped at three, never filler ──
  const brief: BriefItem[] = useMemo(() => {
    const items: BriefItem[] = [];
    if (pending.length > 0) {
      items.push({
        key: 'approvals',
        action: true,
        title: pending.length === 1 ? 'A trade needs your approval' : `${pending.length} trades need your approval`,
        body: pending[0].summary || undefined,
        cta: 'Review',
        onClick: () => navigateTo({ type: 'portfolio', tab: 'trading' }),
      });
    }
    const signals = (recap?.events || [])
      .filter(e => (e.event_type === 'alert' || e.event_type === 'insight') && e.data?.verdict !== 'noise');
    const shift = signals.find(e => e.data?.thesis_status === 'broken' || e.data?.thesis_status === 'weakened')
      || signals.find(e => e.data?.verdict === 'narrative_shift');
    const signal = shift || signals[0];
    const signalItem = signal && {
      key: `evt-${signal.id}`,
      verdict: signal.data?.verdict as MoveVerdict | undefined,
      thesis: (signal.data?.thesis_status || undefined) as ThesisStatus | undefined,
      title: signal.title,
      body: signal.body || undefined,
      onClick: () => (signal.data?.chat_id ? loadChat(String(signal.data.chat_id))
        : signal.data?.symbol ? openStock(String(signal.data.symbol)) : navigateTo({ type: 'portfolio', tab: 'trading' })),
    };
    if (signalItem && shift) items.push(signalItem);

    const soon = myEarnings.find(e => dayDiff(e.date) <= 2);
    if (soon) {
      const t = thesisBySymbol.get(String(soon.symbol).toUpperCase());
      items.push({
        key: `earn-${soon.symbol}`,
        title: `${soon.symbol} reports ${whenLabel(soon.date, soon.time)}`,
        body: t?.breaks
          ? `You said you'd ${t.stance === 'own' ? 'sell' : 'reconsider'} if: ${t.breaks}`
          : 'Want the setup — what the street expects, the implied move, and what it means for you?',
        cta: 'Preview earnings',
        onClick: () => openChatWithPrompt(earningsPreviewPrompt(soon.symbol, t), `${soon.symbol} earnings preview`),
      });
    }
    if (signalItem && !shift) items.push(signalItem);
    if (digest?.narrative && digest.mode !== 'empty') {
      items.push({
        key: 'digest',
        title: digest.mode === 'portfolio' ? 'Your book today' : 'Your watchlist today',
        body: digest.narrative,
        onClick: () => navigateTo({ type: 'portfolio', tab: 'book' }),
      });
    }
    const heldUncovered = owned.find(sym => !thesisBySymbol.has(sym.toUpperCase()));
    const firstUncovered = heldUncovered || (watchlist || []).find(sym => !thesisBySymbol.has(sym.toUpperCase()));
    if (theses.length === 0 && firstUncovered && items.length < 3) {
      items.push({
        key: 'thesis-nudge',
        title: heldUncovered ? `Why do you own ${firstUncovered}?` : `Why are you watching ${firstUncovered}?`,
        body: heldUncovered
          ? 'Write one line on why, and what would make you sell. Every alert on it gets judged against your words.'
          : 'Write one line on why, and what would make you buy. Every alert on it gets judged against your words.',
        cta: 'Write thesis',
        onClick: () => setThesisTarget({ symbol: firstUncovered.toUpperCase(), held: !!heldUncovered }),
      });
    }
    return items.slice(0, 3);
  }, [pending, myEarnings, recap, digest, navigateTo, openChatWithPrompt, loadChat, openStock, thesisBySymbol, theses, watchlist, owned]);

  // Unified scannable table rows: Held + Watchlisted, sorted by priority
  const stockRows = useMemo(() => {
    const syms = Array.from(mySymbols);
    const rank = (sym: string) => {
      const st = thesisStatusOf(thesisBySymbol.get(sym));
      if (st === 'broken') return 0;
      if (st === 'weakened') return 1;
      if (ownedSet.has(sym)) return 2;
      return 3;
    };
    const rows = syms.map(sym => {
      const t = thesisBySymbol.get(sym);
      const q = quotes[sym];
      const st = thesisStatusOf(t);
      const earn = earningsBySymbol.get(sym);
      return {
        symbol: sym,
        name: q?.name,
        price: q?.price,
        changePct: q?.changePct,
        held: ownedSet.has(sym),
        thesis: t,
        thesisStatus: st,
        earnings: earn,
      };
    });
    rows.sort((a, b) => {
      const r = rank(a.symbol) - rank(b.symbol);
      if (r !== 0) return r;
      return Math.abs(b.changePct ?? 0) - Math.abs(a.changePct ?? 0);
    });
    if (filter === 'held') return rows.filter(r => r.held);
    if (filter === 'needs-thesis') return rows.filter(r => !r.thesis);
    if (filter === 'movers') return [...rows].sort((a, b) => Math.abs(b.changePct ?? 0) - Math.abs(a.changePct ?? 0));
    return rows;
  }, [mySymbols, thesisBySymbol, thesisStatusOf, quotes, ownedSet, earningsBySymbol, filter]);

  // Active user-configured recurring checks
  const customChecks = useMemo(
    () => (jobs || []).filter(j => j.status !== 'cancelled' && j.status !== 'done' && !TOGGLED_SYSTEM_JOBS.has(j.system_key || '')),
    [jobs],
  );

  // Contextual ask starters tailored to the user's actual names
  const quickStarters = useMemo(() => {
    const firstUncovered = owned.find(s => !thesisBySymbol.has(s.toUpperCase()))
      || (watchlist || []).find(s => !thesisBySymbol.has(s.toUpperCase()));
    const nextEarn = myEarnings[0];
    const focus = owned[0] || (watchlist || [])[0] || 'NVDA';

    const list: { label: string; prompt: string }[] = [
      {
        label: 'Weekly book review',
        prompt: 'What changed in my portfolio and watchlist this week? Separate routine noise from real narrative shifts, and tell me what deserves attention.',
      },
    ];
    if (nextEarn) {
      const t = thesisBySymbol.get(String(nextEarn.symbol).toUpperCase());
      list.push({
        label: `Preview ${nextEarn.symbol} earnings`,
        prompt: earningsPreviewPrompt(nextEarn.symbol, t),
      });
    }
    if (firstUncovered) {
      list.push({
        label: `Draft ${firstUncovered} thesis`,
        prompt: `Help me write my thesis on ${firstUncovered}. Ask me why I own or watch it and push me to name a concrete, checkable sell trigger. Save it with save_thesis once I confirm.`,
      });
    } else {
      list.push({
        label: `Stress-test ${focus}`,
        prompt: `Give me the strongest bear case against ${focus} right now, backed by numbers from the financials, and check it against my thesis.`,
      });
    }
    return list.slice(0, 3);
  }, [owned, watchlist, myEarnings, thesisBySymbol]);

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

  const darkTag = (b: BriefItem) =>
    b.thesis === 'broken' ? { text: THESIS_STATUS_META.broken.label, color: '#fda4af' }
      : b.thesis === 'weakened' ? { text: THESIS_STATUS_META.weakened.label, color: '#fbbf24' }
        : b.verdict === 'narrative_shift' ? { text: VERDICT_META.narrative_shift.label, color: '#fbbf24' }
          : b.verdict === 'news' ? { text: VERDICT_META.news.label, color: '#7dd3fc' }
            : null;

  return (
    <div className="h-full overflow-y-auto bg-[#fafaf9]">
      <div className="max-w-6xl mx-auto px-5 sm:px-6 pt-5 pb-16">

        {/* ── Finch's Desk: Brief + Thesis Health ───────────────────────── */}
        <section
          data-testid="finch-brief"
          className="relative overflow-hidden rounded-[24px] text-emerald-50 bg-[radial-gradient(120%_130%_at_88%_18%,#0f5a45_0%,#073a2d_42%,#04241c_100%)] shadow-[0_20px_50px_-28px_rgba(4,36,28,0.6)]"
        >
          <div className="grid lg:grid-cols-[minmax(0,1fr)_280px] gap-6 items-start px-6 sm:px-8 pt-7 pb-6">
            {/* Left: Greeting + Finch's ranked brief */}
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                {status && <span className="text-[12.5px] font-medium text-emerald-200/75">{status}</span>}
                {digest?.mode === 'portfolio' && digest.total_value != null ? (
                  <button
                    onClick={() => navigateTo({ type: 'portfolio', tab: 'book' })}
                    className="inline-flex items-center gap-1.5 text-[12.5px] text-emerald-100/90 hover:text-white bg-white/10 hover:bg-white/15 px-2.5 py-0.5 rounded-full tabular-nums transition-colors"
                  >
                    <span>Book {fmtUsd(digest.total_value)}</span>
                    <span className={(digest.day_change_pct ?? 0) >= 0 ? 'text-emerald-300 font-bold' : 'text-rose-300 font-bold'}>
                      {fmtPct(digest.day_change_pct)}
                    </span>
                  </button>
                ) : !loading && owned.length === 0 && mySymbols.size > 0 ? (
                  <button
                    onClick={() => navigateTo({ type: 'portfolio', tab: 'book' })}
                    className="inline-flex items-center gap-1 text-[12px] text-emerald-200/80 hover:text-white bg-white/10 hover:bg-white/15 px-2.5 py-0.5 rounded-full transition-colors"
                  >
                    <Link2 className="w-3 h-3" /> Connect brokerage
                  </button>
                ) : null}
              </div>

              <h1 className="text-[30px] sm:text-[34px] font-bold tracking-tight leading-[1.1] mt-1.5 text-white">
                {greeting()}{firstName ? `, ${firstName}` : ''}
              </h1>

              <div className="mt-5 max-w-[600px]">
                {loading ? (
                  <div className="space-y-2.5 animate-pulse">
                    <div className="h-5 w-4/5 bg-white/10 rounded" />
                    <div className="h-4 w-3/5 bg-white/10 rounded" />
                  </div>
                ) : brief.length === 0 ? (
                  <p className="text-[17px] font-medium leading-snug text-white/95">
                    {mySymbols.size > 0
                      ? `All quiet across your ${mySymbols.size} stock${mySymbols.size === 1 ? '' : 's'}. Nothing threatens your theses right now.`
                      : 'Add a few stocks below or connect a brokerage, write one line on why you own them, and Finch will watch for anything that changes the story.'}
                  </p>
                ) : (
                  brief.map((b, i) => {
                    const tag = darkTag(b);
                    return (
                      <button
                        key={b.key}
                        onClick={b.onClick}
                        className={`block w-full text-left group ${i === 0 ? '' : 'mt-4 pt-4 border-t border-white/10'}`}
                      >
                        {tag && <div className="text-[12px] font-bold mb-0.5" style={{ color: tag.color }}>{tag.text}</div>}
                        <div className={`${i === 0 ? 'text-[19px]' : 'text-[15.5px]'} font-bold tracking-tight leading-snug text-white group-hover:text-emerald-100`}>
                          {b.title}
                        </div>
                        {b.body && (
                          <div className={`${i === 0 ? 'text-[14px]' : 'text-[13.5px]'} text-emerald-50/75 leading-relaxed mt-1 line-clamp-2`}>
                            {b.body}
                          </div>
                        )}
                        {b.cta && (
                          <span className={`inline-block mt-2.5 px-3.5 py-1 rounded-full text-[12.5px] font-bold transition-colors ${
                            b.action
                              ? 'bg-emerald-400 text-emerald-950 group-hover:bg-emerald-300'
                              : 'bg-white/12 text-emerald-50 group-hover:bg-white/20'
                          }`}>
                            {b.cta}
                          </span>
                        )}
                      </button>
                    );
                  })
                )}
              </div>
            </div>

            {/* Right: Thesis Health & Coverage summary (or quick-start when empty) */}
            <div className="rounded-2xl bg-white/[0.07] border border-white/10 p-4 backdrop-blur-sm">
              {health.total === 0 ? (
                <>
                  <div className="text-[12px] font-semibold text-emerald-100/80 flex items-center gap-1.5 mb-2.5">
                    <Feather className="w-3.5 h-3.5 text-emerald-300" /> How Finch works
                  </div>
                  <ol className="space-y-2 text-[12.5px] text-emerald-50/85">
                    <li className="flex items-start gap-2">
                      <span className="w-4 h-4 rounded-full bg-emerald-400/20 text-emerald-200 text-[10.5px] font-bold flex items-center justify-center flex-shrink-0 mt-0.5">1</span>
                      <span>Add stocks below or sync a brokerage</span>
                    </li>
                    <li className="flex items-start gap-2">
                      <span className="w-4 h-4 rounded-full bg-emerald-400/20 text-emerald-200 text-[10.5px] font-bold flex items-center justify-center flex-shrink-0 mt-0.5">2</span>
                      <span>Write one line on why you own each name</span>
                    </li>
                    <li className="flex items-start gap-2">
                      <span className="w-4 h-4 rounded-full bg-emerald-400/20 text-emerald-200 text-[10.5px] font-bold flex items-center justify-center flex-shrink-0 mt-0.5">3</span>
                      <span>Finch ignores noise and alerts when the story shifts</span>
                    </li>
                  </ol>
                </>
              ) : (
                <>
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-[12px] font-semibold text-emerald-100/80 flex items-center gap-1.5">
                      <Feather className="w-3.5 h-3.5 text-emerald-300" /> Thesis coverage
                    </span>
                    <button
                      onClick={() => navigateTo({ type: 'portfolio', tab: 'book' })}
                      className="text-[11.5px] font-semibold text-emerald-200/80 hover:text-white"
                    >
                      View all →
                    </button>
                  </div>

                  <div className="flex items-baseline gap-1.5 tabular-nums">
                    <span className="text-[26px] font-bold text-white leading-none">{health.covered}</span>
                    <span className="text-[13px] text-emerald-100/60">of {health.total} stock{health.total === 1 ? '' : 's'}</span>
                  </div>

                  <div className="h-1.5 rounded-full bg-white/10 overflow-hidden mt-2.5">
                    <div
                      className="h-full rounded-full bg-emerald-400 transition-all duration-500"
                      style={{ width: `${Math.round((health.covered / health.total) * 100)}%` }}
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-2 mt-3.5 text-[12px]">
                    <button
                      onClick={() => setFilter('all')}
                      className="flex items-center gap-1.5 rounded-xl bg-white/[0.06] hover:bg-white/10 px-2.5 py-2 text-left transition-colors"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-300 flex-shrink-0" />
                      <div className="min-w-0">
                        <div className="font-bold text-white tabular-nums">{health.intact}</div>
                        <div className="text-[11px] text-emerald-100/60">Intact</div>
                      </div>
                    </button>
                    <button
                      onClick={() => setFilter(health.attention > 0 ? 'all' : 'needs-thesis')}
                      className="flex items-center gap-1.5 rounded-xl bg-white/[0.06] hover:bg-white/10 px-2.5 py-2 text-left transition-colors"
                    >
                      <AlertTriangle className={`w-3.5 h-3.5 flex-shrink-0 ${health.attention > 0 ? 'text-amber-300' : 'text-emerald-200/60'}`} />
                      <div className="min-w-0">
                        <div className="font-bold text-white tabular-nums">
                          {health.attention > 0 ? health.attention : health.uncovered}
                        </div>
                        <div className="text-[11px] text-emerald-100/60">
                          {health.attention > 0 ? 'Needs review' : 'No thesis'}
                        </div>
                      </div>
                    </button>
                  </div>

                  {!loading && recap?.next_run?.run_at && (
                    <div className="mt-3 pt-3 border-t border-white/10 text-[11.5px] text-emerald-100/60 truncate">
                      Next check: {recap.next_run.name.toLowerCase()} · {shortWhen(recap.next_run.run_at)}
                    </div>
                  )}
                </>
              )}
            </div>
          </div>

          {/* Market pulse footer strip */}
          <div className="flex flex-wrap items-center gap-x-6 gap-y-1.5 px-6 sm:px-8 py-3 border-t border-white/10 bg-black/15 text-[12.5px] text-emerald-100/75 tabular-nums">
            {PULSE.map(p => {
              const chg = pulse[p.symbol]?.changesPercentage;
              return (
                <button
                  key={p.symbol}
                  onClick={() => openStock(p.symbol)}
                  className="hover:text-white transition-colors"
                >
                  {p.label}{' '}
                  <span className={`font-bold ${chg == null ? 'text-emerald-100/40' : chg >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
                    {fmtPct(chg)}
                  </span>
                </button>
              );
            })}
            <button
              onClick={() => navigateTo({ type: 'markets' })}
              className="ml-auto flex items-center gap-1 font-semibold text-emerald-100/80 hover:text-white transition-colors"
            >
              Markets <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </section>

        {/* ── Ask Finch Inline Bar + Contextual Starters ────────────────── */}
        <div className="mt-5">
          <div className="flex items-center gap-2 bg-white border border-stone-200 rounded-2xl pl-4 pr-2 py-2 shadow-sm focus-within:border-emerald-400 transition-colors">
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
          <div className="flex flex-wrap items-center gap-2 mt-2.5">
            {quickStarters.map(s => (
              <button
                key={s.label}
                onClick={() => openChatWithPrompt(s.prompt, s.label)}
                className="inline-flex items-center gap-1 text-[12.5px] font-medium text-stone-600 hover:text-stone-900 bg-white hover:bg-stone-50 border border-stone-200/90 hover:border-stone-300 px-3 py-1 rounded-full transition-colors"
              >
                <span>{s.label}</span>
                <ArrowUpRight className="w-3 h-3 text-stone-400" />
              </button>
            ))}
          </div>
        </div>

        {/* ── Main Functional Workspace: Stocks & Theses + Right Rail ───── */}
        <div className="mt-6 grid lg:grid-cols-[minmax(0,1fr)_320px] gap-6 items-start">

          {/* Left: Your Stocks & Theses (live, scannable, actionable) */}
          <section data-testid="today-stocks-panel" className="bg-white border border-stone-200/80 rounded-2xl overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 sm:px-5 py-3.5 border-b border-stone-100">
              <div className="flex items-center gap-2 flex-wrap">
                <h2 className="text-[15px] font-bold text-stone-900 mr-1">Your stocks</h2>
                {mySymbols.size > 0 && ([
                  ['all', `All (${mySymbols.size})`],
                  ...(owned.length > 0 ? [['held', `Held (${owned.length})`]] : []),
                  ['needs-thesis', `No thesis (${health.uncovered})`],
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

              {/* Quick inline ticker add */}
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

            {loading ? (
              <div className="p-4 space-y-3 animate-pulse">
                {[0, 1, 2, 3].map(i => <div key={i} className="h-12 bg-stone-100 rounded-xl" />)}
              </div>
            ) : mySymbols.size === 0 ? (
              <div className="p-6 text-center">
                <div className="text-[15px] font-bold text-stone-900">Start with the stocks you care about</div>
                <p className="text-[13.5px] text-stone-500 mt-1 max-w-md mx-auto">
                  Add tickers to watch or sync your brokerage. Once you write a one-line thesis, Finch filters out noise and flags only what changes your story.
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
                {filter === 'needs-thesis'
                  ? 'Every stock you track has a thesis. Nice.'
                  : 'No stocks match this filter.'}
              </div>
            ) : (
              <div className="divide-y divide-stone-100">
                {stockRows.slice(0, 12).map(row => {
                  const statusMeta = row.thesisStatus ? THESIS_STATUS_META[row.thesisStatus] : null;
                  const isUp = (row.changePct ?? 0) >= 0;
                  return (
                    <div
                      key={row.symbol}
                      onClick={() => openStock(row.symbol)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={e => e.key === 'Enter' && openStock(row.symbol)}
                      className="flex items-center gap-3.5 px-4 sm:px-5 py-3 hover:bg-stone-50/80 transition-colors cursor-pointer group"
                    >
                      <TickerLogo symbol={row.symbol} size={32} />

                      {/* Ticker + Name + Held badge */}
                      <div className="w-28 sm:w-36 flex-shrink-0 min-w-0">
                        <div className="flex items-center gap-1.5">
                          <span className="text-[14.5px] font-bold text-stone-900">{row.symbol}</span>
                          {row.held && (
                            <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] font-bold">
                              Held
                            </span>
                          )}
                        </div>
                        {row.name && (
                          <div className="text-[12px] text-stone-400 truncate">{row.name}</div>
                        )}
                      </div>

                      {/* Thesis status & line — the core investor signal */}
                      <div className="flex-1 min-w-0 hidden sm:block">
                        {row.thesis ? (
                          <div className="flex items-center gap-2 min-w-0">
                            {statusMeta && (
                              <span
                                className="px-1.5 py-0.5 rounded-md text-[10.5px] font-bold flex-shrink-0"
                                style={{ color: statusMeta.fg, background: statusMeta.bg }}
                              >
                                {row.thesisStatus === 'intact' ? 'Intact' : statusMeta.label}
                              </span>
                            )}
                            <span className="text-[12.5px] text-stone-600 truncate">{row.thesis.why}</span>
                          </div>
                        ) : (
                          <button
                            type="button"
                            onClick={e => {
                              e.stopPropagation();
                              setThesisTarget({ symbol: row.symbol, held: row.held });
                            }}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-emerald-50 hover:bg-emerald-100 text-[12px] font-bold text-emerald-700 transition-colors"
                          >
                            <Feather className="w-3 h-3" /> Write thesis
                          </button>
                        )}
                      </div>

                      {/* Earnings pill if reporting soon */}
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
                      <div className="text-right flex-shrink-0 min-w-[76px] tabular-nums">
                        <div className="text-[14px] font-semibold text-stone-900">
                          {row.price != null ? fmtUsd(row.price) : '—'}
                        </div>
                        <div className={`text-[12px] font-medium ${row.changePct == null ? 'text-stone-400' : isUp ? 'text-emerald-600' : 'text-rose-500'}`}>
                          {fmtPct(row.changePct)}
                        </div>
                      </div>
                    </div>
                  );
                })}
                {stockRows.length > 12 && (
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

          {/* Right Rail: Coming Up Earnings + Active Watches (+ Ideas if any) */}
          <aside className="space-y-4">
            {/* Open ideas from Finch (only when present) */}
            {openIdeas.length > 0 && (
              <div className="bg-white border border-emerald-200/80 rounded-2xl overflow-hidden">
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
            <div className="bg-white border border-stone-200/80 rounded-2xl overflow-hidden">
              <div className="flex items-center justify-between px-4 py-3 border-b border-stone-100">
                <span className="text-[13.5px] font-bold text-stone-900 flex items-center gap-1.5">
                  <CalendarDays className="w-3.5 h-3.5 text-stone-500" />
                  Your upcoming earnings
                </span>
                <button
                  onClick={() => navigateTo({ type: 'portfolio', tab: 'earnings' })}
                  className="text-[12px] font-semibold text-emerald-700 hover:underline"
                >
                  Calendar →
                </button>
              </div>
              {myEarnings.length === 0 ? (
                <div className="px-4 py-4 text-[13px] text-stone-500">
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

            {/* Active checks & check-ins */}
            <div className="bg-white border border-stone-200/80 rounded-2xl overflow-hidden">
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
