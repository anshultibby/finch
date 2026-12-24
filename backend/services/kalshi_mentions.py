"""
Kalshi Non-Sports Mentions Tracker & Live Scanner Service (Engine 3).

Combines:
  1. Audited 16-shard OOS scorecard & Empirical Bayes speaker/word base-rate priors
     (backend/ml/kalshi_mentions/artifacts/)
  2. Live Kalshi Public API v2 pre-event L2 orderbook scanner (no API key needed for reads!)
  3. Per-user SQLAlchemy paper/live pick ledger with pre-close Closing Line Value (CLV)
     snapshots, auto-settlement, and a rolling CLV alpha-decay kill-switch.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import desc, select

from core.database import get_db_session
from ml.kalshi_mentions.model import (
    KalshiMentionsModel,
    allocate_event_sizing,
    classify_mention_bucket,
    extract_series,
    is_excluded_mention,
    is_mention_ticker,
    is_sports_mention,
    kalshi_taker_fee_per_contract,
    normalize_word_token,
)
from models.kalshi_mentions import KalshiMentionPick
from utils.logger import get_logger

logger = get_logger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_ARTIFACT_DIR = _BACKEND_DIR / "ml" / "kalshi_mentions" / "artifacts"

# Official Kalshi public read hosts (no auth required for GET /markets and /orderbook)
_DEFAULT_KALSHI_HOSTS = [
    os.getenv("KALSHI_API_BASE_URL", "").strip().rstrip("/"),
    "https://external-api-read.kalshi.com/trade-api/v2",
    "https://api.elections.kalshi.com/trade-api/v2",
]
KALSHI_READ_HOSTS = [h for h in _DEFAULT_KALSHI_HOSTS if h]

_model_lock = threading.Lock()
_model_instance: Optional[KalshiMentionsModel] = None
_scan_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_SCAN_TTL_SECONDS = 180  # 3 min cache for live L2 orderbook scans


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _get_model() -> KalshiMentionsModel:
    global _model_instance
    if _model_instance is not None:
        return _model_instance
    with _model_lock:
        if _model_instance is None:
            priors_path = _ARTIFACT_DIR / "base_rate_priors.json"
            if priors_path.exists():
                _model_instance = KalshiMentionsModel.load(priors_path)
                logger.info(
                    "Loaded KalshiMentionsModel (%d series, %d words)",
                    len(_model_instance.series_stats),
                    len(_model_instance.word_stats),
                )
            else:
                _model_instance = KalshiMentionsModel()
                logger.warning("base_rate_priors.json missing at %s — using default prior", priors_path)
    return _model_instance


def _read_artifact_json(filename: str) -> Optional[Dict[str, Any]]:
    p = _ARTIFACT_DIR / filename
    if p.exists():
        with p.open("r", encoding="utf-8") as f:
            return json.load(f)
    return None


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        s = str(ts).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _pick_to_dict(row: KalshiMentionPick) -> Dict[str, Any]:
    return {
        "id": row.id,
        "ticker": row.ticker,
        "event_ticker": row.event_ticker,
        "series": row.series,
        "bucket": row.bucket,
        "title": row.title,
        "word_label": row.word_label,
        "side": row.side,
        "entry_no_ask_cents": row.entry_no_ask_cents,
        "entry_yes_bid_cents": row.entry_yes_bid_cents,
        "entry_spread_cents": row.entry_spread_cents,
        "model_no_prob": row.model_no_prob,
        "expected_net_roi_pct": row.expected_net_roi_pct,
        "fee_cents": row.fee_cents,
        "contracts": row.contracts,
        "risk_dollars": row.risk_dollars,
        "event_close_time": row.event_close_time.isoformat() if row.event_close_time else None,
        "clv_snapshot_no_cents": row.clv_snapshot_no_cents,
        "clv_snapshot_at": row.clv_snapshot_at.isoformat() if row.clv_snapshot_at else None,
        "clv_cents": row.clv_cents,
        "status": row.status,
        "result": row.result,
        "realized_pnl_dollars": row.realized_pnl_dollars,
        "realized_roi_pct": row.realized_roi_pct,
        "settled_at": row.settled_at.isoformat() if row.settled_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "notes": row.notes,
    }


async def _kalshi_get(client: httpx.AsyncClient, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    last_err: Optional[Exception] = None
    for host in KALSHI_READ_HOSTS:
        url = f"{host}{path}"
        try:
            resp = await client.get(url, params=params, timeout=12.0)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            last_err = e
    raise RuntimeError(f"Kalshi API unreachable across {len(KALSHI_READ_HOSTS)} hosts: {last_err}")


async def _fetch_open_mention_markets(
    client: httpx.AsyncClient,
    max_pages: int = 8,
    min_hours_to_close: float = 2.0,
    max_hours_to_close: float = 336.0,
) -> List[Dict[str, Any]]:
    """
    Scan open Kalshi events/markets for non-sports Mentions contracts within the pre-event window.
    Uses /events?status=open&with_nested_markets=true (far more efficient than paginating millions of parlays!).
    """
    now = _now()
    found: List[Dict[str, Any]] = []
    cursor: Optional[str] = None

    for _ in range(max_pages):
        params: Dict[str, Any] = {
            "status": "open",
            "limit": 200,
            "with_nested_markets": "true",
        }
        if cursor:
            params["cursor"] = cursor
        data = await _kalshi_get(client, "/events", params=params)
        events = data.get("events") or []
        for ev in events:
            ev_ticker = str(ev.get("event_ticker") or "")
            series_ticker = str(ev.get("series_ticker") or extract_series(ev_ticker))
            if not is_mention_ticker(series_ticker) and not is_mention_ticker(ev_ticker):
                continue
            if is_excluded_mention(series_ticker) or is_excluded_mention(ev_ticker):
                continue
            for m in ev.get("markets") or []:
                status = str(m.get("status") or "").lower()
                if status not in ("open", "active", ""):
                    continue
                close_dt = _parse_iso(m.get("close_time") or m.get("expected_expiration_time"))
                if close_dt:
                    hrs = (close_dt - now).total_seconds() / 3600.0
                    if hrs < min_hours_to_close or hrs > max_hours_to_close:
                        continue
                else:
                    hrs = None
                m["_event_ticker"] = ev_ticker or m.get("event_ticker") or ""
                m["_event_title"] = ev.get("title") or m.get("title") or ""
                m["_hours_to_close"] = round(hrs, 1) if hrs is not None else None
                found.append(m)
        cursor = data.get("cursor")
        if not cursor:
            break

    return found


async def _fetch_orderbook_top(client: httpx.AsyncClient, ticker: str) -> Dict[str, Any]:
    """Fetch L2 orderbook for a ticker and extract best YES bid, best NO bid (= 100 - YES ask), and top depth."""
    try:
        data = await _kalshi_get(client, f"/markets/{ticker}/orderbook", params={"depth": 5})
        ob = data.get("orderbook") or data
        yes_levels = ob.get("yes") or []
        no_levels = ob.get("no") or []
        # Kalshi orderbook levels are [[price_cents, qty], ...] ascending; highest bid is last
        best_yes_bid = int(yes_levels[-1][0]) if yes_levels else None
        best_yes_bid_qty = int(yes_levels[-1][1]) if yes_levels else 0
        best_no_bid = int(no_levels[-1][0]) if no_levels else None
        best_no_bid_qty = int(no_levels[-1][1]) if no_levels else 0
        # Best YES ask = 100 - best NO bid; Best NO ask = 100 - best YES bid
        best_yes_ask = (100 - best_no_bid) if best_no_bid is not None else None
        best_no_ask = (100 - best_yes_bid) if best_yes_bid is not None else None
        return {
            "yes_bid": best_yes_bid,
            "yes_ask": best_yes_ask,
            "no_ask": best_no_ask,
            "no_ask_depth": best_yes_bid_qty,
            "no_bid_depth": best_no_bid_qty,
        }
    except Exception:
        return {}


async def get_overview_payload() -> Dict[str, Any]:
    """Return audited 16-shard OOS validation scorecard + Empirical Bayes priors summary."""
    def _load() -> Dict[str, Any]:
        scorecard = _read_artifact_json("audited_scorecard.json") or {}
        model = _get_model()

        # Top non-sports series ranked by historical sample size
        top_series = sorted(
            (
                {
                    "series": s,
                    "bucket": classify_mention_bucket(s),
                    "n_markets": n,
                    "yes_rate_pct": round(100.0 * y / n, 1),
                    "no_rate_pct": round(100.0 * (1.0 - y / n), 1),
                }
                for s, (n, y) in model.series_stats.items()
                if n >= 20 and not is_sports_mention(s)
            ),
            key=lambda x: x["n_markets"],
            reverse=True,
        )[:15]

        # Structural high-hit words automatically vetoed by the base-rate filter
        vetoed_words = sorted(
            (
                {
                    "word": w,
                    "n_markets": n,
                    "yes_rate_pct": round(100.0 * y / n, 1),
                }
                for w, (n, y) in model.word_stats.items()
                if n >= model.min_word_obs_for_veto and (y / n) >= model.structural_word_yes_cutoff
            ),
            key=lambda x: (-x["n_markets"], -x["yes_rate_pct"]),
        )[:15]

        return {
            "model_name": "Kalshi Non-Sports Mentions Tracker (Model M1)",
            "strategy_thesis": (
                "Pre-event short-YES (Buy NO) on finite-time speech, press briefing, Fed, interview, "
                "and corporate earnings Mentions markets, using an Empirical Bayes speaker/word base-rate "
                "filter and strict true NO-ask execution. Excludes 3-hour sports broadcast commentary."
            ),
            "scorecard": scorecard,
            "model_summary": {
                "global_non_sports_yes_rate_pct": round(model.global_yes_rate * 100.0, 1),
                "prior_weight": model.prior_weight,
                "structural_word_veto_cutoff_pct": round(model.structural_word_yes_cutoff * 100.0, 1),
                "series_tracked": len(model.series_stats),
                "words_tracked": len(model.word_stats),
            },
            "top_series_priors": top_series,
            "example_vetoed_high_hit_words": vetoed_words,
        }

    return await asyncio.to_thread(_load)


async def scan_live_mentions(
    *,
    bankroll_dollars: float = 10_000.0,
    max_event_risk_pct: float = 2.0,
    min_yes_cents: int = 15,
    max_yes_cents: int = 85,
    max_spread_cents: int = 4,
    min_net_roi_pct: float = 4.0,
    min_hours_to_close: float = 2.0,
    max_hours_to_close: float = 336.0,
    include_skips: bool = False,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Scan live Kalshi non-sports Mentions markets, inspect L2 orderbooks, score EV, and size per event."""
    cache_key = (
        f"{bankroll_dollars}:{max_event_risk_pct}:{min_yes_cents}:{max_yes_cents}:"
        f"{max_spread_cents}:{min_net_roi_pct}:{min_hours_to_close}:{max_hours_to_close}:{include_skips}"
    )
    now_ts = time.time()
    cached = _scan_cache.get(cache_key)
    if not refresh and cached and cached[0] > now_ts:
        return cached[1]

    model = _get_model()
    async with httpx.AsyncClient(headers={"User-Agent": "Finch-KalshiMentions/1.0"}) as client:
        markets = await _fetch_open_mention_markets(
            client,
            min_hours_to_close=min_hours_to_close,
            max_hours_to_close=max_hours_to_close,
        )

        # Fetch L2 orderbooks concurrently (capped concurrency = 10) for top 80 markets by volume
        markets.sort(key=lambda m: int(m.get("volume") or 0), reverse=True)
        shortlist = markets[:80]
        sem = asyncio.Semaphore(10)

        async def _enrich(m: Dict[str, Any]) -> Dict[str, Any]:
            ticker = str(m.get("ticker") or "")
            async with sem:
                ob = await _fetch_orderbook_top(client, ticker)
            yes_bid = ob.get("yes_bid") if ob.get("yes_bid") is not None else int(m.get("yes_bid") or 0)
            yes_ask = ob.get("yes_ask") if ob.get("yes_ask") is not None else int(m.get("yes_ask") or 100)
            if yes_bid <= 0 or yes_ask >= 100 or yes_ask < yes_bid:
                # Fallback to last_price only for skipped display, marked illiquid
                lp = int(m.get("last_price") or 50)
                yes_bid = max(1, lp - 5)
                yes_ask = min(99, lp + 5)

            score = model.score_contract(
                ticker=ticker,
                event_ticker=str(m.get("_event_ticker") or m.get("event_ticker") or ""),
                yes_sub_title=m.get("yes_sub_title"),
                title=m.get("title") or m.get("_event_title"),
                yes_bid_cents=yes_bid,
                yes_ask_cents=yes_ask,
                min_yes_cents=min_yes_cents,
                max_yes_cents=max_yes_cents,
                max_spread_cents=max_spread_cents,
                min_net_roi_pct=min_net_roi_pct,
            )
            row = score.to_dict()
            row["title"] = m.get("title") or m.get("_event_title") or ticker
            row["word_label"] = m.get("yes_sub_title") or score.word_token
            row["volume"] = int(m.get("volume") or 0)
            row["open_interest"] = int(m.get("open_interest") or 0)
            row["no_ask_depth"] = int(ob.get("no_ask_depth") or 0)
            row["close_time"] = m.get("close_time") or m.get("expected_expiration_time")
            row["hours_to_close"] = m.get("_hours_to_close")
            return row

        scored = await asyncio.gather(*[_enrich(m) for m in shortlist])

    sized = allocate_event_sizing(
        list(scored),
        bankroll_dollars=bankroll_dollars,
        max_event_risk_pct=max_event_risk_pct,
    )
    actionable = [s for s in sized if s["signal"] == "BUY_NO"]
    actionable.sort(key=lambda x: x["expected_net_roi_pct"], reverse=True)
    skipped = [s for s in sized if s["signal"] != "BUY_NO"]

    payload = {
        "scanned_at": _now().isoformat(),
        "total_open_non_sports_mentions": len(markets),
        "orderbooks_checked": len(shortlist),
        "actionable_count": len(actionable),
        "unique_events_actionable": len({a["event_ticker"] for a in actionable}),
        "params": {
            "bankroll_dollars": bankroll_dollars,
            "max_event_risk_pct": max_event_risk_pct,
            "yes_band_cents": [min_yes_cents, max_yes_cents],
            "max_spread_cents": max_spread_cents,
            "min_net_roi_pct": min_net_roi_pct,
        },
        "signals": actionable,
        "skipped": skipped[:30] if include_skips else [],
    }
    _scan_cache[cache_key] = (now_ts + _SCAN_TTL_SECONDS, payload)
    return payload


