'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  BookmarkPlus,
  Bot,
  Check,
  FlaskConical,
  Loader2,
  Search,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import {
  biotechModelApi,
  ideasApi,
  tradeAutopsyApi,
  type BiotechModelOverviewResponse,
  type BiotechScoredTrial,
  type BiotechSearchResponse,
  type MistakeGuardResponse,
} from '@/lib/api';
import { useNavigation } from '@/contexts/NavigationContext';
import { ui } from './shared';

export default function BiotechModelPanel({ onIdeaLogged }: { onIdeaLogged?: () => void } = {}) {
  const { openStock, openChatWithPrompt } = useNavigation();
  const [overview, setOverview] = useState<BiotechModelOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);

  // Interactive search & scorer
  const [queryInput, setQueryInput] = useState('');
  const [kalshiPrice, setKalshiPrice] = useState('');
  const [completedMode, setCompletedMode] = useState(false);
  const [searching, setSearching] = useState(false);
  const [scoring, setScoring] = useState(false);
  const [searchResults, setSearchResults] = useState<BiotechSearchResponse | null>(null);
  const [scoredTrial, setScoredTrial] = useState<BiotechScoredTrial | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const ov = await biotechModelApi.getOverview();
      setOverview(ov);
    } catch {
      setError('Could not load Biotech / FDA model overview.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const handleScoreNct = async (nct: string, ticker?: string) => {
    setScoring(true);
    setError(null);
    try {
      const kp = kalshiPrice.trim() ? Number(kalshiPrice) : undefined;
      const res = await biotechModelApi.score({
        nct_id: nct.trim().toUpperCase(),
        ticker: ticker?.trim().toUpperCase() || undefined,
        kalshi_yes_price: kp && kp > 0 && kp < 1 ? kp : undefined,
        completed: completedMode,
      });
      setScoredTrial(res);
    } catch {
      setError(`Could not score ${nct}. Confirm it is a valid ClinicalTrials.gov NCT ID.`);
    } finally {
      setScoring(false);
    }
  };

  const handleSearchOrScore = async (e: React.FormEvent) => {
    e.preventDefault();
    const raw = queryInput.trim().toUpperCase();
    if (!raw) return;
    setError(null);
    if (/^NCT\d{6,}$/.test(raw)) {
      setSearchResults(null);
      await handleScoreNct(raw);
      return;
    }
    setSearching(true);
    try {
      const res = await biotechModelApi.search({ ticker: raw, phase: 'PHASE3', limit: 6 });
      setSearchResults(res);
      if (res.trials.length === 0) {
        setError(`No active Phase 3 industry trials found for ${raw} on ClinicalTrials.gov.`);
      }
    } catch {
      setError(`Search failed for ${raw}.`);
    } finally {
      setSearching(false);
    }
  };

  if (loading) {
    return (
      <div className={`${ui.card} p-5 flex items-center gap-3 text-[13.5px] text-stone-500`}>
        <Loader2 className="h-4 w-4 animate-spin text-emerald-600" />
        Loading Biotech / FDA Outcome Odds Model…
      </div>
    );
  }

  if (!overview) return null;

  const h = overview.highlights;

  return (
    <div className="space-y-3">
      {/* 1. Audited OOS Dark Command Hero */}
      <div className={`${ui.heroDark} p-5`}>
        <div className="pointer-events-none absolute -top-24 -right-16 h-56 w-56 rounded-full bg-indigo-500/20 blur-3xl" />
        <div className="pointer-events-none absolute -bottom-24 left-1/3 h-44 w-44 rounded-full bg-violet-500/15 blur-3xl" />
        <div className="relative flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-500/20 text-indigo-300 border border-indigo-400/30">
                <FlaskConical className="h-4.5 w-4.5" />
              </span>
              <h3 className="text-[17.5px] font-bold text-white tracking-tight">
                Biotech / FDA Outcome Odds Model
              </h3>
              <span className="rounded-full bg-indigo-400/15 border border-indigo-400/30 px-2.5 py-0.5 text-[11px] font-bold text-indigo-200">
                0% Drug Overlap OOS
              </span>
            </div>
            <p className="mt-1.5 text-[12.5px] text-slate-300 max-w-2xl">
              Trained on {overview.dataset_summary.resolved_trials.toLocaleString()} resolved ClinicalTrials.gov v2 Phase 2/3 trials + {overview.dataset_summary.openfda_applications.toLocaleString()} openFDA applications. Calibrated prior vs live options IV &amp; Kalshi odds.
            </p>
          </div>
        </div>

        <div className="relative mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <Kpi
            label="Completed P3 → FDA"
            value={`${h.completed_p3_fda_auc.toFixed(3)} AUC`}
            sub={`vs ${h.completed_p3_base_auc.toFixed(3)} base · n=${h.completed_p3_test_n}`}
            tone="text-indigo-300"
          />
          <Kpi
            label="P2/3 Trial Completion"
            value={`${h.trial_completion_auc.toFixed(3)} AUC`}
            sub={`BSS +${h.trial_completion_bss_pct}% · ECE ${h.trial_completion_ece.toFixed(3)}`}
            tone="text-emerald-400"
          />
          <Kpi
            label="Novel P3 Program"
            value={`${h.novel_p3_program_auc.toFixed(3)} AUC`}
            sub="Q1 1.8% vs Q5 34.6% hit"
            tone="text-white"
          />
          <Kpi
            label="P2 → P3 Advancement"
            value={`${h.phase2_advancement_auc.toFixed(3)} AUC`}
            sub="4-yr drug-disjoint OOS"
            tone="text-slate-100"
          />
        </div>
      </div>

      {/* 2. Interactive Live Trial / Ticker / Kalshi Scorer */}
      <div className={`${ui.card} p-4 sm:p-5`}>
        <div className="text-[14px] font-bold text-gray-900">Score Any Live Clinical Trial or Biotech Ticker</div>
        <p className="mt-0.5 text-[12px] text-stone-500">
          Enter a biotech ticker (e.g. <code className="font-mono">VKTX</code>, <code className="font-mono">ALNY</code>) to find its active Phase 3 trials, or paste an NCT ID directly. Add an optional Kalshi YES price (0.01–0.99) for binary EV &amp; quarter-Kelly sizing.
        </p>

        <form onSubmit={handleSearchOrScore} className="mt-3 flex flex-wrap items-center gap-2">
          <input
            value={queryInput}
            onChange={e => setQueryInput(e.target.value)}
            placeholder="Ticker (VKTX) or NCT ID (NCT07104383)"
            className="flex-1 min-w-[200px] rounded-lg border border-stone-200 px-3 py-1.5 text-[13px] font-medium text-gray-900"
          />
          <input
            type="number"
            step="0.01"
            min="0.01"
            max="0.99"
            value={kalshiPrice}
            onChange={e => setKalshiPrice(e.target.value)}
            placeholder="Kalshi YES (e.g. 0.40)"
            className="w-40 rounded-lg border border-stone-200 px-2.5 py-1.5 text-[13px] tabular-nums text-gray-900"
          />
          <label className="inline-flex items-center gap-1.5 text-[12px] text-stone-600 cursor-pointer">
            <input
              type="checkbox"
              checked={completedMode}
              onChange={e => setCompletedMode(e.target.checked)}
              className="rounded border-stone-300 text-indigo-600"
            />
            Post-P3 (PDUFA)
          </label>
          <button
            type="submit"
            disabled={searching || scoring}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-1.5 text-[12.5px] font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
          >
            {searching || scoring ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />}
            {/^NCT\d{6,}$/i.test(queryInput.trim()) ? 'Score trial' : 'Find & score'}
          </button>
        </form>

        {error && <div className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-[12.5px] text-red-700">{error}</div>}

        {searchResults && searchResults.trials.length > 0 && (
          <div className="mt-3 divide-y divide-stone-100 rounded-xl border border-stone-100">
            {searchResults.trials.map(t => (
              <div key={t.nct_id} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                <div className="min-w-0">
                  <div className="text-[12.5px] font-bold text-gray-900">
                    {t.nct_id} <span className="font-normal text-stone-400">· {t.status} · est. {t.primary_completion_date || 'TBD'}</span>
                  </div>
                  <div className="text-[12px] text-stone-600 truncate">{t.brief_title}</div>
                </div>
                <button
                  onClick={() => handleScoreNct(t.nct_id, searchResults.ticker_info?.ticker || queryInput)}
                  disabled={scoring}
                  className="shrink-0 rounded-full bg-indigo-50 px-3 py-1 text-[12px] font-bold text-indigo-700 hover:bg-indigo-100"
                >
                  Score odds
                </button>
              </div>
            ))}
          </div>
        )}

        {scoredTrial && (
          <div className="mt-3">
            <TrialResultCard
              trial={scoredTrial}
              onOpenStock={openStock}
              onOpenChat={openChatWithPrompt}
              onIdeaLogged={onIdeaLogged}
            />
          </div>
        )}
      </div>

      {/* 3. Actionable Biotech Catalyst Predictions */}
      {overview.featured_trials.length > 0 && (
        <div className={`${ui.card} p-4 sm:p-5`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-[14px] font-bold text-gray-900">Actionable Biotech / FDA Predictions</div>
              <div className="text-[12px] text-stone-500">
                Active Phase 3 catalysts scored vs live MarketData.app ATM options straddles — act via Robinhood MCP, log to your scorecard, or check your Mistake Guard.
              </div>
            </div>
          </div>
          <div className="mt-3 space-y-2.5">
            {overview.featured_trials.map(t => (
              <TrialResultCard
                key={t.nct_id}
                trial={t}
                onOpenStock={openStock}
                onOpenChat={openChatWithPrompt}
                onIdeaLogged={onIdeaLogged}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function TrialResultCard({
  trial,
  onOpenStock,
  onOpenChat,
  onIdeaLogged,
}: {
  trial: BiotechScoredTrial;
  onOpenStock: (sym: string) => void;
  onOpenChat: (prompt: string, title?: string) => void;
  onIdeaLogged?: () => void;
}) {
  const sym = trial.ticker_info?.ticker;
  const primary = trial.predictions[trial.primary_target];
  const comp = trial.predictions.trial_completion;
  const opt = trial.market_edge?.options_comparison;
  const kalshi = trial.market_edge?.kalshi_comparison;
  const lift = primary?.lift_vs_ta_base;

  const [logging, setLogging] = useState(false);
  const [logged, setLogged] = useState(false);
  const [guardChecking, setGuardChecking] = useState(false);
  const [guardResult, setGuardResult] = useState<MistakeGuardResponse['guard'] | null>(null);
  const [actionErr, setActionErr] = useState<string | null>(null);

  const handleTradeRobinhood = () => {
    const label = sym || trial.sponsor;
    const optLine = opt
      ? `Spot $${opt.underlying_price}, ${opt.dte}d ATM straddle ±${(opt.atm_straddle_pct * 100).toFixed(1)}% (IV ${opt.atm_iv != null ? `${(opt.atm_iv * 100).toFixed(0)}%` : 'n/a'}).`
      : '';
    onOpenChat(
      `Act on Biotech / FDA Model prediction for ${label} (${trial.nct_id}, ${trial.experimental_drugs.join(', ') || trial.sponsor}): ` +
      `Model P(FDA)=${(trial.primary_probability * 100).toFixed(1)}% (${lift != null ? `${lift >= 0 ? '+' : ''}${(lift * 100).toFixed(1)}pp vs TA base` : ''}), ` +
      `P(Complete)=${comp ? `${(comp.probability * 100).toFixed(1)}%` : 'n/a'}. ${optLine}\n` +
      `1) Check my Robinhood MCP connection_status() and portfolio_snapshot().\n` +
      `2) Run check_mistake_guard() on ${label} and pull key Phase 1/2 readout or FDA risks via biotech_pipeline.\n` +
      `3) Propose a disciplined position (equity with defined stop or single-leg option >= 3 weeks out if options_enabled) and call review_order + request_trade_approval so I can approve in one click.`,
      `Trade ${label} (${trial.nct_id})`
    );
  };

  const handleDeepDive = () => {
    const label = sym || trial.sponsor;
    onOpenChat(
      `Use biotech_odds and biotech_pipeline to deep-dive ${label} (${trial.nct_id}, ${trial.experimental_drugs.join(', ')}). Calibrated model prior is ${(trial.primary_probability * 100).toFixed(1)}%. Pull Phase 1/2 efficacy papers on PubMed and any FDA review/AdCom docs to update that Bayesian prior and tell me whether options are mispricing this catalyst.`,
      `${label} FDA Readouts`
    );
  };

  const handleLogIdea = async () => {
    if (!sym || logged) return;
    const spot = opt?.underlying_price ?? trial.ticker_info?.price;
    if (!spot || spot <= 0) {
      setActionErr('No live spot price available to log levels.');
      return;
    }
    setLogging(true);
    setActionErr(null);
    try {
      const move = opt?.options_implied_move_pct ?? 0.15;
      const stop = Number((spot * (1 - Math.min(Math.max(move * 0.65, 0.06), 0.25))).toFixed(2));
      const target = Number((spot * (1 + Math.min(Math.max(move * 1.3, 0.12), 0.60))).toFixed(2));
      const conviction = trial.primary_probability >= 0.45 ? 4 : trial.primary_probability >= 0.30 ? 3 : 2;
      await ideasApi.propose({
        symbol: sym,
        catalyst_type: 'fda',
        catalyst_summary: `${trial.nct_id} (${trial.experimental_drugs.slice(0, 2).join(', ') || trial.sponsor}): Model P(FDA) ${(trial.primary_probability * 100).toFixed(1)}%, P(Complete) ${comp ? `${(comp.probability * 100).toFixed(1)}%` : 'n/a'}`,
        thesis: `Calibrated Biotech/FDA model prior (${trial.therapeutic_area.replace(/_/g, ' ')}): ${(trial.primary_probability * 100).toFixed(1)}% vs ${primary?.ta_phase_base_rate != null ? `${(primary.ta_phase_base_rate * 100).toFixed(1)}%` : 'n/a'} TA base. ${opt ? `Options ${opt.dte}d straddle ±${(opt.atm_straddle_pct * 100).toFixed(1)}%.` : ''}`,
        bear_case: trial.caveats?.[0] || 'Binary clinical/FDA event risk; protocol metadata prior does not observe Phase 1/2 p-values or safety readouts.',
        entry_ref: Number(spot.toFixed(2)),
        stop,
        target,
        horizon_days: 15,
        conviction,
        direction: 'long',
        sources: [{ title: `ClinicalTrials.gov ${trial.nct_id}`, url: `https://clinicaltrials.gov/study/${trial.nct_id}` }],
      });
      setLogged(true);
      onIdeaLogged?.();
    } catch (err: any) {
      setActionErr(err?.response?.data?.detail || 'Could not log idea.');
    } finally {
      setLogging(false);
    }
  };

  const handleCheckGuard = async () => {
    if (!sym) return;
    setGuardChecking(true);
    setActionErr(null);
    try {
      const res = await tradeAutopsyApi.evaluateGuard({ symbol: sym, side: 'BUY', amount: 500 });
      setGuardResult(res.guard);
    } catch {
      setActionErr('Could not run Mistake Guard.');
    } finally {
      setGuardChecking(false);
    }
  };

  return (
    <div className="rounded-xl border border-stone-100 bg-stone-50/50 p-3.5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            {sym && (
              <button onClick={() => onOpenStock(sym)} className="text-[14.5px] font-bold text-gray-900 hover:underline">
                {sym}
              </button>
            )}
            <span className="rounded bg-white border border-stone-200 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-stone-600">
              {trial.nct_id}
            </span>
            <span className="text-[12px] font-semibold text-indigo-700">
              {trial.experimental_drugs.slice(0, 2).join(', ') || trial.sponsor}
            </span>
            <span className="text-[11.5px] text-stone-400">
              {trial.therapeutic_area.replace(/_/g, ' ')}
              {trial.primary_completion_date ? ` · est. ${trial.primary_completion_date}` : ''}
            </span>
          </div>
          <div className="mt-1 text-[12px] text-stone-600 line-clamp-2">{trial.brief_title}</div>
        </div>
      </div>

      <div className="mt-2.5 grid grid-cols-2 gap-2 sm:grid-cols-4 text-[12px] tabular-nums">
        <div className="rounded-lg bg-white border border-stone-100 px-2.5 py-1.5">
          <div className="text-[10.5px] text-stone-400">Model P(FDA)</div>
          <div className="font-bold text-gray-900">
            {(trial.primary_probability * 100).toFixed(1)}%
            {lift != null && (
              <span className={`ml-1 text-[11px] ${lift >= 0 ? 'text-emerald-600' : 'text-amber-700'}`}>
                ({lift >= 0 ? '+' : ''}{(lift * 100).toFixed(1)}pp)
              </span>
            )}
          </div>
        </div>
        <div className="rounded-lg bg-white border border-stone-100 px-2.5 py-1.5">
          <div className="text-[10.5px] text-stone-400">P(Complete)</div>
          <div className="font-bold text-gray-900">
            {comp ? `${(comp.probability * 100).toFixed(1)}%` : '—'}
          </div>
        </div>
        <div className="rounded-lg bg-white border border-stone-100 px-2.5 py-1.5">
          <div className="text-[10.5px] text-stone-400">Options Straddle</div>
          <div className="font-bold text-gray-900">
            {opt ? `±${(opt.atm_straddle_pct * 100).toFixed(1)}% (${opt.dte}d)` : '—'}
          </div>
        </div>
        <div className="rounded-lg bg-white border border-stone-100 px-2.5 py-1.5">
          <div className="text-[10.5px] text-stone-400">{kalshi ? 'Kalshi Edge' : 'ATM IV'}</div>
          <div className="font-bold text-gray-900">
            {kalshi
              ? `${kalshi.preferred_side} (${kalshi.prob_edge >= 0 ? '+' : ''}${(kalshi.prob_edge * 100).toFixed(1)}pp)`
              : opt?.atm_iv != null
                ? `${(opt.atm_iv * 100).toFixed(0)}% IV`
                : '—'}
          </div>
        </div>
      </div>

      {/* Direct Action Bar */}
      <div className="mt-2.5 flex flex-wrap items-center gap-2">
        <button
          onClick={handleTradeRobinhood}
          className="inline-flex items-center gap-1.5 rounded-full bg-emerald-600 px-3 py-1 text-[11.5px] font-bold text-white hover:bg-emerald-700"
        >
          <Bot className="h-3.5 w-3.5" />
          Trade via Robinhood
        </button>
        {sym && (
          <button
            onClick={handleLogIdea}
            disabled={logging || logged}
            className="inline-flex items-center gap-1 rounded-full border border-stone-200 bg-white px-3 py-1 text-[11.5px] font-semibold text-gray-800 hover:bg-stone-50 disabled:opacity-60"
          >
            {logging ? <Loader2 className="h-3 w-3 animate-spin" /> : logged ? <Check className="h-3 w-3 text-emerald-600" /> : <BookmarkPlus className="h-3 w-3" />}
            {logged ? 'Logged to Calls' : 'Log to Scorecard'}
          </button>
        )}
        {sym && (
          <button
            onClick={handleCheckGuard}
            disabled={guardChecking}
            className="inline-flex items-center gap-1 rounded-full border border-stone-200 bg-white px-3 py-1 text-[11.5px] font-semibold text-stone-700 hover:bg-stone-50 disabled:opacity-60"
          >
            {guardChecking ? <Loader2 className="h-3 w-3 animate-spin" /> : <ShieldCheck className="h-3 w-3" />}
            Check Guard
          </button>
        )}
        <button
          onClick={handleDeepDive}
          className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-3 py-1 text-[11.5px] font-bold text-indigo-700 hover:bg-indigo-100"
        >
          <Sparkles className="h-3 w-3" />
          Readouts &amp; FDA PDFs
        </button>
      </div>

      {guardResult && (
        <div
          className={`mt-2 rounded-lg px-2.5 py-1.5 text-[11.5px] font-medium ${
            guardResult.verdict === 'clear'
              ? 'bg-emerald-50 text-emerald-800'
              : guardResult.verdict === 'caution'
                ? 'bg-amber-50 text-amber-900'
                : 'bg-red-50 text-red-700'
          }`}
        >
          {guardResult.summary}
        </div>
      )}

      {actionErr && <div className="mt-1.5 text-[11.5px] text-red-600">{actionErr}</div>}

      {trial.caveats && trial.caveats.length > 0 && (
        <div className="mt-2 flex items-start gap-1.5 text-[11.5px] text-amber-800">
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
          <span>{trial.caveats[0]}</span>
        </div>
      )}
    </div>
  );
}

function Kpi({ label, value, sub, tone }: { label: string; value: string; sub: string; tone?: string }) {
  return (
    <div className={ui.heroTile}>
      <div className="text-[11px] font-medium text-slate-400">{label}</div>
      <div className={`mt-0.5 text-[19px] font-bold tabular-nums ${tone || 'text-white'}`}>{value}</div>
      <div className="text-[11px] text-slate-400">{sub}</div>
    </div>
  );
}
