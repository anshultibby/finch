/**
 * MeetFinch (mobile) — calm, thesis-driven onboarding in two quick steps
 * (mirrors web frontend/components/onboarding/MeetFinch.tsx):
 *   1) How you invest (shapes Finch's tone and noise filter)
 *   2) Pick a few stocks you own or follow (seeds your Today screen immediately)
 */
import React, { useState } from 'react';
import { View, Text, Pressable, TextInput } from 'react-native';
import * as Haptics from 'expo-haptics';
import { TrendingUp, Coins, Sparkles, Shield, Check, Plus } from 'lucide-react-native';
import FinchLogo from '@/components/FinchLogo';
import { useAuth } from '@/contexts/AuthContext';
import { watchlistApi, type SetGoalRequest, type GoalKind } from '@/lib/api';

const STYLES: { k: GoalKind; risk: number | null; icon: React.ComponentType<any>; title: string; sub: string; goalTitle: string }[] = [
  {
    k: 'grow', risk: 5, icon: TrendingUp,
    title: 'Long-term compounders',
    sub: 'Own quality businesses for years; watch for thesis breaks, not daily noise',
    goalTitle: 'Compound quality businesses over the long term',
  },
  {
    k: 'income', risk: 4, icon: Coins,
    title: 'Dividends & cash flow',
    sub: 'Track payout safety, balance sheets, and dividend growth',
    goalTitle: 'Build durable dividend & cash-flow income',
  },
  {
    k: 'number', risk: 7, icon: Sparkles,
    title: 'Catalyst & earnings-driven',
    sub: 'Sharper focus on upcoming prints, valuation resets, and asymmetric setups',
    goalTitle: 'Capture high-conviction catalyst & earnings setups',
  },
  {
    k: 'protect', risk: null, icon: Shield,
    title: 'Research & monitor only',
    sub: 'Keep an eye on holdings and filings — zero trade proposals',
    goalTitle: 'Monitor holdings and flag thesis-changing news',
  },
];

const STARTER_TICKERS = ['AAPL', 'MSFT', 'NVDA', 'AMZN', 'META', 'GOOGL', 'TSLA', 'NFLX', 'COST'];

