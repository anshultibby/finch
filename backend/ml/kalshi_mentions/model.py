"""
Kalshi Non-Sports Mentions Empirical Bayes Base-Rate Model & Risk Allocator (Engine 3).

Grounded in audited 2025-2026 Kalshi trade-tape research:
  - Non-sports Mentions (speeches, press briefings, Fed conferences, late-night interviews,
    corporate earnings calls) exhibit persistent pre-event YES overpricing (+8 to +17 pp)
    due to finite-time conjunction/base-rate neglect and lack of external market anchors.
  - 3-hour Sports-Announcer Mentions (NFL/NBA/MLB/NCAA broadcasts) are explicitly excluded
    (control group failed OOS at -2.17% ROI).
  - Execution uses TRUE NO-ASK pricing (100 - best_yes_bid), exact Kalshi quadratic taker
    fees ceil(0.07 * C * P * (1-P)), spread caps, and event-level correlation risk caps.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 3-hour broadcast commentary series excluded from the strategy (negative control group)
SPORTS_MENTION_PREFIXES: Tuple[str, ...] = (
    "KXNFL", "KXNBA", "KXMLB", "KXNCAA", "KXNHL", "KXWNBA",
    "KXSNF", "KXTNF", "KXMNF", "KXUFC", "KXPGA", "KXSB",
    "KXSUPERBOWL", "KXEPL", "KXUCL", "KXATP", "KXWTA", "KXF1",
    "KXMLS", "KXMARMAD", "KXWMARMAD", "KXMASTERS", "KXUSOPEN",
)

# High-level speaker/domain buckets for clean UI grouping and hierarchical shrinkage
BUCKET_PATTERNS: List[Tuple[str, Tuple[str, ...]]] = [
    ("Fed & Macro", ("KXFED", "KXJPOW", "KXPOWELL", "KXFOMC", "KXECON")),
    ("Corporate Earnings", ("KXEARNINGS", "KXEARN")),
    ("Press Briefings & Congress", ("KXSECPRESS", "KXLEAVITT", "KXCONGRESS", "KXSENATE", "KXHOUSE", "KXSCOTUS")),
    ("Late Night & Media", ("KXLATENIGHT", "KXKIMMEL", "KXCOLBERT", "KXMAHER", "KX60MIN", "KXFTN", "KXNEWSNATION", "KXMRBEAST", "KXSWIFT", "KXJOEROGAN", "KXPOD")),
    ("Political Speeches", ("KXTRUMP", "KXVANCE", "KXMAMDANI", "KXKAMALA", "KXBERNIE", "KXNEWSOM", "KXHEGSETH", "KXMELANIA", "KXBIDEN", "KXELON", "KXOBAMA")),
]


# Multi-week/month "say anytime before date X" & heavily-arbed Fed/Macro series excluded
# (violates finite-time speech constraint or heavily arbed by macro desks)
EXCLUDED_MENTION_PREFIXES: Tuple[str, ...] = (
    "KXFED", "KXJPOW", "KXPOWELL", "KXFOMC",
)


def extract_series(ticker_or_event: str) -> str:
    return str(ticker_or_event or "").split("-")[0].strip().upper()


def is_mention_ticker(ticker_or_event: str) -> bool:
    """Only finite single-event *MENTION* contracts (excludes multi-week *SAY* / *SAYMONTH* series)."""
    s = extract_series(ticker_or_event)
    return "MENTION" in s


def is_excluded_mention(ticker_or_event: str) -> bool:
    """Exclude 3h sports broadcasts, multi-week *SAY* contracts, and heavily-arbed Fed pressers."""
    s = extract_series(ticker_or_event)
    return is_sports_mention(s) or s.startswith(EXCLUDED_MENTION_PREFIXES) or ("SAY" in s and "MENTION" not in s)


def is_sports_mention(ticker_or_event: str) -> bool:
    s = extract_series(ticker_or_event)
    return s.startswith(SPORTS_MENTION_PREFIXES)


def classify_mention_bucket(ticker_or_event: str) -> str:
    s = extract_series(ticker_or_event)
    if is_sports_mention(s):
        return "Sports Broadcast (Excluded)"
    for label, prefixes in BUCKET_PATTERNS:
        if s.startswith(prefixes):
            return label
    return "Other Speeches & Events"


def normalize_word_token(yes_sub_title: Optional[str], title: Optional[str] = None) -> str:
    """Normalize Kalshi Mentions word/phrase label to a canonical token for base-rate lookup."""
    raw = (yes_sub_title or "").strip()
    if not raw and title:
        # Try quoted phrase in title: Will Trump say "Argentina" before ...
        m = re.search(r'"([^"]+)"', title)
        if m:
            raw = m.group(1)
        else:
            m2 = re.search(r'\bsay\s+([A-Za-z0-9\s\-/]+?)\s+(?:at|during|before|in|on)\b', title, re.I)
            if m2:
                raw = m2.group(1)
    # Strip leading "Yes " / trailing punctuation / multiple spaces
    cleaned = re.sub(r"^(yes|no)\s*[:\-]\s*", "", raw, flags=re.I)
    cleaned = re.sub(r"[^a-z0-9\s/+-]", "", cleaned.lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:64] if cleaned else "unknown"


def kalshi_taker_fee_per_contract(price_cents: float, contracts: int = 100, rate: float = 0.07) -> float:
    """Exact Kalshi quadratic fee per contract in dollars: ceil(rate * C * P * (1-P) * 100) / (100 * C)."""
    p = max(0.01, min(0.99, float(price_cents) / 100.0))
    c = max(1, int(contracts))
    if rate <= 0.0:
        return 0.0
    total_fee_cents = math.ceil(rate * c * p * (1.0 - p) * 100.0 - 1e-12)
    return total_fee_cents / (100.0 * c)


@dataclass
class MentionScore:
    ticker: str
    event_ticker: str
    series: str
    bucket: str
    word_token: str
    yes_bid_cents: int
    no_ask_cents: int
    spread_cents: int
    market_no_prob: float
    prior_no_prob: float
    blended_no_prob: float
    fee_cents: float
    expected_net_roi_pct: float
    edge_pp: float
    series_n: int
    series_yes_rate: float
    word_n: int
    word_yes_rate: Optional[float]
    signal: str          # "BUY_NO" | "SKIP_HIGH_HIT_WORD" | "SKIP_SPREAD" | "SKIP_PRICE_BAND" | "SKIP_LOW_EDGE"
    skip_reason: Optional[str]
    quarter_kelly_frac: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class KalshiMentionsModel:
    """
    Hierarchical Empirical Bayes base-rate model for Kalshi Non-Sports Mentions.

    Hierarchy:
      global non-sports YES rate (mu_0)
        -> bucket YES rate (Fed, Earnings, Press Briefings, Late Night, Political Speeches)
          -> series YES rate (e.g. KXFEDMENTION, KXTRUMPMENTION)
            -> (series, word) and global word YES rate (filters out near-certain structural words!)
    """

    def __init__(
        self,
        global_yes_rate: float = 0.42,
        bucket_stats: Optional[Dict[str, Tuple[int, int]]] = None,
        series_stats: Optional[Dict[str, Tuple[int, int]]] = None,
        word_stats: Optional[Dict[str, Tuple[int, int]]] = None,
        series_word_stats: Optional[Dict[str, Tuple[int, int]]] = None,
        prior_weight: float = 0.35,
        structural_word_yes_cutoff: float = 0.72,
        min_word_obs_for_veto: int = 3,
    ):
        self.global_yes_rate = float(global_yes_rate)
        self.bucket_stats: Dict[str, Tuple[int, int]] = bucket_stats or {}
        self.series_stats: Dict[str, Tuple[int, int]] = series_stats or {}
        self.word_stats: Dict[str, Tuple[int, int]] = word_stats or {}
        self.series_word_stats: Dict[str, Tuple[int, int]] = series_word_stats or {}
        # Blend weight on Empirical Bayes prior vs market implied YES probability.
        # Note: even when market_yes is 60%, Kalshi Mentions empirically resolve YES
        # ~10-15pp lower than implied; blending EB prior + calibration haircut captures both.
        self.prior_weight = float(prior_weight)
        self.structural_word_yes_cutoff = float(structural_word_yes_cutoff)
        self.min_word_obs_for_veto = int(min_word_obs_for_veto)

    @classmethod
    def fit_from_records(
        cls,
        records: Iterable[Dict[str, Any]],
        prior_weight: float = 0.35,
        structural_word_yes_cutoff: float = 0.72,
    ) -> "KalshiMentionsModel":
        """Fit strictly from resolved non-sports Mentions records (each has event_ticker, yes_sub_title, title, result)."""
        total_n = 0
        total_yes = 0
        b_stats: Dict[str, List[int]] = {}
        s_stats: Dict[str, List[int]] = {}
        w_stats: Dict[str, List[int]] = {}
        sw_stats: Dict[str, List[int]] = {}

        for r in records:
            ev = r.get("event_ticker") or r.get("ticker") or ""
            if is_excluded_mention(ev) or not is_mention_ticker(ev):
                continue
            res = str(r.get("result") or "").lower()
            if res not in ("yes", "no"):
                continue
            y = 1 if res == "yes" else 0
            series = extract_series(ev)
            bucket = classify_mention_bucket(series)
            word = normalize_word_token(r.get("yes_sub_title"), r.get("title"))

            total_n += 1
            total_yes += y

            for d, k in (
                (b_stats, bucket),
                (s_stats, series),
                (w_stats, word),
                (sw_stats, f"{series}::{word}"),
            ):
                if k not in d:
                    d[k] = [0, 0]
                d[k][0] += 1
                d[k][1] += y

        global_rate = (total_yes / total_n) if total_n > 0 else 0.42
        return cls(
            global_yes_rate=global_rate,
            bucket_stats={k: (v[0], v[1]) for k, v in b_stats.items()},
            series_stats={k: (v[0], v[1]) for k, v in s_stats.items()},
            word_stats={k: (v[0], v[1]) for k, v in w_stats.items()},
            series_word_stats={k: (v[0], v[1]) for k, v in sw_stats.items()},
            prior_weight=prior_weight,
            structural_word_yes_cutoff=structural_word_yes_cutoff,
        )

    def estimate_prior_yes_prob(self, series: str, word_token: str) -> Tuple[float, Dict[str, Any]]:
        """Hierarchical Empirical Bayes shrinkage: global -> bucket -> series -> word -> (series, word)."""
        s = extract_series(series)
        bucket = classify_mention_bucket(s)

        # 1. Bucket shrunk toward global (m = 20)
        bn, by = self.bucket_stats.get(bucket, (0, 0))
        p_bucket = (by + 20.0 * self.global_yes_rate) / (bn + 20.0)

        # 2. Series shrunk toward bucket (m = 15)
        sn, sy = self.series_stats.get(s, (0, 0))
        p_series = (sy + 15.0 * p_bucket) / (sn + 15.0)

        # 3. Word-level shrunk toward series (prefer series-specific word history when available)
        swn, swy = self.series_word_stats.get(f"{s}::{word_token}", (0, 0))
        wn, wy = self.word_stats.get(word_token, (0, 0))

        # Global word shrinkage (m = 8), then series-word shrinkage (m = 4)
        p_word_global = (wy + 8.0 * p_series) / (wn + 8.0) if word_token != "unknown" else p_series
        p_eb = (swy + 4.0 * p_word_global) / (swn + 4.0) if swn > 0 else p_word_global

        # Raw empirical word hit rate (for structural-word veto)
        eff_word_n = swn if swn >= self.min_word_obs_for_veto else wn
        eff_word_rate = (swy / swn) if swn >= self.min_word_obs_for_veto else ((wy / wn) if wn >= self.min_word_obs_for_veto else None)

        return float(max(0.02, min(0.98, p_eb))), {
            "bucket": bucket,
            "series_n": sn,
            "series_yes_rate": round(p_series, 4),
            "word_n": eff_word_n,
            "word_yes_rate": round(eff_word_rate, 4) if eff_word_rate is not None else None,
        }

    def score_contract(
        self,
        *,
        ticker: str,
        event_ticker: str,
        yes_sub_title: Optional[str],
        title: Optional[str],
        yes_bid_cents: int,
        yes_ask_cents: int,
        min_yes_cents: int = 15,
        max_yes_cents: int = 85,
        max_spread_cents: int = 4,
        min_net_roi_pct: float = 4.0,
        contracts_for_fee: int = 100,
    ) -> MentionScore:
        """Score a single live or historical Mentions contract using TRUE NO ASK = 100 - yes_bid."""
        series = extract_series(event_ticker or ticker)
        word = normalize_word_token(yes_sub_title, title)

        # True NO ask is what a taker pays to buy NO = 100 - best YES bid
        no_ask = max(1, min(99, 100 - int(yes_bid_cents)))
        spread = max(0, int(yes_ask_cents) - int(yes_bid_cents))
        yes_mid = 0.5 * (yes_bid_cents + yes_ask_cents)
        mkt_yes_prob = max(0.01, min(0.99, yes_mid / 100.0))
        mkt_no_prob = 1.0 - mkt_yes_prob

        prior_yes, meta = self.estimate_prior_yes_prob(series, word)
        prior_no = 1.0 - prior_yes

        # Empirical optimism-tax calibration: blend market with EB prior + documented Mentions optimism haircut.
        # Because retail overprices YES even conditional on price, shrinking market YES toward the
        # speaker/word EB prior (and applying a modest 0.90x skepticism multiplier on market YES in 15-85c)
        # gives a conservative posterior YES probability.
        blended_yes = (1.0 - self.prior_weight) * (mkt_yes_prob * 0.92) + self.prior_weight * prior_yes
        blended_yes = max(0.02, min(0.98, blended_yes))
        blended_no = 1.0 - blended_yes

        fee_dollars = kalshi_taker_fee_per_contract(no_ask, contracts=contracts_for_fee, rate=0.07)
        cost_dollars = no_ask / 100.0 + fee_dollars
        expected_net_roi_pct = 100.0 * (blended_no - cost_dollars) / cost_dollars
        edge_pp = 100.0 * (blended_no - cost_dollars)

        # Quarter-Kelly fraction for binary payout at total cost = cost_dollars
        # Full Kelly f* = (p - c) / (1 - c)
        full_kelly = max(0.0, (blended_no - cost_dollars) / max(0.01, 1.0 - cost_dollars))
        quarter_kelly = min(0.05, 0.25 * full_kelly)

        # Decision rules & explicit vetoes
        signal = "BUY_NO"
        skip_reason: Optional[str] = None

        if is_sports_mention(series):
            signal = "SKIP_SPORTS_CONTROL"
            skip_reason = "3h sports commentary excluded (control group -0.51% OOS)"
        elif is_excluded_mention(series):
            signal = "SKIP_EXCLUDED_SERIES"
            skip_reason = "Multi-week *SAY* or heavily-arbed Fed series excluded (M1 v2 finite-event filter)"
        elif yes_mid < min_yes_cents or yes_mid > max_yes_cents:
            signal = "SKIP_PRICE_BAND"
            skip_reason = f"YES mid {yes_mid:.0f}c outside {min_yes_cents}-{max_yes_cents}c band"
        elif spread > max_spread_cents:
            signal = "SKIP_SPREAD"
            skip_reason = f"Spread {spread}c exceeds max {max_spread_cents}c"
        elif (
            meta["word_yes_rate"] is not None
            and meta["word_n"] >= self.min_word_obs_for_veto
            and meta["word_yes_rate"] >= self.structural_word_yes_cutoff
        ):
            signal = "SKIP_HIGH_HIT_WORD"
            skip_reason = (
                f"Structural high-hit word '{word}' "
                f"({meta['word_yes_rate']*100:.0f}% YES over {meta['word_n']} past events)"
            )
        elif expected_net_roi_pct < min_net_roi_pct:
            signal = "SKIP_LOW_EDGE"
            skip_reason = f"Expected net ROI {expected_net_roi_pct:+.1f}% below {min_net_roi_pct:.1f}% threshold"

        return MentionScore(
            ticker=ticker,
            event_ticker=event_ticker,
            series=series,
            bucket=meta["bucket"],
            word_token=word,
            yes_bid_cents=int(yes_bid_cents),
            no_ask_cents=int(no_ask),
            spread_cents=int(spread),
            market_no_prob=round(mkt_no_prob, 4),
            prior_no_prob=round(prior_no, 4),
            blended_no_prob=round(blended_no, 4),
            fee_cents=round(fee_dollars * 100.0, 2),
            expected_net_roi_pct=round(expected_net_roi_pct, 2),
            edge_pp=round(edge_pp, 2),
            series_n=meta["series_n"],
            series_yes_rate=meta["series_yes_rate"],
            word_n=meta["word_n"],
            word_yes_rate=meta["word_yes_rate"],
            signal=signal,
            skip_reason=skip_reason,
            quarter_kelly_frac=round(quarter_kelly, 4),
        )

    def to_json_dict(self) -> Dict[str, Any]:
        # Keep series/word entries with >=2 observations to keep artifact compact and fast to load
        return {
            "global_yes_rate": round(self.global_yes_rate, 5),
            "prior_weight": self.prior_weight,
            "structural_word_yes_cutoff": self.structural_word_yes_cutoff,
            "min_word_obs_for_veto": self.min_word_obs_for_veto,
            "bucket_stats": {k: list(v) for k, v in self.bucket_stats.items()},
            "series_stats": {k: list(v) for k, v in self.series_stats.items() if v[0] >= 2},
            "word_stats": {k: list(v) for k, v in self.word_stats.items() if v[0] >= 2},
            "series_word_stats": {k: list(v) for k, v in self.series_word_stats.items() if v[0] >= 2},
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as f:
            json.dump(self.to_json_dict(), f, indent=2)

    @classmethod
    def load(cls, path: Path) -> "KalshiMentionsModel":
        with path.open("r", encoding="utf-8") as f:
            d = json.load(f)
        return cls(
            global_yes_rate=d.get("global_yes_rate", 0.42),
            bucket_stats={k: (int(v[0]), int(v[1])) for k, v in (d.get("bucket_stats") or {}).items()},
            series_stats={k: (int(v[0]), int(v[1])) for k, v in (d.get("series_stats") or {}).items()},
            word_stats={k: (int(v[0]), int(v[1])) for k, v in (d.get("word_stats") or {}).items()},
            series_word_stats={k: (int(v[0]), int(v[1])) for k, v in (d.get("series_word_stats") or {}).items()},
            prior_weight=d.get("prior_weight", 0.35),
            structural_word_yes_cutoff=d.get("structural_word_yes_cutoff", 0.72),
            min_word_obs_for_veto=d.get("min_word_obs_for_veto", 3),
        )


def allocate_event_sizing(
    candidates: List[Dict[str, Any]],
    bankroll_dollars: float = 10_000.0,
    max_event_risk_pct: float = 2.0,
    max_word_risk_pct: float = 0.75,
) -> List[Dict[str, Any]]:
    """
    Allocate correlated event-level risk budgets across qualifying BUY_NO signals.

    Words within the same speech (`event_ticker`) are positively correlated; never risk
    full Kelly independently on 10 words from one speech. Cap total risk per `event_ticker`
    at `max_event_risk_pct` of bankroll, split proportionally by `quarter_kelly_frac`.
    """
    by_event: Dict[str, List[Dict[str, Any]]] = {}
    for c in candidates:
        if c.get("signal") == "BUY_NO":
            by_event.setdefault(c["event_ticker"], []).append(c)

    max_event_usd = bankroll_dollars * (max_event_risk_pct / 100.0)
    max_word_usd = bankroll_dollars * (max_word_risk_pct / 100.0)

    for ev, items in by_event.items():
        raw_allocs = []
        for it in items:
            q_usd = bankroll_dollars * float(it.get("quarter_kelly_frac", 0.01))
            raw_allocs.append(min(max_word_usd, max(10.0, q_usd)))
        total_raw = sum(raw_allocs)
        scale = min(1.0, max_event_usd / total_raw) if total_raw > 0 else 0.0

        for it, raw_usd in zip(items, raw_allocs):
            alloc_usd = round(raw_usd * scale, 2)
            no_ask = int(it["no_ask_cents"])
            fee_per_c = kalshi_taker_fee_per_contract(no_ask, contracts=100, rate=0.07)
            unit_cost = no_ask / 100.0 + fee_per_c
            contracts = max(0, int(alloc_usd // unit_cost))
            it["suggested_risk_dollars"] = round(contracts * unit_cost, 2)
            it["suggested_contracts"] = contracts
            it["event_word_count"] = len(items)
            it["event_cap_applied"] = scale < 0.999

    for c in candidates:
        if c.get("signal") != "BUY_NO":
            c["suggested_risk_dollars"] = 0.0
            c["suggested_contracts"] = 0
            c["event_word_count"] = 0
            c["event_cap_applied"] = False

    return candidates
