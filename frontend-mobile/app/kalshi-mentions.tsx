import React, { useCallback, useMemo, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Linking,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from 'expo-router';
import {
  BookmarkPlus,
  Check,
  Clock,
  ExternalLink,
  Mic,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from 'lucide-react-native';
import { useAuth } from '@/contexts/AuthContext';
import { kalshiMentionsApi } from '@/lib/api';
import { COLORS } from '@/lib/constants';
import ScreenHeader from '@/components/ui/ScreenHeader';
import SignInPrompt from '@/components/SignInPrompt';

type StrategyPreset = 'balanced' | 'high_alpha' | 'steady';

const PRESETS: Record<StrategyPreset, { label: string; badge: string; minYes: number; maxYes: number; minRoi: number }> = {
  balanced: { label: 'Balanced', badge: '+29.6%', minYes: 15, maxYes: 85, minRoi: 4.0 },
  high_alpha: { label: 'High-Alpha', badge: 'Big ROI', minYes: 35, maxYes: 85, minRoi: 6.0 },
  steady: { label: 'Steady', badge: '84% win', minYes: 15, maxYes: 35, minRoi: 2.5 },
};

export default function KalshiMentionsScreen() {
  const { user } = useAuth();
  const [overview, setOverview] = useState<any>(null);
  const [picksData, setPicksData] = useState<any>(null);
  const [scanData, setScanData] = useState<any>(null);
  const [preset, setPreset] = useState<StrategyPreset>('balanced');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [clvRefreshing, setClvRefreshing] = useState(false);
  const [logged, setLogged] = useState<Record<string, boolean>>({});

  const runScan = useCallback(async (pKey: StrategyPreset, force = false) => {
    const cfg = PRESETS[pKey];
    setScanning(true);
    try {
      const res = await kalshiMentionsApi.scan({
        bankroll_dollars: 10000,
        max_event_risk_pct: 2.0,
        min_yes_cents: cfg.minYes,
        max_yes_cents: cfg.maxYes,
        max_spread_cents: 6,
        min_net_roi_pct: cfg.minRoi,
        refresh: force,
      });
      setScanData(res);
    } catch (e: any) {
      if (force) Alert.alert('Scan issue', e?.response?.data?.detail || 'Try again in a few seconds.');
    } finally {
      setScanning(false);
    }
  }, []);

  const load = useCallback(async () => {
    try {
      const [ov, pk] = await Promise.all([
        kalshiMentionsApi.getOverview(),
        user ? kalshiMentionsApi.listPicks(100).catch(() => null) : Promise.resolve(null),
      ]);
      setOverview(ov);
      if (pk) {
        setPicksData(pk);
        const m: Record<string, boolean> = {};
        for (const p of pk.picks || []) {
          if (p.status === 'open') m[p.ticker] = true;
        }
        setLogged(m);
      }
      if (user) {
        runScan(preset, false);
      }
    } finally {
      setLoading(false);
    }
  }, [user, preset, runScan]);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  const onRefresh = useCallback(async () => {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }, [load]);

  const handleTrack = async (sig: any) => {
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
      setLogged(prev => ({ ...prev, [sig.ticker]: true }));
      const pk = await kalshiMentionsApi.listPicks(100);
      setPicksData(pk);
    } catch (e: any) {
      Alert.alert('Could not log pick', e?.response?.data?.detail || 'Try again.');
    }
  };

  const handleRefreshClv = async () => {
    setClvRefreshing(true);
    try {
      const res = await kalshiMentionsApi.refreshPicks();
      setPicksData(res);
      Alert.alert('CLV Updated', `Refreshed ${res.updated ?? 0} open pick(s), settled ${res.settled ?? 0}.`);
    } catch (e: any) {
      Alert.alert('Refresh failed', e?.response?.data?.detail || 'Could not update CLV.');
    } finally {
      setClvRefreshing(false);
    }
  };

  const handleDelete = (pickId: string) => {
    Alert.alert('Remove tracked pick?', 'Deletes this pick from your Kalshi Mentions ledger.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Remove',
        style: 'destructive',
        onPress: async () => {
          await kalshiMentionsApi.deletePick(pickId).catch(() => {});
          await load();
        },
      },
    ]);
  };

  const eventGroups = useMemo(() => {
    const map = new Map<string, any>();
    for (const s of scanData?.signals || []) {
      let g = map.get(s.event_ticker);
      if (!g) {
        g = {
          event_ticker: s.event_ticker,
          series: s.series,
          bucket: s.bucket,
          title: s.title,
          hours_to_close: s.hours_to_close,
          signals: [],
        };
        map.set(s.event_ticker, g);
      }
      g.signals.push(s);
    }
    return Array.from(map.values());
  }, [scanData]);

  if (!user) {
    return (
      <SafeAreaView style={styles.safe} edges={['top']}>
        <ScreenHeader title="Kalshi Mentions · M1" />
        <SignInPrompt
          title="Track Kalshi Mentions edges"
          description="Sign in to scan live pre-event non-sports Mentions order books and monitor live CLV."
        />
      </SafeAreaView>
    );
  }

  const h = overview?.scorecard?.highlights;
  const summary = picksData?.summary;
  const ks = summary?.kill_switch;

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <ScreenHeader title="Kalshi Mentions · M1" subtitle="Fade overpriced YES buzzwords pre-event" />
      <ScrollView
        contentContainerStyle={styles.scroll}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={COLORS.gray400} />}
      >
        {loading ? (
          <View style={styles.card}>
            <ActivityIndicator color={COLORS.emerald} />
          </View>
        ) : (
          <>
            {/* Compact Strategy Preset Bar */}
            <View style={styles.card}>
              <View style={styles.between}>
                <View style={styles.row}>
                  <Mic size={16} color="#d97706" />
                  <Text style={styles.cardTitle}>Live Setups</Text>
                </View>
                <TouchableOpacity onPress={() => runScan(preset, true)} disabled={scanning} style={styles.primaryBtn}>
                  {scanning ? <ActivityIndicator size="small" color="#fff" /> : <RefreshCw size={12} color="#fff" />}
                  <Text style={styles.primaryBtnText}>{scanning ? 'Scanning…' : 'Rescan'}</Text>
                </TouchableOpacity>
              </View>

              <View style={styles.presetRow}>
                {(['balanced', 'high_alpha', 'steady'] as StrategyPreset[]).map(k => {
                  const active = preset === k;
                  return (
                    <TouchableOpacity
                      key={k}
                      onPress={() => { setPreset(k); runScan(k, false); }}
                      style={[styles.presetBtn, active && styles.presetBtnActive]}
                    >
                      <Text style={[styles.presetLabel, active && { color: '#fff' }]}>{PRESETS[k].label}</Text>
                      <Text style={[styles.presetBadge, active && { color: '#6ee7b7' }]}>{PRESETS[k].badge}</Text>
                    </TouchableOpacity>
                  );
                })}
              </View>

              {h && (
                <Text style={styles.sub}>
                  Audited OOS: +{h.oos_net_roi_pct.toFixed(1)}% ROI · Sharpe {h.oos_sharpe.toFixed(2)} · CLV +{h.oos_avg_clv_drift_cents.toFixed(1)}¢
                </Text>
              )}
            </View>

            {/* Event-Grouped Signal Cards */}
            {eventGroups.map(g => (
              <View key={g.event_ticker} style={styles.card}>
                <View style={styles.between}>
                  <View style={{ flex: 1 }}>
                    <View style={styles.row}>
                      <Text style={styles.bucketPill}>{g.bucket}</Text>
                      {g.hours_to_close != null && (
                        <View style={styles.row}>
                          <Clock size={11} color={COLORS.gray400} />
                          <Text style={styles.smallMeta}>
                            {g.hours_to_close < 24 ? `${Math.round(g.hours_to_close)}h` : `${Math.round(g.hours_to_close / 24)}d`}
                          </Text>
                        </View>
                      )}
                    </View>
                    <Text style={styles.eventTitle} numberOfLines={2}>{g.title}</Text>
                  </View>
                  <TouchableOpacity
                    onPress={() => Linking.openURL(`https://kalshi.com/markets/${g.series.toLowerCase()}/${g.event_ticker.toLowerCase()}`)}
                    style={styles.ghostBtn}
                  >
                    <Text style={styles.ghostBtnText}>Kalshi</Text>
                    <ExternalLink size={11} color={COLORS.gray700} />
                  </TouchableOpacity>
                </View>

                {g.signals.map((sig: any) => {
                  const isTracked = !!logged[sig.ticker];
                  return (
                    <View key={sig.ticker} style={styles.signalRow}>
                      <View style={{ flex: 1 }}>
                        <Text style={styles.sigWord}>BUY NO · &ldquo;{sig.word_label}&rdquo;</Text>
                        <Text style={styles.sigMeta}>
                          Pay {sig.no_ask_cents}¢ → Win $1 · Est. ROI +{sig.expected_net_roi_pct.toFixed(1)}%
                        </Text>
                        <Text style={styles.sigMeta}>
                          Size {sig.suggested_contracts}c (${sig.suggested_risk_dollars.toFixed(0)}) · spr {sig.spread_cents}¢
                        </Text>
                      </View>
                      <TouchableOpacity
                        onPress={() => handleTrack(sig)}
                        disabled={isTracked}
                        style={[styles.trackBtn, isTracked && styles.trackBtnDone]}
                      >
                        {isTracked ? <Check size={13} color={COLORS.emerald} /> : <BookmarkPlus size={13} color="#fff" />}
                        <Text style={[styles.trackBtnText, isTracked && { color: COLORS.emerald }]}>
                          {isTracked ? 'Tracked' : 'Track'}
                        </Text>
                      </TouchableOpacity>
                    </View>
                  );
                })}
              </View>
            ))}

            {scanData && !scanning && eventGroups.length === 0 && (
              <View style={styles.card}>
                <Text style={styles.cardTitle}>No clean BUY NO setups right now</Text>
                <Text style={styles.sub}>
                  Checked {scanData.total_open_non_sports_mentions} open non-sports Mentions. Try switching presets or rescanning before upcoming speeches.
                </Text>
              </View>
            )}

            {/* CLV Edge Health & Tracked Picks */}
            <View style={styles.card}>
              <View style={styles.between}>
                <View style={styles.row}>
                  {ks?.status === 'decay_alert' ? (
                    <ShieldAlert size={16} color={COLORS.red} />
                  ) : (
                    <ShieldCheck size={16} color={COLORS.emerald} />
                  )}
                  <Text style={styles.cardTitle}>Edge Health &amp; Picks</Text>
                </View>
                <TouchableOpacity onPress={handleRefreshClv} disabled={clvRefreshing} style={styles.ghostBtn}>
                  <RefreshCw size={12} color={COLORS.gray700} />
                  <Text style={styles.ghostBtnText}>{clvRefreshing ? 'Updating…' : 'Refresh CLV'}</Text>
                </TouchableOpacity>
              </View>
              {ks && (
                <Text style={[styles.sub, { marginTop: 6 }]}>
                  <Text style={{ fontWeight: '700', color: COLORS.gray900 }}>{ks.label}:</Text> {ks.message}
                </Text>
              )}
              {summary && (
                <View style={styles.statGrid}>
                  <MiniStat label="Open Risk" value={`$${summary.open_risk_dollars.toFixed(0)}`} />
                  <MiniStat
                    label="Realized P&L"
                    value={`${summary.realized_pnl_dollars >= 0 ? '+' : ''}$${summary.realized_pnl_dollars.toFixed(0)}`}
                    color={summary.realized_pnl_dollars >= 0 ? COLORS.emerald : COLORS.red}
                  />
                  <MiniStat
                    label="Rolling CLV"
                    value={summary.avg_clv_cents != null ? `${summary.avg_clv_cents >= 0 ? '+' : ''}${summary.avg_clv_cents.toFixed(1)}¢` : '—'}
                    color={(summary.avg_clv_cents ?? 0) >= 0.5 ? COLORS.emerald : COLORS.gray500}
                  />
                </View>
              )}
              {(picksData?.picks || []).map((p: any) => (
                <View key={p.id} style={styles.signalRow}>
                  <View style={{ flex: 1 }}>
                    <Text style={styles.sigWord}>
                      [{p.status === 'open' ? 'OPEN' : p.result === 'no' ? 'WON' : 'LOST'}] &ldquo;{p.word_label}&rdquo;
                    </Text>
                    <Text style={styles.sigMeta}>
                      {p.entry_no_ask_cents}¢ × {p.contracts} (${p.risk_dollars.toFixed(0)})
                      {p.clv_cents != null ? ` · CLV ${p.clv_cents >= 0 ? '+' : ''}${p.clv_cents.toFixed(1)}¢` : ''}
                    </Text>
                  </View>
                  <TouchableOpacity onPress={() => handleDelete(p.id)} style={{ padding: 6 }}>
                    <Trash2 size={15} color={COLORS.gray400} />
                  </TouchableOpacity>
                </View>
              ))}
            </View>
          </>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

function MiniStat({ label, value, color }: { label: string; value: string; color?: string }) {
  return (
    <View style={styles.statBox}>
      <Text style={styles.statLabel}>{label}</Text>
      <Text style={[styles.statVal, color ? { color } : null]}>{value}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: '#fafaf9' },
  scroll: { padding: 16, paddingBottom: 40, gap: 12 },
  card: { backgroundColor: '#fff', borderRadius: 16, borderWidth: 1, borderColor: COLORS.gray100, padding: 14 },
  row: { flexDirection: 'row', alignItems: 'center', gap: 6 },
  between: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
  cardTitle: { fontFamily: 'DMSans-Bold', fontSize: 14.5, color: COLORS.gray900 },
  eventTitle: { fontFamily: 'DMSans-Bold', fontSize: 13.5, color: COLORS.gray900, marginTop: 4 },
  bucketPill: { fontFamily: 'DMSans-Bold', fontSize: 10.5, color: COLORS.gray700, backgroundColor: '#f5f5f4', paddingHorizontal: 8, paddingVertical: 2, borderRadius: 999, overflow: 'hidden' },
  smallMeta: { fontFamily: 'DMSans', fontSize: 11, color: COLORS.gray400 },
  sub: { fontFamily: 'DMSans', fontSize: 12, color: COLORS.gray500, marginTop: 6, lineHeight: 17 },
  presetRow: { flexDirection: 'row', gap: 8, marginTop: 10 },
  presetBtn: { flex: 1, borderRadius: 12, borderWidth: 1, borderColor: COLORS.gray200, backgroundColor: '#fafaf9', paddingVertical: 8, paddingHorizontal: 10 },
  presetBtnActive: { backgroundColor: '#111827', borderColor: '#111827' },
  presetLabel: { fontFamily: 'DMSans-Bold', fontSize: 12, color: COLORS.gray900 },
  presetBadge: { fontFamily: 'DMSans-Bold', fontSize: 10.5, color: COLORS.emerald, marginTop: 1 },
  statGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 10 },
  statBox: { flex: 1, minWidth: 90, backgroundColor: '#fafaf9', borderRadius: 10, padding: 8, borderWidth: 1, borderColor: COLORS.gray100 },
  statLabel: { fontFamily: 'DMSans-Medium', fontSize: 10.5, color: COLORS.gray500 },
  statVal: { fontFamily: 'DMSans-Bold', fontSize: 15, color: COLORS.gray900, marginTop: 2, fontVariant: ['tabular-nums'] },
  primaryBtn: { flexDirection: 'row', alignItems: 'center', gap: 5, backgroundColor: '#111827', paddingHorizontal: 11, paddingVertical: 6, borderRadius: 999 },
  primaryBtnText: { fontFamily: 'DMSans-Bold', fontSize: 12, color: '#fff' },
  ghostBtn: { flexDirection: 'row', alignItems: 'center', gap: 4, borderWidth: 1, borderColor: COLORS.gray200, paddingHorizontal: 9, paddingVertical: 5, borderRadius: 999 },
  ghostBtnText: { fontFamily: 'DMSans-Medium', fontSize: 11.5, color: COLORS.gray700 },
  signalRow: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingTop: 10, marginTop: 10, borderTopWidth: 1, borderTopColor: COLORS.gray100 },
  sigWord: { fontFamily: 'DMSans-Bold', fontSize: 13.5, color: COLORS.gray900 },
  sigMeta: { fontFamily: 'DMSans', fontSize: 11.5, color: COLORS.gray500, marginTop: 2, fontVariant: ['tabular-nums'] },
  trackBtn: { flexDirection: 'row', alignItems: 'center', gap: 4, backgroundColor: '#111827', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 999 },
  trackBtnDone: { backgroundColor: '#ecfdf5', borderWidth: 1, borderColor: '#a7f3d0' },
  trackBtnText: { fontFamily: 'DMSans-Bold', fontSize: 11.5, color: '#fff' },
});
