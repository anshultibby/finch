"""Unit and integration tests for Finch Engine 3: Kalshi Mentions Tracker (Model M1)."""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from ml.kalshi_mentions.model import (
    KalshiMentionsModel,
    allocate_event_sizing,
    classify_mention_bucket,
    is_excluded_mention,
    is_mention_ticker,
    is_sports_mention,
    kalshi_taker_fee_per_contract,
    normalize_word_token,
)
from models.kalshi_mentions import KalshiMentionPick
from services.kalshi_mentions import _compute_tracker_metrics, _ARTIFACT_DIR


def test_kalshi_quadratic_fee_math():
    # At 50c, C=100: ceil(0.07 * 100 * 0.25 * 100) / 10000 = ceil(175)/10000 = 0.0175
    assert kalshi_taker_fee_per_contract(50, contracts=100, rate=0.07) == pytest.approx(0.0175, abs=1e-4)
    # Small-order cent rounding: C=1 at 5c pays full 1c = $0.01
    assert kalshi_taker_fee_per_contract(5, contracts=1, rate=0.07) == pytest.approx(0.01, abs=1e-6)
    # Batched C=100 at 5c pays 0.34c = $0.0034
    assert kalshi_taker_fee_per_contract(5, contracts=100, rate=0.07) == pytest.approx(0.0034, abs=1e-4)
    # Zero maker fee
    assert kalshi_taker_fee_per_contract(50, contracts=100, rate=0.0) == 0.0


def test_series_classification_and_sports_exclusion():
    assert is_mention_ticker("KXTRUMPMENTION-26JAN29-TAR")
    assert not is_mention_ticker("KXTRUMPSAY-26FEB01-TAR")  # multi-week SAY excluded in M1 v2
    assert is_excluded_mention("KXTRUMPSAY-26FEB01-TAR")
    assert is_excluded_mention("KXFEDMENTION-26JAN29-INF")
    assert not is_excluded_mention("KXEARNINGSMENTIONNVDA-26FEB25-BW")
    assert classify_mention_bucket("KXFEDMENTION-26JAN29-INF") == "Fed & Macro"
    assert classify_mention_bucket("KXEARNINGSMENTIONNVDA-26FEB25-BW") == "Corporate Earnings"
    assert classify_mention_bucket("KXLATENIGHTMENTION-26FEB01-NYC") == "Late Night & Media"

    # Negative control: 3-hour sports commentary must be excluded
    assert is_sports_mention("KXNFLMENTION-26JAN18-MVP")
    assert is_sports_mention("KXNBAMENTION-26JAN18-DUNK")
    assert is_sports_mention("KXMLBMENTION-26APR10-HR")
    assert classify_mention_bucket("KXNFLMENTION-26JAN18-MVP") == "Sports Broadcast (Excluded)"


def test_word_normalization():
    assert normalize_word_token("Inflation / CPI") == "inflation / cpi"
    assert normalize_word_token("", 'Will Trump say "Argentina" before Nov 10?') == "argentina"