async def log_pick(user_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Log a Kalshi Mentions NO pick to the user's paper/live CLV tracker."""
    ticker = str(payload["ticker"]).strip().upper()
    event_ticker = str(payload.get("event_ticker") or "-".join(ticker.split("-")[:2])).strip().upper()
    series = extract_series(event_ticker)
    bucket = payload.get("bucket") or classify_mention_bucket(series)
    title = str(payload.get("title") or ticker)
    word_label = str(payload.get("word_label") or normalize_word_token(payload.get("yes_sub_title"), title))

    entry_no_ask = int(payload["entry_no_ask_cents"])
    entry_yes_bid = int(payload.get("entry_yes_bid_cents", max(1, 100 - entry_no_ask)))
    entry_spread = int(payload.get("entry_spread_cents", 0))
    contracts = max(1, int(payload.get("contracts", 100)))

    fee_dollars = kalshi_taker_fee_per_contract(entry_no_ask, contracts=contracts, rate=0.07)
    unit_cost = entry_no_ask / 100.0 + fee_dollars
    risk_dollars = round(contracts * unit_cost, 2)

    model = _get_model()
    if payload.get("model_no_prob") is not None and payload.get("expected_net_roi_pct") is not None:
        model_no_prob = float(payload["model_no_prob"])
        exp_roi = float(payload["expected_net_roi_pct"])
    else:
        sc = model.score_contract(
            ticker=ticker,
            event_ticker=event_ticker,
            yes_sub_title=word_label,
            title=title,
            yes_bid_cents=entry_yes_bid,
            yes_ask_cents=min(99, entry_yes_bid + entry_spread),
            contracts_for_fee=contracts,
        )
        model_no_prob = sc.blended_no_prob
        exp_roi = sc.expected_net_roi_pct

    pick = KalshiMentionPick(
        id=uuid.uuid4().hex[:12],
        user_id=user_id,
        ticker=ticker,
        event_ticker=event_ticker,
        series=series,
        bucket=bucket,
        title=title,
        word_label=word_label,
        side="no",
        entry_no_ask_cents=entry_no_ask,
        entry_yes_bid_cents=entry_yes_bid,
        entry_spread_cents=entry_spread,
        model_no_prob=round(model_no_prob, 4),
        expected_net_roi_pct=round(exp_roi, 2),
        fee_cents=round(fee_dollars * 100.0, 2),
        contracts=contracts,
        risk_dollars=risk_dollars,
        event_close_time=_parse_iso(payload.get("event_close_time")),
        status="open",
        notes=payload.get("notes"),
    )

    async with get_db_session() as db:
        # Prevent duplicate active pick for same user + ticker
        existing = await db.execute(
            select(KalshiMentionPick).where(
                KalshiMentionPick.user_id == user_id,
                KalshiMentionPick.ticker == ticker,
                KalshiMentionPick.status == "open",
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise ValueError(f"You already have an open tracked pick for {ticker}")
        db.add(pick)
        await db.commit()
        await db.refresh(pick)
        return _pick_to_dict(pick)


async def delete_pick(user_id: str, pick_id: str) -> bool:
    async with get_db_session() as db:
        res = await db.execute(
            select(KalshiMentionPick).where(
                KalshiMentionPick.id == pick_id,
                KalshiMentionPick.user_id == user_id,
            )
        )
        row = res.scalar_one_or_none()
        if row is None:
            return False
        await db.delete(row)
        await db.commit()
        return True


def _compute_tracker_metrics(picks: List[KalshiMentionPick]) -> Dict[str, Any]:
    """Compute live P&L, event-level exposure, and rolling CLV alpha-decay kill-switch."""
    open_picks = [p for p in picks if p.status == "open"]
    settled = [p for p in picks if p.status == "settled" and p.result in ("yes", "no")]

    open_risk = sum(p.risk_dollars for p in open_picks)
    settled_risk = sum(p.risk_dollars for p in settled)
    realized_pnl = sum((p.realized_pnl_dollars or 0.0) for p in settled)
    realized_roi_pct = (100.0 * realized_pnl / settled_risk) if settled_risk > 0 else None
    wins = sum(1 for p in settled if p.result == "no")
    win_rate_pct = (100.0 * wins / len(settled)) if settled else None

    # Rolling CLV across the most recent 30 picks with a CLV snapshot
    clv_vals = [p.clv_cents for p in picks if p.clv_cents is not None][:30]
    avg_clv_cents = round(sum(clv_vals) / len(clv_vals), 2) if clv_vals else None
    clv_pos_pct = round(100.0 * sum(1 for v in clv_vals if v > 0) / len(clv_vals), 1) if clv_vals else None

    # Kill-switch health check (live alpha-decay canary)
    if len(clv_vals) < 10:
        kill_switch = {
            "status": "calibrating",
            "label": f"Collecting CLV ({len(clv_vals)}/10 picks)",
            "message": "Track at least 10 picks through pre-close CLV snapshots to activate alpha-decay monitoring.",
        }
    elif avg_clv_cents is not None and avg_clv_cents >= 2.0:
        kill_switch = {
            "status": "healthy",
            "label": f"Edge Intact ({avg_clv_cents:+.1f}c CLV)",
            "message": "Pre-event YES prices continue drifting down after entry. Keep normal event-capped sizing.",
        }
    elif avg_clv_cents is not None and avg_clv_cents >= 0.5:
        kill_switch = {
            "status": "watch",
            "label": f"Edge Tightening ({avg_clv_cents:+.1f}c CLV)",
            "message": "Pre-event CLV drift has compressed. Cut size to 0.5x and prioritize wider-edge words.",
        }
    else:
        kill_switch = {
            "status": "decay_alert",
            "label": f"Decay Alert ({avg_clv_cents:+.1f}c CLV)",
            "message": "Rolling 30-pick CLV dropped <= +0.5c — bots may have closed the Mentions inefficiency. Pause live sizing.",
        }

    # Open exposure grouped by event_ticker (shows correlated risk concentration!)
    event_exposure: Dict[str, Dict[str, Any]] = {}
    for p in open_picks:
        ev = event_exposure.setdefault(
            p.event_ticker,
            {"event_ticker": p.event_ticker, "series": p.series, "bucket": p.bucket, "word_count": 0, "risk_dollars": 0.0},
        )
        ev["word_count"] += 1
        ev["risk_dollars"] = round(ev["risk_dollars"] + p.risk_dollars, 2)

    return {
        "open_count": len(open_picks),
        "settled_count": len(settled),
        "unique_events_tracked": len({p.event_ticker for p in picks}),
        "open_risk_dollars": round(open_risk, 2),
        "settled_risk_dollars": round(settled_risk, 2),
        "realized_pnl_dollars": round(realized_pnl, 2),
        "realized_roi_pct": round(realized_roi_pct, 2) if realized_roi_pct is not None else None,
        "win_rate_pct": round(win_rate_pct, 1) if win_rate_pct is not None else None,
        "rolling_clv_count": len(clv_vals),
        "avg_clv_cents": avg_clv_cents,
        "positive_clv_pct": clv_pos_pct,
        "kill_switch": kill_switch,
        "open_event_exposure": sorted(event_exposure.values(), key=lambda x: -x["risk_dollars"]),
    }


async def list_picks(user_id: str, limit: int = 100) -> Dict[str, Any]:
    async with get_db_session() as db:
        res = await db.execute(
            select(KalshiMentionPick)
            .where(KalshiMentionPick.user_id == user_id)
            .order_by(desc(KalshiMentionPick.created_at))
            .limit(min(limit, 500))
        )
        rows = list(res.scalars().all())
    return {
        "summary": _compute_tracker_metrics(rows),
        "picks": [_pick_to_dict(r) for r in rows],
    }


async def refresh_and_settle_picks(user_id: str) -> Dict[str, Any]:
    """
    Fetch current Kalshi prices & settlement status for all open picks:
      - If still open: update live CLV snapshot (`current_no_mid - entry_no_ask_cents`).
      - If settled (`yes` or `no`): compute exact realized P&L & ROI net of entry fees.
    """
    async with get_db_session() as db:
        res = await db.execute(
            select(KalshiMentionPick)
            .where(
                KalshiMentionPick.user_id == user_id,
                KalshiMentionPick.status == "open",
            )
            .order_by(desc(KalshiMentionPick.created_at))
        )
        open_rows = list(res.scalars().all())
        if not open_rows:
            return {"updated": 0, "settled": 0, **(await list_picks(user_id))}

        updated = 0
        settled_cnt = 0
        now = _now()

        async with httpx.AsyncClient(headers={"User-Agent": "Finch-KalshiMentions/1.0"}) as client:
            for row in open_rows:
                try:
                    data = await _kalshi_get(client, f"/markets/{row.ticker}")
                    mkt = data.get("market") or data
                except Exception as e:
                    logger.warning("Could not refresh Kalshi market %s: %s", row.ticker, e)
                    continue

                m_result = str(mkt.get("result") or "").lower()
                if m_result in ("yes", "no"):
                    won = 1.0 if m_result == row.side else 0.0
                    payout = row.contracts * won
                    pnl = round(payout - row.risk_dollars, 2)
                    roi = round(100.0 * pnl / row.risk_dollars, 2) if row.risk_dollars > 0 else 0.0
                    row.status = "settled"
                    row.result = m_result
                    row.realized_pnl_dollars = pnl
                    row.realized_roi_pct = roi
                    row.settled_at = now
                    settled_cnt += 1
                    updated += 1
                else:
                    # Update live pre-close CLV snapshot using current NO mid price
                    yes_bid = mkt.get("yes_bid")
                    yes_ask = mkt.get("yes_ask")
                    last_p = mkt.get("last_price")
                    if yes_bid is not None and yes_ask is not None and 0 < yes_bid <= yes_ask < 100:
                        no_mid = 100.0 - 0.5 * (float(yes_bid) + float(yes_ask))
                    elif last_p is not None and 1 <= int(last_p) <= 99:
                        no_mid = 100.0 - float(last_p)
                    else:
                        continue
                    row.clv_snapshot_no_cents = round(no_mid, 2)
                    row.clv_snapshot_at = now
                    row.clv_cents = round(no_mid - float(row.entry_no_ask_cents), 2)
                    updated += 1

        await db.commit()

    latest = await list_picks(user_id)
    return {"updated": updated, "settled": settled_cnt, **latest}
