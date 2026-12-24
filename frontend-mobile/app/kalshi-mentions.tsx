import React, { useCallback, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from 'expo-router';
import { Activity, BookmarkPlus, Check, Mic, RefreshCw, ShieldAlert, ShieldCheck, Trash2 } from 'lucide-react-native';
import { useAuth } from '@/contexts/AuthContext';
import { kalshiMentionsApi } from '@/lib/api';
import { COLORS } from '@/lib/constants';
import ScreenHeader from '@/components/ui/ScreenHeader';
import SignInPrompt from '@/components/SignInPrompt';

export default function KalshiMentionsScreen() {
  const { user } = useAuth();
  const [overview, setOverview] = useState<any>(null);
  const [picksData, setPicksData] = useState<any>(null);
  const [scanData, setScanData] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [clvRefreshing, setClvRefreshing] = useState(false);
  const [logged, setLogged] = useState<Record<string, boolean>>({});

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
        setScanning(true);
        kalshiMentionsApi
          .scan({ bankroll_dollars: 10000, max_event_risk_pct: 2.0, refresh: false })
          .then(res => setScanData(res))
          .catch(() => {})
          .finally(() => setScanning(false));
      }
    } finally {
      setLoading(false);
    }
  }, [user]);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  const onRefresh = useCallback(async () => {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }, [load]);

  const handleScan = async () => {
    setScanning(true);
    try {
      const res = await kalshiMentionsApi.scan({ bankroll_dollars: 10000, max_event_risk_pct: 2.0, refresh: true });
      setScanData(res);
    } catch (e: any) {
      Alert.alert('Scan failed', e?.response?.data?.detail || 'Could not reach Kalshi L2 orderbooks.');
    } finally {
      setScanning(false);
    }
  };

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

  if (!user) {
    return (
      <SafeAreaView style={styles.safe} edges={['top']}>
        <ScreenHeader title="Kalshi Mentions · M1" />
        <SignInPrompt
          title="Track Kalshi Mentions edges"
          description="Sign in to scan live pre-event non-sports Mentions orderbooks and monitor live CLV decay."
        />
      </SafeAreaView>
    );
  }

  const h = overview?.scorecard?.highlights;
  const summary = picksData?.summary;
  const ks = summary?.kill_switch;

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <ScreenHeader title="Kalshi Mentions · M1" subtitle="Engine 3 · Pre-event short-YES tracker" />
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
            {/* Audited OOS Scorecard */}
            <View style={styles.card}>
              <View style={styles.row}>
                <Mic size={16} color="#d97706" />
                <Text style={styles.cardTitle}>Audited 7-Shard Walk-Forward OOS</Text>
              </View>
              <Text style={styles.sub}>
                Non-sports finite-time speeches, briefings &amp; earnings. Excludes 3h sports broadcasts &amp; vetoes high-hit words.
              </Text>
              {h && (
                <View style={styles.statGrid}>
                  <MiniStat label="OOS Net ROI" value={`+${h.oos_net_roi_pct.toFixed(1)}%`} color={COLORS.emerald} />
                  <MiniStat label="OOS Sharpe" value={h.oos_sharpe.toFixed(2)} />
                  <MiniStat label="OOS CLV" value={`+${h.oos_avg_clv_drift_cents.toFixed(1)}¢`} color={COLORS.emerald} />
                  <MiniStat label="Sports Ctrl" value={`${h.sports_control_roi_pct.toFixed(1)}%`} color={COLORS.gray500} />
                </View>
              )}
            </View>

            {/* Live Scanner */}
            <View style={styles.card}>
              <View style={styles.between}>
                <Text style={styles.cardTitle}>Live L2 Orderbook Scanner</Text>
                <TouchableOpacity onPress={handleScan} disabled={scanning} style={styles.primaryBtn} activeOpacity={0.8}>
                  {scanning ? <ActivityIndicator size="small" color="#fff" /> : <Activity size={13} color="#fff" />}
                  <Text style={styles.primaryBtnText}>{scanning ? 'Scanning…' : 'Scan'}</Text>
                </TouchableOpacity>
              </View>
              {scanData && (
                <View style={{ marginTop: 10 }}>
                  <Text style={styles.sub}>
                    {scanData.actionable_count} BUY NO setups across {scanData.unique_events_actionable} events (checked {scanData.orderbooks_checked} L2 books)
                  </Text>
                  {(scanData.signals || []).slice(0, 12).map((sig: any) => {
                    const isTracked = !!logged[sig.ticker];
                    return (
                      <View key={sig.ticker} style={styles.signalRow}>
                        <View style={{ flex: 1 }}>
                          <Text style={styles.sigWord}>NO · {sig.word_label}</Text>
                          <Text style={styles.sigMeta}>
                            Ask {sig.no_ask_cents}¢ (spr {sig.spread_cents}¢) · Model {(sig.blended_no_prob * 100).toFixed(0)}% · ROI +{sig.expected_net_roi_pct.toFixed(1)}%
                          </Text>
                          <Text style={styles.sigMeta}>
                            Size {sig.suggested_contracts}c (${sig.suggested_risk_dollars.toFixed(0)}) · {sig.bucket}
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
              )}
            </View>

            {/* CLV Kill-Switch & Tracked Picks */}
            <View style={styles.card}>
              <View style={styles.between}>
                <View style={styles.row}>
                  {ks?.status === 'decay_alert' ? (
                    <ShieldAlert size={16} color={COLORS.red} />
                  ) : (
                    <ShieldCheck size={16} color={COLORS.emerald} />
                  )}
                  <Text style={styles.cardTitle}>CLV Monitor &amp; Picks</Text>
                </View>
                <TouchableOpacity onPress={handleRefreshClv} disabled={clvRefreshing} style={styles.ghostBtn}>
                  <RefreshCw size={13} color={COLORS.gray700} />
                  <Text style={styles.ghostBtnText}>{clvRefreshing ? 'Updating…' : 'Refresh CLV'}</Text>
                </TouchableOpacity>
              </View>
              {ks && (
                <Text style={[styles.sub, { marginTop: 4 }]}>
                  <Text style={{ fontWeight: '700' }}>{ks.label}:</Text> {ks.message}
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
                      [{p.status === 'open' ? 'OPEN' : p.result === 'no' ? 'WON' : 'LOST'}] {p.word_label}
                    </Text>
                    <Text style={styles.sigMeta}>
                      {p.ticker} · {p.entry_no_ask_cents}¢ × {p.contracts} (${p.risk_dollars.toFixed(0)})
                      {p.clv_cents != null ? ` · CLV ${p.clv_cents >= 0 ? '+' : ''}${p.clv_cents.toFixed(1)}¢` : ''}
                    </Text>
                  </View>
                  <TouchableOpacity onPress={() => handleDelete(p.id)} style={{ padding: 6 }}>
                    <Trash2 size={15} color={COLORS.gray400} />
                  </TouchableOpacity>
                </View>
              ))}
              {(!picksData?.picks || picksData.picks.length === 0) && (
                <Text style={[styles.sub, { marginTop: 8 }]}>
                  No tracked picks yet. Tap Scan above to log your first Kalshi Mentions NO setup.
                </Text>
              )}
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
  sub: { fontFamily: 'DMSans', fontSize: 12.5, color: COLORS.gray500, marginTop: 4, lineHeight: 17 },
  statGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 10 },
  statBox: { flex: 1, minWidth: 90, backgroundColor: '#fafaf9', borderRadius: 10, padding: 8, borderWidth: 1, borderColor: COLORS.gray100 },
  statLabel: { fontFamily: 'DMSans-Medium', fontSize: 10.5, color: COLORS.gray500 },
  statVal: { fontFamily: 'DMSans-Bold', fontSize: 15, color: COLORS.gray900, marginTop: 2, fontVariant: ['tabular-nums'] },
  primaryBtn: { flexDirection: 'row', alignItems: 'center', gap: 5, backgroundColor: '#111827', paddingHorizontal: 12, paddingVertical: 7, borderRadius: 999 },
  primaryBtnText: { fontFamily: 'DMSans-Bold', fontSize: 12, color: '#fff' },
  ghostBtn: { flexDirection: 'row', alignItems: 'center', gap: 5, borderWidth: 1, borderColor: COLORS.gray200, paddingHorizontal: 10, paddingVertical: 6, borderRadius: 999 },
  ghostBtnText: { fontFamily: 'DMSans-Medium', fontSize: 12, color: COLORS.gray700 },
  signalRow: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingTop: 10, marginTop: 10, borderTopWidth: 1, borderTopColor: COLORS.gray100 },
  sigWord: { fontFamily: 'DMSans-Bold', fontSize: 13.5, color: COLORS.gray900 },
  sigMeta: { fontFamily: 'DMSans', fontSize: 11.5, color: COLORS.gray500, marginTop: 2, fontVariant: ['tabular-nums'] },
  trackBtn: { flexDirection: 'row', alignItems: 'center', gap: 4, backgroundColor: '#111827', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 999 },
  trackBtnDone: { backgroundColor: '#ecfdf5', borderWidth: 1, borderColor: '#a7f3d0' },
  trackBtnText: { fontFamily: 'DMSans-Bold', fontSize: 11.5, color: '#fff' },
});