def test_empirical_bayes_high_hit_word_veto():
    records = [
        # Speaker says "tariff" 4/4 times (100% -> must be vetoed!)
        *[{"event_ticker": f"KXTRUMPMENTION-25M{i}", "yes_sub_title": "Tariff", "result": "yes"} for i in range(4)],
        # Other words mostly resolve NO (1/6 YES -> strong BUY_NO candidate!)
        *[{"event_ticker": f"KXTRUMPMENTION-25M{i}", "yes_sub_title": "Quantum", "result": "no"} for i in range(5)],
        {"event_ticker": "KXTRUMPMENTION-25M9", "yes_sub_title": "Quantum", "result": "yes"},
    ]
    model = KalshiMentionsModel.fit_from_records(records)

    vetoed = model.score_contract(
        ticker="KXTRUMPMENTION-26JAN-TAR",
        event_ticker="KXTRUMPMENTION-26JAN",
        yes_sub_title="Tariff",
        title="Will Trump say Tariff?",
        yes_bid_cents=65,
        yes_ask_cents=67,
    )
    assert vetoed.signal == "SKIP_HIGH_HIT_WORD"
    assert "tariff" in (vetoed.skip_reason or "").lower()

    buy_no = model.score_contract(
        ticker="KXTRUMPMENTION-26JAN-QUA",
        event_ticker="KXTRUMPMENTION-26JAN",
        yes_sub_title="Quantum",
        title="Will Trump say Quantum?",
        yes_bid_cents=55,
        yes_ask_cents=57,
    )
    assert buy_no.signal == "BUY_NO"
    assert buy_no.no_ask_cents == 45
    assert buy_no.expected_net_roi_pct > 4.0

    # Wide spread must be rejected
    wide = model.score_contract(
        ticker="KXTRUMPMENTION-26JAN-WIDE",
        event_ticker="KXTRUMPMENTION-26JAN",
        yes_sub_title="Quantum",
        title="Wide spread",
        yes_bid_cents=50,
        yes_ask_cents=60,
        max_spread_cents=4,
    )
    assert wide.signal == "SKIP_SPREAD"

    # Fed and multi-week SAY must be rejected
    fed = model.score_contract(
        ticker="KXFEDMENTION-26JAN-INF",
        event_ticker="KXFEDMENTION-26JAN",
        yes_sub_title="Quantum",
        title="Fed presser",
        yes_bid_cents=55,
        yes_ask_cents=57,
    )
    assert fed.signal == "SKIP_EXCLUDED_SERIES"

    # Sports broadcast must always be rejected
    sports = model.score_contract(
        ticker="KXNFLMENTION-26JAN-TD",
        event_ticker="KXNFLMENTION-26JAN",
        yes_sub_title="Quantum",
        title="NFL commentary",
        yes_bid_cents=55,
        yes_ask_cents=57,
    )
    assert sports.signal == "SKIP_SPORTS_CONTROL"


def test_event_level_correlation_risk_cap():
    # 10 qualifying words inside the SAME event_ticker should be scaled down to <= 2% of $10,000 = $200 total!
    candidates = [
        {
            "ticker": f"KXTRUMPMENTION-26FEB01-W{i}",
            "event_ticker": "KXTRUMPMENTION-26FEB01",
            "signal": "BUY_NO",
            "no_ask_cents": 45,
            "quarter_kelly_frac": 0.04,
        }
        for i in range(10)
    ]
    sized = allocate_event_sizing(candidates, bankroll_dollars=10_000.0, max_event_risk_pct=2.0)
    total_risk = sum(c["suggested_risk_dollars"] for c in sized)
    assert total_risk <= 200.01
    assert total_risk > 150.0
    assert all(c["event_cap_applied"] for c in sized)


def test_clv_kill_switch_states():
    def _mk_picks(clv_list):
        return [
            KalshiMentionPick(
                id=f"p{i}",
                user_id="u1",
                ticker=f"KXFEDMENTION-26-{i}",
                event_ticker=f"KXFEDMENTION-26-{i}",
                series="KXFEDMENTION",
                bucket="Fed & Macro",
                title="Test",
                word_label=f"w{i}",
                side="no",
                entry_no_ask_cents=50,
                entry_yes_bid_cents=50,
                entry_spread_cents=2,
                model_no_prob=0.65,
                expected_net_roi_pct=20.0,
                fee_cents=1.75,
                contracts=100,
                risk_dollars=51.75,
                clv_cents=c,
                status="open",
            )
            for i, c in enumerate(clv_list)
        ]

    assert _compute_tracker_metrics(_mk_picks([3.0] * 5))["kill_switch"]["status"] == "calibrating"
    assert _compute_tracker_metrics(_mk_picks([4.5] * 12))["kill_switch"]["status"] == "healthy"
    assert _compute_tracker_metrics(_mk_picks([1.2] * 12))["kill_switch"]["status"] == "watch"
    assert _compute_tracker_metrics(_mk_picks([0.1] * 12))["kill_switch"]["status"] == "decay_alert"


def test_production_artifacts_load_cleanly():
    priors_path = _ARTIFACT_DIR / "base_rate_priors.json"
    scorecard_path = _ARTIFACT_DIR / "audited_scorecard.json"
    assert priors_path.exists(), "base_rate_priors.json must exist"
    assert scorecard_path.exists(), "audited_scorecard.json must exist"

    model = KalshiMentionsModel.load(priors_path)
    assert len(model.series_stats) >= 50
    assert len(model.word_stats) >= 200
    assert 0.30 <= model.global_yes_rate <= 0.55
