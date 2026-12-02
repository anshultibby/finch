'use client';

/**
 * MeetFinch — calm, thesis-driven onboarding in two quick steps:
 *   1) How you invest (shapes Finch's tone, risk lens, and brief priorities)
 *   2) A few tickers you own or follow (immediately seeds your Today desk)
 * Persists via the standard goalApi.setGoal contract and adds chosen tickers
 * to the watchlist. Skippable at any time.
 */
import React, { useState } from 'react';
import { TrendingUp, Shield, Coins, Sparkles, Check, Plus } from 'lucide-react';
import FinchLogo from '@/components/shared/FinchLogo';
import { useAuth } from '@/contexts/AuthContext';
import { watchlistApi, type SetGoalRequest, type GoalKind } from '@/lib/api';

const STYLES: { k: GoalKind; risk: number | null; icon: React.ElementType; title: string; sub: string; goalTitle: string }[] = [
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

const STARTER_TICKERS = ['AAPL', 'MSFT', 'NVDA', 'AMZN', 'META', 'GOOGL', 'TSLA', 'NFLX', 'BRK.B', 'COST'];

export default function MeetFinch({ onComplete, onSkip }: {
  onComplete: (g: SetGoalRequest) => void | Promise<void>;
  onSkip?: () => void;
}) {
  const { user } = useAuth();
  const [step, setStep] = useState<0 | 1>(0);
  const [selectedStyle, setSelectedStyle] = useState<GoalKind>('grow');
  const [picked, setPicked] = useState<string[]>([]);
  const [customTicker, setCustomTicker] = useState('');
  const [saving, setSaving] = useState(false);

  const toggleTicker = (sym: string) => {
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
    setSaving(true);
    const st = STYLES.find(x => x.k === selectedStyle) || STYLES[0];
    if (user && picked.length > 0) {
      await Promise.all(picked.map(sym => watchlistApi.addSymbol(user.id, sym).catch(() => {})));
    }
    const payload: SetGoalRequest = {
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
    };
    await onComplete(payload);
  };

  return (
    <div
      className="fixed inset-0 z-[60] flex flex-col items-center justify-center p-5"
      style={{ background: 'rgba(20,18,16,.24)', backdropFilter: 'blur(4px)' }}
    >
      <div className="w-full max-w-[440px] bg-white border border-stone-200/80 rounded-3xl p-6 shadow-2xl relative">
        {onSkip && (
          <button
            type="button"
            onClick={onSkip}
            aria-label="Skip"
            className="absolute top-4 right-4 w-8 h-8 rounded-lg bg-stone-100 text-stone-400 grid place-items-center text-sm hover:bg-stone-200 hover:text-stone-900 transition-colors"
          >
            ✕
          </button>
        )}

        <div className="flex items-center gap-2.5 mb-4">
          <FinchLogo size={32} />
          <div>
            <div className="text-[12px] font-semibold text-emerald-700">Step {step + 1} of 2</div>
            <div className="text-[18px] font-bold text-stone-900 leading-tight">
              {step === 0 ? 'How do you invest?' : 'Pick a few stocks to track'}
            </div>
          </div>
        </div>

        <div className="flex gap-1.5 mb-5">
          {[0, 1].map(i => (
            <span key={i} className={`h-1 rounded-full flex-1 ${i <= step ? 'bg-emerald-600' : 'bg-stone-200'}`} />
          ))}
        </div>

        {step === 0 ? (
          <div className="space-y-2">
            <p className="text-[13px] text-stone-500 mb-3">
              Finch uses this to filter market noise and judge news against your time horizon.
            </p>
            {STYLES.map(s => {
              const Icon = s.icon;
              const on = selectedStyle === s.k;
              return (
                <button
                  key={s.k}
                  type="button"
                  onClick={() => setSelectedStyle(s.k)}
                  className={`w-full flex items-start gap-3 p-3.5 rounded-2xl border text-left transition-all ${
                    on ? 'border-emerald-500 bg-emerald-50/40' : 'border-stone-200 hover:border-stone-300 bg-white'
                  }`}
                >
                  <div className={`w-8 h-8 rounded-xl flex items-center justify-center flex-shrink-0 mt-0.5 ${on ? 'bg-emerald-600 text-white' : 'bg-stone-100 text-stone-500'}`}>
                    <Icon className="w-4 h-4" />
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="text-[14px] font-bold text-stone-900">{s.title}</div>
                    <div className="text-[12.5px] text-stone-500 leading-snug mt-0.5">{s.sub}</div>
                  </div>
                </button>
              );
            })}
          </div>
        ) : (
          <div>
            <p className="text-[13px] text-stone-500 mb-3">
              Select a few names you own or follow — you can also connect your brokerage anytime in Portfolio.
            </p>
            <div className="flex flex-wrap gap-2 mb-4">
              {Array.from(new Set([...STARTER_TICKERS, ...picked])).map(sym => {
                const on = picked.includes(sym);
                return (
                  <button
                    key={sym}
                    type="button"
                    onClick={() => toggleTicker(sym)}
                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-[13px] font-bold border transition-colors ${
                      on
                        ? 'bg-emerald-600 border-emerald-600 text-white'
                        : 'bg-white border-stone-200 text-stone-700 hover:border-stone-300'
                    }`}
                  >
                    {on ? <Check className="w-3.5 h-3.5" /> : <Plus className="w-3.5 h-3.5 text-stone-400" />}
                    {sym}
                  </button>
                );
              })}
            </div>
            <div className="flex items-center gap-2 border border-stone-200 rounded-xl px-3 py-2 focus-within:border-emerald-400">
              <input
                value={customTicker}
                onChange={e => setCustomTicker(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && (e.preventDefault(), addCustom())}
                placeholder="Add another ticker (e.g. PLTR, TSM)…"
                className="flex-1 text-[13.5px] bg-transparent uppercase placeholder:normal-case focus:outline-none"
              />
              <button
                type="button"
                onClick={addCustom}
                disabled={!customTicker.trim()}
                className="text-[12.5px] font-bold text-emerald-700 disabled:text-stone-300"
              >
                Add
              </button>
            </div>
          </div>
        )}

        <div className="flex items-center gap-2.5 mt-6">
          {step === 1 && (
            <button
              type="button"
              onClick={() => setStep(0)}
              className="text-[13px] font-semibold text-stone-500 hover:text-stone-900 py-2"
            >
              ← Back
            </button>
          )}
          <button
            type="button"
            disabled={saving}
            onClick={() => (step === 0 ? setStep(1) : finish())}
            className="ml-auto rounded-xl px-5 py-2.5 text-[14px] font-bold text-white bg-emerald-600 hover:bg-emerald-700 transition-colors disabled:opacity-50"
          >
            {saving ? 'Setting up…' : step === 0 ? 'Continue' : picked.length > 0 ? `Start with ${picked.length} stock${picked.length === 1 ? '' : 's'} →` : 'Enter Finch →'}
          </button>
        </div>

        {onSkip && (
          <button
            type="button"
            onClick={onSkip}
            className="block mx-auto mt-3 text-xs text-stone-400 underline underline-offset-[3px] hover:text-stone-700 transition-colors"
          >
            Skip setup for now
          </button>
        )}
      </div>
    </div>
  );
}
