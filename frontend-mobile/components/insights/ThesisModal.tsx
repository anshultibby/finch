import React, { useState } from 'react';
import { Modal, View, Text, TextInput, TouchableOpacity, KeyboardAvoidingView, Platform, ActivityIndicator, StyleSheet } from 'react-native';
import * as Haptics from 'expo-haptics';
import { Feather, Sparkles, X } from 'lucide-react-native';
import { thesesApi, type Thesis, type ThesisStance } from '@/lib/api';
import { useStartChat } from '@/hooks/useStartChat';
import { COLORS } from '@/lib/constants';

const STANCES: { key: ThesisStance; label: string }[] = [
  { key: 'own', label: 'I own it' },
  { key: 'watch', label: 'Watching' },
  { key: 'avoid', label: 'Avoiding' },
];

const COPY: Record<ThesisStance, { why: string; whyPh: string; breaks: string; breaksPh: string }> = {
  own: {
    why: 'Why do you own it?',
    whyPh: 'e.g. Revenue growing 15%+ while margins expand',
    breaks: 'What would make you sell?',
    breaksPh: 'e.g. Growth drops below 10% two quarters in a row',
  },
  watch: {
    why: 'Why are you watching it?',
    whyPh: 'e.g. Category leader waiting for valuation to pull back',
    breaks: 'What would make you buy — or move on?',
    breaksPh: 'e.g. Buy under 25x FCF with thesis intact',
  },
  avoid: {
    why: 'Why are you avoiding it?',
    whyPh: 'e.g. Structural margin pressure and rising debt',
    breaks: 'What would change your mind?',
    breaksPh: 'e.g. Two quarters of positive organic growth',
  },
};