export default function MeetFinch({ onDone, onSkip }: { onDone: (g: SetGoalRequest) => Promise<void> | void; onSkip?: () => void }) {
  const { user } = useAuth();
  const [step, setStep] = useState<0 | 1>(0);
  const [selectedStyle, setSelectedStyle] = useState<GoalKind>('grow');
  const [picked, setPicked] = useState<string[]>([]);
  const [customTicker, setCustomTicker] = useState('');
  const [saving, setSaving] = useState(false);

  const toggleTicker = (sym: string) => {
    Haptics.selectionAsync();
    const s = sym.toUpperCase();
    setPicked(prev => prev.includes(s) ? prev.filter(x => x !== s) : [...prev, s]);
  };

  const addCustom = () => {
    const sym = customTicker.trim().toUpperCase().replace(/[^A-Z0-9.-]/g, '');
    if (!sym) return;
    setCustomTicker('');
    setPicked(prev => prev.includes(sym) ? prev : [...prev, sym]);
  };

  const finish = async () => {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
    setSaving(true);
    const st = STYLES.find(x => x.k === selectedStyle) || STYLES[0];
    if (user && picked.length > 0) {
      await Promise.all(picked.map(sym => watchlistApi.addSymbol(user.id, sym).catch(() => {})));
    }
    await onDone({
      kind: st.k,
      risk: st.risk,
      options_enabled: false,
      title: st.goalTitle,
      horizon_years: st.k === 'grow' ? 10 : undefined,
      config: {
        investing_style: st.title,
        watch: ['thesis-changing news', 'upcoming earnings on my stocks'],
        notify: 'both',
      },
      preferences: {},
    });
  };

  return (
    <View className="flex-1 items-center justify-center px-5" style={{ backgroundColor: 'rgba(20,18,16,0.58)' }}>
      <View className="w-full bg-white rounded-3xl p-5" style={{ maxWidth: 420, shadowColor: '#000', shadowOpacity: 0.22, shadowRadius: 32, shadowOffset: { width: 0, height: 18 } }}>
        {onSkip && (
          <Pressable onPress={onSkip} hitSlop={8} className="absolute top-4 right-4 w-8 h-8 rounded-lg bg-stone-100 items-center justify-center z-10">
            <Text className="text-stone-400 text-sm">✕</Text>
          </Pressable>
        )}

        <View className="flex-row items-center gap-2.5 mb-3.5" style={{ paddingRight: 34 }}>
          <FinchLogo size={32} />
          <View>
            <Text className="text-[11.5px] font-body-bold text-emerald-700">Step {step + 1} of 2</Text>
            <Text className="text-[18px] font-body-bold text-stone-900">
              {step === 0 ? 'How do you invest?' : 'Pick a few stocks to track'}
            </Text>
          </View>
        </View>

        <View className="flex-row gap-1.5 mb-4">
          {[0, 1].map(i => (
            <View key={i} className={`flex-1 rounded-full ${i <= step ? 'bg-emerald-600' : 'bg-stone-200'}`} style={{ height: 4 }} />
          ))}
        </View>

        {step === 0 ? (
          <View style={{ gap: 8 }}>
            <Text className="text-[13px] text-stone-500 mb-1">
              Finch uses this to filter market noise and judge news against your time horizon.
            </Text>
            {STYLES.map(s => {
              const Icon = s.icon;
              const on = selectedStyle === s.k;
              return (
                <Pressable
                  key={s.k}
                  onPress={() => { Haptics.selectionAsync(); setSelectedStyle(s.k); }}
                  className={`flex-row items-start gap-3 p-3.5 rounded-2xl border ${on ? 'border-emerald-500 bg-emerald-50/50' : 'border-stone-200 bg-white'}`}
                >
                  <View className={`w-8 h-8 rounded-xl items-center justify-center ${on ? 'bg-emerald-600' : 'bg-stone-100'}`}>
                    <Icon size={16} color={on ? '#fff' : '#78716c'} />
                  </View>
                  <View className="flex-1">
                    <Text className="text-[14px] font-body-bold text-stone-900">{s.title}</Text>
                    <Text className="text-[12.5px] text-stone-500 mt-0.5" style={{ lineHeight: 17 }}>{s.sub}</Text>
                  </View>
                </Pressable>
              );
            })}
          </View>
        ) : (
          <View>
            <Text className="text-[13px] text-stone-500 mb-3">
              Select a few names you own or follow — you can also connect your brokerage anytime in Portfolio.
            </Text>
            <View className="flex-row flex-wrap mb-3.5" style={{ gap: 8 }}>
              {Array.from(new Set([...STARTER_TICKERS, ...picked])).map(sym => {
                const on = picked.includes(sym);
                return (
                  <Pressable
                    key={sym}
                    onPress={() => toggleTicker(sym)}
                    className={`flex-row items-center gap-1.5 px-3 py-1.5 rounded-full border ${on ? 'bg-emerald-600 border-emerald-600' : 'bg-white border-stone-200'}`}
                  >
                    {on ? <Check size={13} color="#fff" /> : <Plus size={13} color="#a8a29e" />}
                    <Text className={`text-[13px] font-body-bold ${on ? 'text-white' : 'text-stone-700'}`}>{sym}</Text>
                  </Pressable>
                );
              })}
            </View>
            <View className="flex-row items-center gap-2 border border-stone-200 rounded-xl px-3 py-2">
              <TextInput
                value={customTicker}
                onChangeText={setCustomTicker}
                onSubmitEditing={addCustom}
                placeholder="Add another ticker (e.g. PLTR, TSM)…"
                placeholderTextColor="#a8a29e"
                autoCapitalize="characters"
                returnKeyType="done"
                style={{ flex: 1, fontSize: 13.5, color: '#1c1917' }}
              />
              <Pressable onPress={addCustom} disabled={!customTicker.trim()}>
                <Text className={`text-[13px] font-body-bold ${customTicker.trim() ? 'text-emerald-700' : 'text-stone-300'}`}>Add</Text>
              </Pressable>
            </View>
          </View>
        )}

        <View className="flex-row items-center gap-2.5 mt-5">
          {step === 1 && (
            <Pressable onPress={() => setStep(0)} className="py-2">
              <Text className="text-[13px] font-body-bold text-stone-400">← Back</Text>
            </Pressable>
          )}
          <Pressable
            onPress={() => (step === 0 ? (Haptics.selectionAsync(), setStep(1)) : finish())}
            disabled={saving}
            className="ml-auto rounded-xl px-5 py-3 bg-emerald-600"
          >
            <Text className="text-[14px] font-body-bold text-white">
              {saving ? 'Setting up…' : step === 0 ? 'Continue' : picked.length > 0 ? `Start with ${picked.length} →` : 'Enter Finch →'}
            </Text>
          </Pressable>
        </View>

        {onSkip && (
          <Pressable onPress={onSkip} className="items-center mt-3">
            <Text className="text-xs text-stone-400 underline">Skip setup for now</Text>
          </Pressable>
        )}
      </View>
    </View>
  );
}
