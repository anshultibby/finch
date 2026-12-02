'use client';

/**
 * ThesisModal — write or edit a stock thesis right in place (from Today,
 * Portfolio, or anywhere else) without detouring to the stock page first.
 */
import React, { useEffect, useState } from 'react';
import { Feather, Sparkles, Loader2, X } from 'lucide-react';
import { useNavigation } from '@/contexts/NavigationContext';
import { thesesApi, type Thesis, type ThesisStance } from '@/lib/api';

const STANCES: { key: ThesisStance; label: string }[] = [
  { key: 'own', label: 'I own it' },
  { key: 'watch', label: 'Watching' },
  { key: 'avoid', label: 'Avoiding' },
];

const COPY: Record<ThesisStance, { why: string; whyPh: string; breaks: string; breaksPh: string }> = {
  own: {
    why: 'Why do you own it?',
    whyPh: 'e.g. Cloud & AI revenue compounding 20%+ while operating margins expand',
    breaks: 'What would make you sell?',
    breaksPh: 'e.g. Revenue growth slows below 12% for two straight quarters',
  },
  watch: {
    why: 'Why are you watching it?',
    whyPh: 'e.g. Dominant category leader waiting for valuation to reset below 25x FCF',
    breaks: 'What would make you buy — or move on?',
    breaksPh: 'e.g. Buy if multiple compresses under 25x with thesis intact; drop if share loss accelerates',
  },
  avoid: {
    why: 'Why are you avoiding it?',
    whyPh: 'e.g. Core business facing structural margin pressure and rising debt',
    breaks: 'What would change your mind?',
    breaksPh: 'e.g. Two quarters of positive organic growth and net debt under 2x EBITDA',
  },
};

export default function ThesisModal({
  symbol: initialSymbol,
  held = false,
  existing,
  onClose,
  onSaved,
}: {
  symbol?: string;
  held?: boolean;
  existing?: Thesis | null;
  onClose: () => void;
  onSaved: (thesis: Thesis) => void;
}) {
  const { openChatWithPrompt } = useNavigation();
  const [symbol, setSymbol] = useState((existing?.symbol || initialSymbol || '').toUpperCase());
  const [stance, setStance] = useState<ThesisStance>(existing?.stance || (held ? 'own' : 'watch'));
  const [why, setWhy] = useState(existing?.why || '');
  const [breaks, setBreaks] = useState(existing?.breaks || '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const lockedSymbol = Boolean(existing?.symbol || initialSymbol);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const cleanSymbol = symbol.trim().toUpperCase().replace(/[^A-Z0-9.-]/g, '');

  const save = async () => {
    if (!cleanSymbol) { setError('Enter a stock ticker first.'); return; }
    if (!why.trim()) { setError('Write one sentence on why — that’s what Finch checks against.'); return; }
    if (!breaks.trim()) { setError(`Answer “${COPY[stance].breaks}” — every alert gets judged against this line.`); return; }
    setSaving(true);
    setError(null);
    try {
      const saved = await thesesApi.save(cleanSymbol, {
        why: why.trim(),
        breaks: breaks.trim(),
        stance,
      });
      onSaved(saved);
      onClose();
    } catch {
      setError("Couldn't save your thesis right now. Try again.");
    } finally {
      setSaving(false);
    }
  };

  const draftWithFinch = () => {
    const sym = cleanSymbol || 'a stock in my portfolio';
    onClose();
    openChatWithPrompt(
      `Help me write my thesis on ${sym}. Ask me why I own or am watching it and push me to make the sell/action trigger concrete and checkable (a number, a date, or an event). When I confirm, save it with save_thesis.`,
      cleanSymbol ? `${cleanSymbol} thesis` : 'Draft thesis',
    );
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/35 backdrop-blur-[2px] flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={cleanSymbol ? `Thesis for ${cleanSymbol}` : 'Add a thesis'}
        className="w-full max-w-lg bg-white rounded-2xl border border-stone-200 shadow-2xl overflow-hidden"
        onClick={e => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-5 py-4 border-b border-stone-100">
          <div className="flex items-center gap-2">
            <div className="w-8 h-8 rounded-xl bg-emerald-50 flex items-center justify-center text-emerald-600">
              <Feather className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-[16px] font-bold text-stone-900">
                {existing ? `Edit ${cleanSymbol} thesis` : cleanSymbol ? `Write your ${cleanSymbol} thesis` : 'Add a thesis'}
              </h2>
              <p className="text-[12px] text-stone-500">
                Finch judges every price move, filing, and earnings print against your words.
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            aria-label="Close"
            className="p-1.5 rounded-lg text-stone-400 hover:text-stone-700 hover:bg-stone-100 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-4">
          {!lockedSymbol && (
            <div>
              <label className="block text-[13px] font-bold text-stone-700 mb-1.5">Ticker</label>
              <input
                autoFocus
                value={symbol}
                onChange={e => setSymbol(e.target.value.toUpperCase())}
                placeholder="e.g. NVDA, AAPL, MSFT"
                className="w-full border border-stone-200 rounded-xl px-3.5 py-2.5 text-[14.5px] font-semibold uppercase placeholder:normal-case placeholder:font-normal focus:outline-none focus:border-emerald-400"
              />
            </div>
          )}

          <div>
            <div className="text-[12.5px] font-bold text-stone-500 mb-1.5">Your stance</div>
            <div className="flex gap-1.5">
              {STANCES.map(s => (
                <button
                  key={s.key}
                  type="button"
                  onClick={() => setStance(s.key)}
                  className={`px-3.5 py-1.5 rounded-full text-[13px] font-semibold border transition-colors ${
                    stance === s.key
                      ? 'bg-emerald-50 border-emerald-400 text-emerald-800'
                      : 'bg-white border-stone-200 text-stone-600 hover:border-stone-300'
                  }`}
                >
                  {s.label}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label className="block text-[13.5px] font-bold text-stone-800 mb-1.5">{COPY[stance].why}</label>
            <textarea
              autoFocus={lockedSymbol}
              value={why}
              onChange={e => setWhy(e.target.value)}
              rows={2}
              placeholder={COPY[stance].whyPh}
              className="w-full border border-stone-200 rounded-xl px-3.5 py-2.5 text-[14px] text-stone-900 placeholder:text-stone-400 focus:outline-none focus:border-emerald-400"
            />
          </div>

          <div>
            <label className="block text-[13.5px] font-bold text-stone-800 mb-1.5">{COPY[stance].breaks}</label>
            <textarea
              value={breaks}
              onChange={e => setBreaks(e.target.value)}
              rows={2}
              placeholder={COPY[stance].breaksPh}
              className="w-full border border-stone-200 rounded-xl px-3.5 py-2.5 text-[14px] text-stone-900 placeholder:text-stone-400 focus:outline-none focus:border-emerald-400"
            />
          </div>

          {error && <p className="text-[12.5px] font-medium text-red-600">{error}</p>}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-3.5 bg-stone-50/80 border-t border-stone-100">
          <button
            type="button"
            onClick={draftWithFinch}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-emerald-50 text-emerald-800 hover:bg-emerald-100 text-[13px] font-bold transition-colors"
          >
            <Sparkles className="w-3.5 h-3.5 text-emerald-600" />
            Draft with Finch
          </button>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="px-3.5 py-2 text-[13px] font-semibold text-stone-500 hover:text-stone-800"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={save}
              disabled={saving}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-[13.5px] font-bold transition-colors disabled:opacity-60"
            >
              {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              Save thesis
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