export default function ThesisModal({
  visible,
  symbol: initialSymbol,
  held = false,
  existing,
  onClose,
  onSaved,
}: {
  visible: boolean;
  symbol?: string;
  held?: boolean;
  existing?: Thesis | null;
  onClose: () => void;
  onSaved: (t: Thesis) => void;
}) {
  const startChat = useStartChat();
  const [symbol, setSymbol] = useState((existing?.symbol || initialSymbol || '').toUpperCase());
  const [stance, setStance] = useState<ThesisStance>(existing?.stance || (held ? 'own' : 'watch'));
  const [why, setWhy] = useState(existing?.why || '');
  const [breaks, setBreaks] = useState(existing?.breaks || '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  React.useEffect(() => {
    if (visible) {
      setSymbol((existing?.symbol || initialSymbol || '').toUpperCase());
      setStance(existing?.stance || (held ? 'own' : 'watch'));
      setWhy(existing?.why || '');
      setBreaks(existing?.breaks || '');
      setError(null);
    }
  }, [visible, initialSymbol, held, existing]);

  const lockedSymbol = Boolean(existing?.symbol || initialSymbol);
  const cleanSymbol = symbol.trim().toUpperCase().replace(/[^A-Z0-9.-]/g, '');

  const save = async () => {
    if (!cleanSymbol) { setError('Enter a stock ticker first.'); return; }
    if (!why.trim()) { setError('Write one sentence on why — that’s what Finch checks against.'); return; }
    if (!breaks.trim()) { setError(`Answer “${COPY[stance].breaks}” — every alert gets checked against it.`); return; }
    setSaving(true);
    setError(null);
    try {
      const saved = await thesesApi.save(cleanSymbol, { why: why.trim(), breaks: breaks.trim(), stance });
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
      onSaved(saved);
      onClose();
    } catch {
      setError("Couldn't save right now. Try again.");
    } finally {
      setSaving(false);
    }
  };

  const draftWithFinch = () => {
    const sym = cleanSymbol || 'a stock I own';
    onClose();
    startChat(`Help me write my thesis on ${sym}. Ask me why I own or am watching it and push me to make the sell/action trigger concrete and checkable. When I confirm, save it with save_thesis.`);
  };

  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={onClose}>
      <KeyboardAvoidingView style={styles.backdrop} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <View style={styles.card}>
          <View style={styles.header}>
            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8, flex: 1 }}>
              <Feather size={16} color={COLORS.emerald} />
              <Text style={styles.title}>
                {existing ? `Edit ${cleanSymbol} thesis` : cleanSymbol ? `Write ${cleanSymbol} thesis` : 'Add a thesis'}
              </Text>
            </View>
            <TouchableOpacity onPress={onClose} hitSlop={10}>
              <X size={18} color={COLORS.gray500} />
            </TouchableOpacity>
          </View>

          {!lockedSymbol && (
            <TextInput
              value={symbol}
              onChangeText={t => setSymbol(t.toUpperCase())}
              placeholder="Ticker (e.g. NVDA, AAPL)"
              placeholderTextColor="#a8a29e"
              autoCapitalize="characters"
              style={styles.input}
            />
          )}

          <View style={styles.stanceRow}>
            {STANCES.map(s => (
              <TouchableOpacity
                key={s.key}
                onPress={() => { Haptics.selectionAsync(); setStance(s.key); }}
                style={[styles.stanceChip, stance === s.key && styles.stanceChipOn]}
              >
                <Text style={[styles.stanceText, stance === s.key && styles.stanceTextOn]}>{s.label}</Text>
              </TouchableOpacity>
            ))}
          </View>

          <Text style={styles.label}>{COPY[stance].why}</Text>
          <TextInput
            value={why}
            onChangeText={setWhy}
            placeholder={COPY[stance].whyPh}
            placeholderTextColor="#a8a29e"
            multiline
            style={[styles.input, { minHeight: 62, textAlignVertical: 'top' }]}
          />

          <Text style={styles.label}>{COPY[stance].breaks}</Text>
          <TextInput
            value={breaks}
            onChangeText={setBreaks}
            placeholder={COPY[stance].breaksPh}
            placeholderTextColor="#a8a29e"
            multiline
            style={[styles.input, { minHeight: 62, textAlignVertical: 'top' }]}
          />

          {error ? <Text style={styles.error}>{error}</Text> : null}

          <View style={styles.actions}>
            <TouchableOpacity onPress={draftWithFinch} style={styles.draftBtn} activeOpacity={0.75}>
              <Sparkles size={14} color="#047857" />
              <Text style={styles.draftBtnText}>Draft with Finch</Text>
            </TouchableOpacity>
            <TouchableOpacity onPress={save} disabled={saving} style={styles.saveBtn} activeOpacity={0.8}>
              {saving ? <ActivityIndicator size="small" color="#fff" /> : <Text style={styles.saveBtnText}>Save thesis</Text>}
            </TouchableOpacity>
          </View>
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: 'rgba(20,18,16,0.45)', justifyContent: 'center', padding: 18 },
  card: { backgroundColor: '#fff', borderRadius: 22, padding: 18, maxWidth: 460, width: '100%', alignSelf: 'center' },
  header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 },
  title: { fontFamily: 'DMSans-Bold', fontSize: 17, color: '#1c1917' },
  stanceRow: { flexDirection: 'row', gap: 8, marginBottom: 12 },
  stanceChip: { paddingHorizontal: 12, paddingVertical: 6, borderRadius: 999, borderWidth: 1, borderColor: '#e7e5e4' },
  stanceChipOn: { backgroundColor: '#ecfdf5', borderColor: '#34d399' },
  stanceText: { fontFamily: 'DMSans-Medium', fontSize: 12.5, color: '#57534e' },
  stanceTextOn: { fontFamily: 'DMSans-Bold', color: '#047857' },
  label: { fontFamily: 'DMSans-Bold', fontSize: 13.5, color: '#292524', marginBottom: 5, marginTop: 4 },
  input: { borderWidth: 1, borderColor: '#e7e5e4', borderRadius: 12, paddingHorizontal: 12, paddingVertical: 9, fontSize: 14, color: '#1c1917', marginBottom: 8 },
  error: { fontFamily: 'DMSans-Medium', fontSize: 12.5, color: '#dc2626', marginTop: 2, marginBottom: 6 },
  actions: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginTop: 10 },
  draftBtn: { flexDirection: 'row', alignItems: 'center', gap: 6, backgroundColor: '#ecfdf5', paddingHorizontal: 13, paddingVertical: 9, borderRadius: 999 },
  draftBtnText: { fontFamily: 'DMSans-Bold', fontSize: 13, color: '#047857' },
  saveBtn: { backgroundColor: COLORS.emerald, paddingHorizontal: 18, paddingVertical: 10, borderRadius: 999 },
  saveBtnText: { fontFamily: 'DMSans-Bold', fontSize: 13.5, color: '#fff' },
});
