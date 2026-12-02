import React, { useCallback, useMemo, useState } from 'react';
import { View, Text, ScrollView, TouchableOpacity, RefreshControl, StyleSheet, KeyboardAvoidingView, Platform } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter, useFocusEffect } from 'expo-router';
import * as Haptics from 'expo-haptics';
import {
  Briefcase, SlidersHorizontal, Bell, Settings, ChevronRight, Search,
  Feather, CalendarDays, LayoutGrid, Plus, Eye, MessageSquare, Zap,
} from 'lucide-react-native';
import { useAuth } from '@/contexts/AuthContext';
import {
  activityApi, insightsApi, marketApi, notificationsApi, pendingTradesApi, watchlistApi, jobsApi, ideasApi, thesesApi,
  type ActivityRecap, type PortfolioDigest, type PendingTradeItem, type ScheduledJob, type TradeIdea, type MoveVerdict,
  VERDICT_META, THESIS_STATUS_META, type ThesisStatus, type Thesis,
} from '@/lib/api';
import { isCacheFresh, touchCache } from '@/hooks/useCachedResource';
import { useStartChat } from '@/hooks/useStartChat';
import { syncBadgeCount } from '@/lib/pushNotifications';
import { COLORS, formatCurrency, formatPct } from '@/lib/constants';
import FinchLogo from '@/components/FinchLogo';
import AskBar from '@/components/chat/AskBar';
import ThesisModal from '@/components/insights/ThesisModal';
import { Skeleton } from '@/components/ui/Skeleton';

// ── Today (Home) ─────────────────────────────────────────────────────────────
// Mirrors the redesigned thesis-driven Web Today workspace:
//   1. Finch's Brief (approvals, thesis shifts, imminent earnings, book digest)
//      + thesis coverage strip
//   2. Your Stocks & Theses (scannable owned + watched list with live quotes,
//      thesis status badges, and 1-tap thesis writing)
//   3. Upcoming Earnings for your stocks (with 1-tap thesis-aware preview)
//   4. Compact destination strip (Portfolio, Screener, Checks, Boards, Chat)
//   5. Quiet market pulse strip + persistent AskBar

const PULSE = [
  { symbol: 'SPY', label: 'S&P 500' },
  { symbol: 'QQQ', label: 'Nasdaq' },
  { symbol: 'DIA', label: 'Dow' },
];

const QUICK_ADD = ['AAPL', 'NVDA', 'MSFT', 'META', 'AMZN'];

type BriefItem = {
  key: string;
  verdict?: MoveVerdict;
  thesis?: ThesisStatus;
  tone: 'action' | 'heads-up' | 'info';
  title: string;
  body?: string;
  cta?: string;
  onPress: () => void;
};

type StockFilter = 'all' | 'held' | 'needs-thesis';
type QuoteRow = { price?: number; changePct?: number; name?: string };

function greeting(d = new Date()) {
  const h = d.getHours();
  if (h < 5) return 'Up late';
  if (h < 12) return 'Good morning';
  if (h < 17) return 'Good afternoon';
  return 'Good evening';
}

function marketStatus(): string {
  try {
    const ny = new Date(new Date().toLocaleString('en-US', { timeZone: 'America/New_York' }));
    const day = ny.getDay();
    const mins = ny.getHours() * 60 + ny.getMinutes();
    if (day === 0 || day === 6) return 'Markets closed';
    if (mins >= 570 && mins < 960) return 'Markets open';
    if (mins >= 240 && mins < 570) return 'Pre-market';
    if (mins >= 960 && mins < 1200) return 'After hours';
    return 'Markets closed';
  } catch {
    return '';
  }
}

function dayDiff(dateStr: string): number {
  const d = new Date(`${dateStr}T12:00:00`);
  const today = new Date();
  today.setHours(12, 0, 0, 0);
  return Math.round((d.getTime() - today.getTime()) / 86_400_000);
}

function whenLabel(dateStr: string, time?: string) {
  const diff = dayDiff(dateStr);
  const day = diff === 0 ? 'today' : diff === 1 ? 'tomorrow' : new Date(`${dateStr}T12:00:00`).toLocaleDateString('en-US', { weekday: 'long' });
  const t = (time || '').toLowerCase();
  const slot = t === 'bmo' ? ' before the open' : t === 'amc' ? ' after the close' : '';
  return `${day}${slot}`;
}

function earningsPreviewPrompt(sym: string, thesis?: Thesis) {
  const base = `Give me an earnings preview for ${sym}: consensus EPS and revenue, the options-implied move, the 2-3 things that will decide the reaction, and what it means for my position or watchlist interest. Take a stance.`;
  return thesis
    ? `${base} My thesis: "${thesis.why}". I said I'd be wrong if: "${thesis.breaks || 'not stated'}". Tell me exactly what in this report would confirm or break it.`
    : base;
}

export default function HomeScreen() {
  const { user } = useAuth();
  const router = useRouter();
  const startChat = useStartChat();

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [unread, setUnread] = useState(0);
  const [pending, setPending] = useState<PendingTradeItem[]>([]);
  const [recap, setRecap] = useState<ActivityRecap | null>(null);
  const [digest, setDigest] = useState<PortfolioDigest | null>(null);
  const [earnings, setEarnings] = useState<any[] | null>(null);
  const [watchlist, setWatchlist] = useState<string[] | null>(null);
  const [jobs, setJobs] = useState<ScheduledJob[] | null>(null);
  const [theses, setTheses] = useState<Thesis[]>([]);
  const [owned, setOwned] = useState<string[]>([]);
  const [ideas, setIdeas] = useState<TradeIdea[]>([]);
  const [pulse, setPulse] = useState<Record<string, any>>({});
  const [quotes, setQuotes] = useState<Record<string, QuoteRow>>({});
  const [filter, setFilter] = useState<StockFilter>('all');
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

  const fetchQuotesFor = useCallback((syms: string[]) => {
    if (!syms.length) return;
    marketApi.getBatchQuotes(syms.slice(0, 30)).then(rows => {
      if (!Array.isArray(rows)) return;
      const m: Record<string, QuoteRow> = {};
      rows.forEach((q: any) => {
        if (q?.symbol) {
          m[q.symbol.toUpperCase()] = { price: q.price, changePct: q.changesPercentage, name: q.name };
        }
      });
      setQuotes(prev => ({ ...prev, ...m }));
    }).catch(() => {});
  }, []);

  const load = useCallback(async () => {
    const core: Promise<unknown>[] = [
      marketApi.getEarnings().then(d => setEarnings(Array.isArray(d) ? d : d?.earnings || [])).catch(() => setEarnings([])),
    ];
    marketApi.getBatchQuotes(PULSE.map(p => p.symbol)).then(rows => {
      if (!Array.isArray(rows)) return;
      const m: Record<string, any> = {};
      rows.forEach((q: any) => { if (q?.symbol) m[q.symbol] = q; });
      setPulse(m);
    }).catch(() => {});

    if (user) {
      let wlSyms: string[] = [];
      let ownedSyms: string[] = [];
      core.push(
        pendingTradesApi.list().then(d => setPending(
          (d.pending_trades || []).filter(t => !t.expires_at || new Date(t.expires_at).getTime() > Date.now())
        )).catch(() => {}),
        watchlistApi.getWatchlist(user.id).then(d => {
          const raw = d.symbols || d.watchlist || [];
          wlSyms = raw.map((i: any) => (typeof i === 'string' ? i : i.symbol)).filter(Boolean).map((s: string) => s.toUpperCase());
          setWatchlist(wlSyms);
        }).catch(() => setWatchlist([])),
        thesesApi.list().then(d => {
          setTheses(d.theses || []);
          ownedSyms = (d.owned || []).map((s: string) => s.toUpperCase());
          setOwned(ownedSyms);
        }).catch(() => {}),
      );
      insightsApi.getPortfolioDigest(user.id).then(setDigest).catch(() => {});
      activityApi.getRecap().then(setRecap).catch(() => {});
      jobsApi.list().then(d => setJobs(d.jobs || [])).catch(() => setJobs([]));
      ideasApi.list(20).then(d => setIdeas(d.ideas || [])).catch(() => {});
      notificationsApi.getUnreadCount().then(d => {
        const n = d.unread_count || 0;
        setUnread(n);
        syncBadgeCount(n);
      }).catch(() => {});

      await Promise.all(core);
      const merged = Array.from(new Set([...ownedSyms, ...wlSyms]));
      fetchQuotesFor(merged);
    } else {
      await Promise.all(core);
    }
    setLoading(false);
  }, [user, fetchQuotesFor]);

  useFocusEffect(useCallback(() => {
    const key = `home:${user?.id ?? 'guest'}`;
    if (!isCacheFresh(key, 60_000)) load().then(() => touchCache(key));
    else if (user) {
      pendingTradesApi.list().then(d => setPending(
        (d.pending_trades || []).filter(t => !t.expires_at || new Date(t.expires_at).getTime() > Date.now())
      )).catch(() => {});
    }
  }, [user, load]));

  const onRefresh = useCallback(async () => {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }, [load]);

  const ownedSet = useMemo(() => new Set(owned.map(x => x.toUpperCase())), [owned]);
  const mySymbols = useMemo(() => {
    const s = new Set<string>();
    owned.forEach(x => s.add(x.toUpperCase()));
    (watchlist || []).forEach(x => s.add(x.toUpperCase()));
    (digest?.movers || []).forEach(m => s.add(m.symbol.toUpperCase()));
    return s;
  }, [watchlist, digest, owned]);

  const myEarnings = useMemo(
    () => (earnings || [])
      .filter(e => e?.symbol && mySymbols.has(String(e.symbol).toUpperCase()))
      .filter(e => { const d = dayDiff(e.date || e.reportDate); return d >= 0 && d <= 14; })
      .sort((a, b) => String(a.date || a.reportDate).localeCompare(String(b.date || b.reportDate))),
    [earnings, mySymbols],
  );

  const thesisBySymbol = useMemo(() => new Map(theses.map(t => [t.symbol.toUpperCase(), t])), [theses]);
  const openIdeas = ideas.filter(i => i.status === 'proposed' && i.outcome === 'pending');

  const thesisStatusOf = useCallback((t?: Thesis): ThesisStatus | null => {
    if (!t) return null;
    const last = [...(t.log || [])].reverse().find(e => e.status);
    return last?.status || 'intact';
  }, []);

  const coveredCount = useMemo(() => {
    let n = 0;
    mySymbols.forEach(s => { if (thesisBySymbol.has(s)) n++; });
    return n;
  }, [mySymbols, thesisBySymbol]);

  const stockRows = useMemo(() => {
    const rank = (sym: string) => {
      const st = thesisStatusOf(thesisBySymbol.get(sym));
      if (st === 'broken') return 0;
      if (st === 'weakened') return 1;
      if (ownedSet.has(sym)) return 2;
      return 3;
    };
    const rows = Array.from(mySymbols).map(sym => {
      const t = thesisBySymbol.get(sym);
      const q = quotes[sym];
      return {
        symbol: sym,
        price: q?.price,
        changePct: q?.changePct,
        held: ownedSet.has(sym),
        thesis: t,
        status: thesisStatusOf(t),
      };
    });
    rows.sort((a, b) => {
      const r = rank(a.symbol) - rank(b.symbol);
      if (r !== 0) return r;
      return Math.abs(b.changePct ?? 0) - Math.abs(a.changePct ?? 0);
    });
    if (filter === 'held') return rows.filter(r => r.held);
    if (filter === 'needs-thesis') return rows.filter(r => !r.thesis);
    return rows;
  }, [mySymbols, thesisBySymbol, thesisStatusOf, quotes, ownedSet, filter]);

  const brief: BriefItem[] = useMemo(() => {
    if (!user) return [];
    const items: BriefItem[] = [];
    if (pending.length > 0) {
      items.push({
        key: 'approvals',
        tone: 'action',
        title: pending.length === 1 ? 'A trade needs your approval' : `${pending.length} trades need your approval`,
        body: pending[0].summary || undefined,
        cta: 'Review',
        onPress: () => router.push('/trader'),
      });
    }
    const signals = (recap?.events || [])
      .filter(e => {
        const t = (e.title || '').toLowerCase();
        const isHousekeeping = t.includes('stood down') || t.includes('paused for inactivity') || t.includes('automations paused');
        return (e.event_type === 'alert' || e.event_type === 'insight') && e.data?.verdict !== 'noise' && !isHousekeeping;
      });
    const shift = signals.find(e => e.data?.thesis_status === 'broken' || e.data?.thesis_status === 'weakened')
      || signals.find(e => e.data?.verdict === 'narrative_shift');
    const signal = shift || signals[0];
    const signalItem: BriefItem | undefined = signal && {
      key: `evt-${signal.id}`,
      tone: shift ? 'action' : 'heads-up',
      verdict: signal.data?.verdict as MoveVerdict | undefined,
      thesis: (signal.data?.thesis_status || undefined) as ThesisStatus | undefined,
      title: signal.title,
      body: signal.body || undefined,
      onPress: () => (signal.data?.chat_id ? router.push(`/(tabs)/chat/${signal.data.chat_id}`)
        : signal.data?.symbol ? router.push(`/stock/${signal.data.symbol}`) : router.push('/activity')),
    };
    if (signalItem && shift) items.push(signalItem);

    const soon = myEarnings.find(e => dayDiff(e.date || e.reportDate) <= 2);
    if (soon) {
      const t = thesisBySymbol.get(String(soon.symbol).toUpperCase());
      items.push({
        key: `earn-${soon.symbol}`,
        tone: 'heads-up',
        title: `${soon.symbol} reports ${whenLabel(soon.date || soon.reportDate, soon.time)}`,
        body: t?.breaks
          ? `You said you'd ${t.stance === 'own' ? 'sell' : 'reconsider'} if: ${t.breaks}`
          : 'Want the setup — what the street expects, the implied move, and what it means for you?',
        cta: 'Preview earnings',
        onPress: () => startChat(earningsPreviewPrompt(soon.symbol, t)),
      });
    }
    if (signalItem && !shift) items.push(signalItem);
    if (digest?.narrative && digest.mode !== 'empty') {
      items.push({
        key: 'digest',
        tone: 'info',
        title: digest.mode === 'portfolio' ? 'Your book today' : 'Your watchlist today',
        body: digest.narrative,
        onPress: () => router.push(digest.mode === 'portfolio' ? '/portfolio' : '/watching'),
      });
    }
    const heldUncovered = owned.find(sym => !thesisBySymbol.has(sym.toUpperCase()));
    const firstUncovered = heldUncovered || (watchlist || []).find(sym => !thesisBySymbol.has(sym.toUpperCase()));
    if (theses.length === 0 && firstUncovered && items.length < 3) {
      items.push({
        key: 'thesis-nudge',
        tone: 'info',
        title: heldUncovered ? `Why do you own ${firstUncovered}?` : `Why are you watching ${firstUncovered}?`,
        body: heldUncovered
          ? 'Write one line on why, and what would make you sell. Every alert on it gets judged against your words.'
          : 'Write one line on why, and what would make you buy. Every alert on it gets judged against your words.',
        cta: 'Write thesis',
        onPress: () => setThesisTarget({ symbol: firstUncovered.toUpperCase(), held: !!heldUncovered }),
      });
    }
    return items.slice(0, 3);
  }, [user, pending, myEarnings, recap, digest, router, startChat, thesisBySymbol, theses, watchlist, owned]);

  const quickAddStock = async (sym: string) => {
    if (!user) return;
    Haptics.selectionAsync();
    await watchlistApi.addSymbol(user.id, sym).catch(() => {});
    load();
  };

  const firstName = (user?.user_metadata?.full_name || user?.user_metadata?.name || '').split(' ')[0];
  const status = marketStatus();

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <ScrollView
          contentContainerStyle={[styles.scroll, { maxWidth: 760, alignSelf: 'center', width: '100%' }]}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={COLORS.gray400} />}
          showsVerticalScrollIndicator={false}
          keyboardShouldPersistTaps="handled"
        >
          {/* Header */}
          <View style={styles.header}>
            <View style={{ flex: 1 }}>
              {status ? <Text style={styles.status}>{status}</Text> : null}
              <Text style={styles.hello}>{greeting()}{firstName ? `, ${firstName}` : ''}</Text>
            </View>
            <TouchableOpacity onPress={() => router.push('/research')} style={styles.iconBtn} activeOpacity={0.7} accessibilityLabel="Search stocks">
              <Search size={20} color={COLORS.gray500} />
            </TouchableOpacity>
            {user && (
              <TouchableOpacity onPress={() => router.push('/notifications')} style={styles.iconBtn} activeOpacity={0.7} accessibilityLabel="Notifications">
                <Bell size={20} color={COLORS.gray500} />
                {unread > 0 && (
                  <View style={styles.badge}><Text style={styles.badgeText}>{unread > 9 ? '9+' : unread}</Text></View>
                )}
              </TouchableOpacity>
            )}
            <TouchableOpacity
              onPress={() => router.push(user ? '/settings' : '/(auth)/login')}
              style={styles.iconBtn}
              activeOpacity={0.7}
              accessibilityLabel={user ? 'Settings' : 'Sign in'}
            >
              <Settings size={20} color={COLORS.gray500} />
            </TouchableOpacity>
          </View>

          {/* Compact navigation chips — direct access without a 6-card launcher */}
          <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.navStrip}>
            <NavChip icon={Briefcase} label="Portfolio" onPress={() => router.push('/portfolio')} />
            <NavChip icon={Eye} label="Theses & Checks" onPress={() => router.push('/watching')} />
            <NavChip icon={SlidersHorizontal} label="Screener" onPress={() => router.push('/screener')} />
            <NavChip icon={CalendarDays} label="Earnings" onPress={() => router.push('/calendar')} />
            <NavChip icon={LayoutGrid} label="Boards" onPress={() => router.push('/widgets')} />
            <NavChip icon={MessageSquare} label="Chats" badge={openIdeas.length || undefined} onPress={() => router.push('/(tabs)/chat')} />
            {pending.length > 0 && (
              <NavChip icon={Zap} label={`${pending.length} approval${pending.length > 1 ? 's' : ''}`} accent onPress={() => router.push('/trader')} />
            )}
          </ScrollView>

          {/* Book strip */}
          {user && digest?.mode === 'portfolio' && digest.total_value != null && (
            <TouchableOpacity onPress={() => router.push('/portfolio')} activeOpacity={0.8} style={styles.book}>
              <View>
                <Text style={styles.bookLabel}>Your book · {coveredCount}/{mySymbols.size} with thesis</Text>
                <Text style={styles.bookValue}>{formatCurrency(digest.total_value)}</Text>
              </View>
              <View style={{ alignItems: 'flex-end' }}>
                <Text style={[styles.bookChange, { color: (digest.day_change_pct ?? 0) >= 0 ? COLORS.emerald : COLORS.red }]}>
                  {formatPct(digest.day_change_pct)}
                </Text>
                <Text style={styles.bookSub}>today</Text>
              </View>
            </TouchableOpacity>
          )}

          {/* Finch's Brief */}
          {!user ? (
            <View style={styles.guest}>
              <Text style={styles.guestTitle}>Finch watches your stocks against your thesis.</Text>
              <Text style={styles.guestBody}>
                Write one line on why you own each company. Finch reads the news, earnings, and filings — and tells you only when the story changes.
              </Text>
              <TouchableOpacity onPress={() => router.push('/(auth)/login')} style={styles.guestBtn} activeOpacity={0.85}>
                <Text style={styles.guestBtnText}>Get started</Text>
              </TouchableOpacity>
            </View>
          ) : (
            <View style={styles.brief}>
              <View style={styles.briefMark}><FinchLogo size={26} /></View>
              <View style={{ flex: 1 }}>
                {loading ? (
                  <View style={{ gap: 8, paddingTop: 4 }}>
                    <Skeleton width={'85%' as any} height={16} radius={4} />
                    <Skeleton width={'60%' as any} height={14} radius={4} />
                  </View>
                ) : brief.length === 0 ? (
                  <Text style={styles.quiet}>
                    {mySymbols.size > 0
                      ? `All quiet across your ${mySymbols.size} stock${mySymbols.size === 1 ? '' : 's'}. Nothing threatens your theses right now.`
                      : 'Add a few stocks below or connect a brokerage, write one line on why you own them, and Finch will watch for anything that changes the story.'}
                  </Text>
                ) : (
                  brief.map((b, i) => (
                    <TouchableOpacity key={b.key} onPress={b.onPress} activeOpacity={0.7} style={[styles.briefItem, i > 0 && styles.briefDivider]}>
                      {b.thesis && b.thesis !== 'intact' ? (
                        <Text style={[styles.tag, { color: THESIS_STATUS_META[b.thesis].fg }]}>{THESIS_STATUS_META[b.thesis].label}</Text>
                      ) : b.verdict && b.verdict !== 'noise' ? (
                        <Text style={[styles.tag, { color: VERDICT_META[b.verdict].fg }]}>{VERDICT_META[b.verdict].label}</Text>
                      ) : null}
                      <Text style={styles.briefTitle}>{b.title}</Text>
                      {b.body ? <Text style={styles.briefBody} numberOfLines={3}>{b.body}</Text> : null}
                      {b.cta ? (
                        <View style={[styles.cta, b.tone === 'action' && styles.ctaAction]}>
                          <Text style={[styles.ctaText, b.tone === 'action' && { color: '#fff' }]}>{b.cta}</Text>
                        </View>
                      ) : null}
                    </TouchableOpacity>
                  ))
                )}
                {!loading && recap?.next_run?.run_at && (
                  <Text style={styles.nextRun}>
                    Next check: {recap.next_run.name.toLowerCase()}, {new Date(recap.next_run.run_at).toLocaleString('en-US', { weekday: 'short', hour: 'numeric', minute: '2-digit' })}
                  </Text>
                )}
              </View>
            </View>
          )}

          {/* Your Stocks & Theses — the functional core */}
          {user && (
            <View style={{ marginBottom: 16 }}>
              <View style={styles.sectionHead}>
                <Text style={styles.sectionTitle}>Your stocks</Text>
                <TouchableOpacity onPress={() => router.push('/watching')} activeOpacity={0.6}>
                  <Text style={styles.sectionLink}>Manage →</Text>
                </TouchableOpacity>
              </View>

              {mySymbols.size > 0 && (
                <View style={styles.filterRow}>
                  {([
                    ['all', `All (${mySymbols.size})`],
                    ...(owned.length > 0 ? [['held', `Held (${owned.length})`]] : []),
                    ['needs-thesis', `No thesis (${Math.max(0, mySymbols.size - coveredCount)})`],
                  ] as [StockFilter, string][]).map(([k, label]) => (
                    <TouchableOpacity
                      key={k}
                      onPress={() => { Haptics.selectionAsync(); setFilter(k); }}
                      style={[styles.filterPill, filter === k && styles.filterPillOn]}
                    >
                      <Text style={[styles.filterPillText, filter === k && styles.filterPillTextOn]}>{label}</Text>
                    </TouchableOpacity>
                  ))}
                </View>
              )}

              <View style={styles.card}>
                {mySymbols.size === 0 ? (
                  <View style={{ padding: 16 }}>
                    <Text style={styles.emptyTitle}>Pick a few stocks to track</Text>
                    <Text style={styles.emptySub}>Tap to start watching, or connect your brokerage in Portfolio.</Text>
                    <View style={styles.quickRow}>
                      {QUICK_ADD.map(sym => (
                        <TouchableOpacity key={sym} onPress={() => quickAddStock(sym)} style={styles.quickChip} activeOpacity={0.7}>
                          <Plus size={13} color={COLORS.emerald} />
                          <Text style={styles.quickChipText}>{sym}</Text>
                        </TouchableOpacity>
                      ))}
                    </View>
                  </View>
                ) : stockRows.length === 0 ? (
                  <Text style={styles.emptyRow}>
                    {filter === 'needs-thesis' ? 'Every stock you track has a thesis.' : 'No stocks match this filter.'}
                  </Text>
                ) : (
                  stockRows.slice(0, 10).map((r, i) => {
                    const meta = r.status ? THESIS_STATUS_META[r.status] : null;
                    const isUp = (r.changePct ?? 0) >= 0;
                    return (
                      <TouchableOpacity
                        key={r.symbol}
                        onPress={() => router.push(`/stock/${r.symbol}`)}
                        activeOpacity={0.65}
                        style={[styles.stockRow, i > 0 && styles.rowDivider]}
                      >
                        <View style={{ flex: 1, minWidth: 0 }}>
                          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                            <Text style={styles.stockSym}>{r.symbol}</Text>
                            {r.held && <View style={styles.heldTag}><Text style={styles.heldTagText}>Held</Text></View>}
                            {meta && (
                              <View style={[styles.statusTag, { backgroundColor: meta.bg }]}>
                                <Text style={[styles.statusTagText, { color: meta.fg }]}>
                                  {r.status === 'intact' ? 'Intact' : meta.label}
                                </Text>
                              </View>
                            )}
                          </View>
                          {r.thesis ? (
                            <Text style={styles.thesisLine} numberOfLines={1}>{r.thesis.why}</Text>
                          ) : (
                            <TouchableOpacity
                              onPress={() => setThesisTarget({ symbol: r.symbol, held: r.held })}
                              hitSlop={{ top: 6, bottom: 6, left: 4, right: 12 }}
                              style={{ flexDirection: 'row', alignItems: 'center', gap: 4, marginTop: 3, alignSelf: 'flex-start', backgroundColor: '#ecfdf5', paddingHorizontal: 8, paddingVertical: 2, borderRadius: 999 }}
                              activeOpacity={0.7}
                            >
                              <Feather size={11} color="#047857" />
                              <Text style={styles.writeThesis}>Write thesis</Text>
                            </TouchableOpacity>
                          )}
                        </View>
                        <View style={{ alignItems: 'flex-end', marginLeft: 10 }}>
                          <Text style={styles.stockPrice}>{r.price != null ? formatCurrency(r.price) : '—'}</Text>
                          <Text style={[styles.stockChg, { color: r.changePct == null ? COLORS.gray400 : isUp ? COLORS.emerald : COLORS.red }]}>
                            {r.changePct == null ? '—' : formatPct(r.changePct)}
                          </Text>
                        </View>
                      </TouchableOpacity>
                    );
                  })
                )}
              </View>
            </View>
          )}

          {/* Upcoming earnings for your stocks */}
          {user && myEarnings.length > 0 && (
            <View style={{ marginBottom: 16 }}>
              <View style={styles.sectionHead}>
                <Text style={styles.sectionTitle}>Your upcoming earnings</Text>
                <TouchableOpacity onPress={() => router.push('/calendar')} activeOpacity={0.6}>
                  <Text style={styles.sectionLink}>Calendar →</Text>
                </TouchableOpacity>
              </View>
              <View style={styles.card}>
                {myEarnings.slice(0, 4).map((e, i) => {
                  const sym = String(e.symbol).toUpperCase();
                  const dt = e.date || e.reportDate;
                  const t = thesisBySymbol.get(sym);
                  return (
                    <View key={`${sym}-${i}`} style={[styles.stockRow, i > 0 && styles.rowDivider]}>
                      <TouchableOpacity onPress={() => router.push(`/stock/${sym}`)} style={{ flex: 1 }} activeOpacity={0.7}>
                        <Text style={styles.stockSym}>{sym}</Text>
                        <Text style={styles.thesisLine}>
                          {new Date(`${dt}T12:00:00`).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' })}
                        </Text>
                      </TouchableOpacity>
                      <TouchableOpacity
                        onPress={() => startChat(earningsPreviewPrompt(sym, t))}
                        style={styles.previewBtn}
                        activeOpacity={0.75}
                      >
                        <Text style={styles.previewBtnText}>Preview</Text>
                      </TouchableOpacity>
                    </View>
                  );
                })}
              </View>
            </View>
          )}

          {/* Market line — a glance; tap for full markets */}
          <TouchableOpacity onPress={() => router.push('/markets')} activeOpacity={0.6} style={styles.pulse}>
            {PULSE.map(p => {
              const chg = pulse[p.symbol]?.changesPercentage;
              return (
                <Text key={p.symbol} style={styles.pulseItem}>
                  {p.label}{' '}
                  <Text style={{ color: chg == null ? COLORS.gray400 : chg >= 0 ? COLORS.emerald : COLORS.red, fontFamily: 'DMSans-Bold' }}>
                    {chg == null ? '—' : formatPct(chg)}
                  </Text>
                </Text>
              );
            })}
            <View style={{ marginLeft: 'auto' }}><ChevronRight size={15} color={COLORS.gray400} /></View>
          </TouchableOpacity>
        </ScrollView>

        <AskBar placeholder="Ask Finch about your holdings or a thesis…" />
      </KeyboardAvoidingView>

      <ThesisModal
        visible={!!thesisTarget}
        symbol={thesisTarget?.symbol}
        held={thesisTarget?.held}
        existing={thesisTarget?.existing}
        onClose={() => setThesisTarget(null)}
        onSaved={handleThesisSaved}
      />
    </SafeAreaView>
  );
}

function NavChip({ icon: Icon, label, badge, accent, onPress }: {
  icon: React.ComponentType<{ size?: number; color?: string; strokeWidth?: number }>;
  label: string;
  badge?: number;
  accent?: boolean;
  onPress: () => void;
}) {
  return (
    <TouchableOpacity
      onPress={() => { Haptics.selectionAsync(); onPress(); }}
      activeOpacity={0.7}
      style={[styles.navChip, accent && styles.navChipAccent]}
    >
      <Icon size={14} color={accent ? '#047857' : '#57534e'} strokeWidth={2} />
      <Text style={[styles.navChipText, accent && styles.navChipTextAccent]}>{label}</Text>
      {badge ? <View style={styles.navChipDot}><Text style={styles.navChipDotText}>{badge}</Text></View> : null}
    </TouchableOpacity>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: '#fafaf9' },
  scroll: { paddingHorizontal: 16, paddingBottom: 24 },
  header: { flexDirection: 'row', alignItems: 'center', paddingTop: 8, paddingBottom: 10 },
  status: { fontFamily: 'DMSans-Medium', fontSize: 12, color: COLORS.gray500 },
  hello: { fontFamily: 'DMSans-Bold', fontSize: 28, color: '#1c1917', letterSpacing: -0.7, marginTop: 2 },
  iconBtn: { width: 38, height: 38, alignItems: 'center', justifyContent: 'center' },
  badge: { position: 'absolute', top: 4, right: 3, minWidth: 16, height: 16, borderRadius: 8, backgroundColor: COLORS.red, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 3 },
  badgeText: { color: '#fff', fontSize: 9.5, fontFamily: 'DMSans-Bold' },

  navStrip: { gap: 8, paddingBottom: 14 },
  navChip: { flexDirection: 'row', alignItems: 'center', gap: 6, backgroundColor: '#fff', borderWidth: 1, borderColor: '#e7e5e4', borderRadius: 999, paddingHorizontal: 12, paddingVertical: 7 },
  navChipAccent: { backgroundColor: '#ecfdf5', borderColor: '#a7f3d0' },
  navChipText: { fontFamily: 'DMSans-Medium', fontSize: 13, color: '#292524' },
  navChipTextAccent: { fontFamily: 'DMSans-Bold', color: '#047857' },
  navChipDot: { minWidth: 16, height: 16, borderRadius: 8, backgroundColor: '#10b981', alignItems: 'center', justifyContent: 'center', paddingHorizontal: 4 },
  navChipDotText: { color: '#fff', fontSize: 10, fontFamily: 'DMSans-Bold' },

  book: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end', backgroundColor: '#fff', borderRadius: 16, borderWidth: 1, borderColor: COLORS.gray100, paddingHorizontal: 16, paddingVertical: 14, marginBottom: 12 },
  bookLabel: { fontFamily: 'DMSans-Medium', fontSize: 12, color: COLORS.gray500 },
  bookValue: { fontFamily: 'DMSans-Bold', fontSize: 24, color: COLORS.gray900, letterSpacing: -0.5, marginTop: 2, fontVariant: ['tabular-nums'] },
  bookChange: { fontFamily: 'DMSans-Bold', fontSize: 16, fontVariant: ['tabular-nums'] },
  bookSub: { fontFamily: 'DMSans', fontSize: 11.5, color: COLORS.gray400 },

  brief: { flexDirection: 'row', gap: 12, backgroundColor: '#fff', borderRadius: 20, padding: 16, marginBottom: 18,
    shadowColor: '#1c1917', shadowOpacity: 0.05, shadowRadius: 14, shadowOffset: { width: 0, height: 4 }, elevation: 2 },
  briefMark: { paddingTop: 2 },
  briefItem: { paddingVertical: 8 },
  briefDivider: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: '#e7e5e4' },
  tag: { fontFamily: 'DMSans-Bold', fontSize: 12, marginBottom: 2 },
  briefTitle: { fontFamily: 'DMSans-Bold', fontSize: 16.5, color: '#1c1917', lineHeight: 22, letterSpacing: -0.2 },
  briefBody: { fontFamily: 'DMSans', fontSize: 14, color: '#57534e', lineHeight: 20, marginTop: 3 },
  cta: { alignSelf: 'flex-start', paddingHorizontal: 13, paddingVertical: 6, borderRadius: 999, backgroundColor: '#ecfdf5', marginTop: 9 },
  ctaAction: { backgroundColor: COLORS.emerald },
  ctaText: { fontFamily: 'DMSans-Bold', fontSize: 12.5, color: '#047857' },
  quiet: { fontFamily: 'DMSans-Medium', fontSize: 15.5, color: '#1c1917', lineHeight: 22, paddingVertical: 4 },
  nextRun: { fontFamily: 'DMSans', fontSize: 12, color: '#a8a29e', marginTop: 8 },

  guest: { backgroundColor: '#fff', borderRadius: 18, borderWidth: 1, borderColor: '#d1fae5', padding: 18, marginBottom: 14 },
  guestTitle: { fontFamily: 'DMSans-Bold', fontSize: 18, color: COLORS.gray900, lineHeight: 24, letterSpacing: -0.3 },
  guestBody: { fontFamily: 'DMSans', fontSize: 14, color: COLORS.gray500, lineHeight: 20, marginTop: 6 },
  guestBtn: { alignSelf: 'flex-start', backgroundColor: COLORS.emerald, borderRadius: 999, paddingHorizontal: 18, paddingVertical: 10, marginTop: 14 },
  guestBtnText: { color: '#fff', fontFamily: 'DMSans-Bold', fontSize: 14 },

  sectionHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 },
  sectionTitle: { fontFamily: 'DMSans-Bold', fontSize: 15.5, color: '#1c1917' },
  sectionLink: { fontFamily: 'DMSans-Bold', fontSize: 13, color: '#047857' },

  filterRow: { flexDirection: 'row', gap: 6, marginBottom: 10 },
  filterPill: { paddingHorizontal: 10, paddingVertical: 5, borderRadius: 999, backgroundColor: '#f5f5f4' },
  filterPillOn: { backgroundColor: '#1c1917' },
  filterPillText: { fontFamily: 'DMSans-Medium', fontSize: 12, color: '#57534e' },
  filterPillTextOn: { color: '#fff' },

  card: { backgroundColor: '#fff', borderRadius: 18, borderWidth: StyleSheet.hairlineWidth, borderColor: '#e7e5e4', overflow: 'hidden' },
  stockRow: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 14, paddingVertical: 12 },
  rowDivider: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: '#f5f5f4' },
  stockSym: { fontFamily: 'DMSans-Bold', fontSize: 15, color: '#1c1917' },
  heldTag: { backgroundColor: '#ecfdf5', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 5 },
  heldTagText: { fontFamily: 'DMSans-Bold', fontSize: 10, color: '#047857' },
  statusTag: { paddingHorizontal: 6, paddingVertical: 2, borderRadius: 5 },
  statusTagText: { fontFamily: 'DMSans-Bold', fontSize: 10 },
  thesisLine: { fontFamily: 'DMSans', fontSize: 12.5, color: '#78716c', marginTop: 2 },
  writeThesis: { fontFamily: 'DMSans-Bold', fontSize: 12, color: '#047857' },
  stockPrice: { fontFamily: 'DMSans-Bold', fontSize: 14, color: '#1c1917', fontVariant: ['tabular-nums'] },
  stockChg: { fontFamily: 'DMSans-Medium', fontSize: 12, fontVariant: ['tabular-nums'], marginTop: 1 },

  previewBtn: { backgroundColor: '#ecfdf5', paddingHorizontal: 12, paddingVertical: 6, borderRadius: 999 },
  previewBtnText: { fontFamily: 'DMSans-Bold', fontSize: 12, color: '#047857' },

  emptyTitle: { fontFamily: 'DMSans-Bold', fontSize: 15, color: '#1c1917' },
  emptySub: { fontFamily: 'DMSans', fontSize: 13, color: '#78716c', marginTop: 3 },
  quickRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 12 },
  quickChip: { flexDirection: 'row', alignItems: 'center', gap: 4, borderWidth: 1, borderColor: '#e7e5e4', borderRadius: 999, paddingHorizontal: 11, paddingVertical: 6 },
  quickChipText: { fontFamily: 'DMSans-Bold', fontSize: 13, color: '#1c1917' },
  emptyRow: { fontFamily: 'DMSans', fontSize: 13.5, color: '#78716c', padding: 16, textAlign: 'center' },

  pulse: { flexDirection: 'row', alignItems: 'center', gap: 14, paddingHorizontal: 4, paddingVertical: 12, marginTop: 4 },
  pulseItem: { fontFamily: 'DMSans-Medium', fontSize: 13, color: '#78716c', fontVariant: ['tabular-nums'] },
});
