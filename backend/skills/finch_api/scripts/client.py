"""
Finch Backend API client for E2B sandbox.

Lets sandbox code call the backend directly using the injected
FINCH_API_URL, FINCH_AUTH_TOKEN, and FINCH_USER_ID env vars.
Data flows sandbox -> backend -> sandbox without touching agent context.
"""
import os
import json
import urllib.request
import urllib.error
import urllib.parse
from typing import Any, Dict, List, Optional


class FinchAPIError(Exception):
    def __init__(self, status: int, body: str):
        self.status = status
        self.body = body
        super().__init__(f"HTTP {status}: {body}")


class FinchAuthError(FinchAPIError):
    pass


class FinchConnectionError(Exception):
    pass


def _env(var: str) -> str:
    val = os.environ.get(var, "")
    if not val:
        raise RuntimeError(f"{var} is not set — this client only works inside the Finch sandbox")
    return val


def _request(
    method: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    body: Optional[Any] = None,
    timeout: int = 30,
) -> Any:
    api_url = _env("FINCH_API_URL").rstrip("/")
    token = _env("FINCH_AUTH_TOKEN")
    user_id = _env("FINCH_USER_ID")

    params = dict(params or {})
    params.setdefault("user_id", user_id)
    # Drop None values
    params = {k: v for k, v in params.items() if v is not None}

    qs = urllib.parse.urlencode(params, doseq=True)
    url = f"{api_url}{path}?{qs}" if qs else f"{api_url}{path}"

    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "FinchSandbox/1.0",
    }

    if method.upper() in ("POST", "PUT", "PATCH") and body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    else:
        data = None
        if method.upper() == "POST" and body is None:
            data = b""

    req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body_text = e.read().decode(errors="replace")
        if e.code in (401, 403):
            raise FinchAuthError(e.code, body_text)
        raise FinchAPIError(e.code, body_text)
    except urllib.error.URLError as e:
        raise FinchConnectionError(f"Cannot reach backend at {api_url}: {e.reason}")


# ---------------------------------------------------------------------------
# Generic escape hatch
# ---------------------------------------------------------------------------

def finch_api(
    method: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    body: Optional[Any] = None,
) -> Any:
    """Call any backend endpoint. Returns parsed JSON."""
    return _request(method, path, params=params, body=body)


# ---------------------------------------------------------------------------
# Convenience: transactions
# ---------------------------------------------------------------------------

def sync_transactions(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    force_resync: bool = False,
) -> Dict[str, Any]:
    """Trigger a server-side sync of brokerage transactions into the DB.

    Returns dict with transactions_fetched, transactions_inserted, etc.
    """
    params: Dict[str, Any] = {}
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date
    if force_resync:
        params["force_resync"] = "true"
    return _request("POST", "/api/analytics/transactions/sync", params=params, timeout=120)


def get_transactions(
    symbol: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """Fetch transactions from the DB (must sync first if data is stale).

    Returns list of transaction dicts with symbol, type, date, data, etc.
    """
    params: Dict[str, Any] = {"limit": limit}
    if symbol:
        params["symbol"] = symbol
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date
    result = _request("GET", "/api/analytics/transactions", params=params)
    return result.get("transactions", [])


def get_recent_trades(limit: int = 15) -> Dict[str, Any]:
    """The user's recent EXECUTED trades across their connected broker.

    Unified across Robinhood (filled orders) and SnapTrade (synced Transaction
    table); newest-first, each with a $ `amount` (qty×price) for size. Prefer
    this over get_transactions for "review my trades" — it covers Robinhood too
    and auto-syncs SnapTrade if the local table is empty.

    Returns {connected: bool, broker: str|None, trades: [
        {id, symbol, side, quantity, price, amount, date, broker}, ...]}.
    """
    return _request("GET", "/trades/recent", params={"limit": limit})


# ── Scheduled jobs ───────────────────────────────────────────────────────────

def schedule_job(message, run_at=None, in_minutes=None, recurrence=None, name=None):
    """Schedule an automation: a time to wake up, and an instruction to act on.

    Provide either run_at (ISO-8601 UTC, e.g. '2026-06-01T13:30:00Z') OR
    in_minutes (relative). recurrence: None | 'hourly' | 'daily' | 'weekly' |
    'weekdays'. For an ALERT, make it recurring and have the message both check
    the condition AND notify only if it's met. Limits: 5 recurring + 10 one-off.

    Each run executes in a fresh chat, so write anything the next run needs
    somewhere durable (a file, the journal, or report_insight).
    """
    from datetime import datetime, timezone, timedelta
    if run_at is None:
        mins = in_minutes if in_minutes is not None else 60
        run_at = (datetime.now(timezone.utc) + timedelta(minutes=mins)).isoformat()
    body = {"message": message, "run_at": run_at, "recurrence": recurrence, "name": name}
    body = {k: v for k, v in body.items() if v is not None}
    return _request("POST", "/jobs", body=body)


# Fields that answer "what is scheduled, when, and is it healthy?" — which is
# the only reason an agent lists jobs. Notably absent: `message`, the full
# instruction body, which for a trading automation runs to several hundred words
# per job and dominates the response.
_JOB_SUMMARY_FIELDS = (
    "id", "name", "run_at", "recurrence", "status",
    "last_run_at", "run_count", "last_error", "system_key",
)

_JOB_DONE_STATUSES = {"done", "failed", "cancelled"}


def list_jobs(active_only=True, include_message=False, message_chars=200):
    """List the user's scheduled jobs and how full their quota is.

    Returns a summary by default: id, name, run_at, recurrence, status, and
    run health — enough to decide "is tomorrow's wakeup already scheduled?",
    which is what this is almost always for.

    Deliberately NOT the full instruction bodies. Those are several hundred
    words each, and a finished automation accumulates dozens of rows, so the
    unfiltered response ran to ~19K tokens — then sat in context and got re-sent
    on every later call of the run.

        active_only     drop done/failed/cancelled rows (default True)
        include_message include instructions, truncated to message_chars
                        (pass message_chars=None for untruncated — rarely right)

    To read one job's full instruction, fetch it by id rather than listing.
    """
    result = _request("GET", "/jobs")
    jobs = result.get("jobs") or []

    if active_only:
        jobs = [j for j in jobs if j.get("status") not in _JOB_DONE_STATUSES]

    slim = []
    for j in jobs:
        row = {k: j[k] for k in _JOB_SUMMARY_FIELDS if k in j}
        if include_message:
            msg = j.get("message") or ""
            if message_chars is not None and len(msg) > message_chars:
                msg = msg[:message_chars] + "…"
            row["message"] = msg
        slim.append(row)

    return {**result, "jobs": slim}


def get_job(job_id):
    """One job in full, including its instruction body. Use this when you
    actually need to read or edit an instruction — not list_jobs()."""
    jobs = (_request("GET", "/jobs").get("jobs") or [])
    for j in jobs:
        if j.get("id") == job_id:
            return j
    return None


def update_job(job_id, message=None, run_at=None, recurrence=None,
               clear_recurrence=False, name=None):
    """Modify a scheduled job. Only provided fields change. Set
    clear_recurrence=True to turn a recurring job into a one-off."""
    body = {"message": message, "run_at": run_at, "recurrence": recurrence,
            "clear_recurrence": clear_recurrence, "name": name}
    body = {k: v for k, v in body.items() if v is not None and not (k == "clear_recurrence" and v is False)}
    return _request("PATCH", f"/jobs/{job_id}", body=body)


def cancel_job(job_id):
    """Cancel a scheduled job by id."""
    return _request("DELETE", f"/jobs/{job_id}")


# ── Trade approval (one-click email) ─────────────────────────────────────────

def request_trade_approval(account_number, order_params, summary=None, ttl_minutes=60):
    """Stage a trade and email the user a one-click Approve/Reject link.

    Use this when an automation wants to place a real order but should NOT trade
    unattended: review the order first (review_order), then call this with the
    same order_params. The backend emails the user; if they click Approve, the
    backend places the order via the Robinhood MCP (you don't place it yourself).

    order_params mirrors the Robinhood order args (NO account_number — pass that
    separately): symbol, side, type, quantity|dollar_amount, limit_price, ...
    summary: a human-readable one-liner shown in the email (defaults to a basic
    one built from order_params). ttl_minutes: link lifetime, 5..1440 (default 60).

    Returns {token, status, expires_at, email_sent, summary}.
    """
    body = {"account_number": account_number, "order_params": order_params,
            "summary": summary, "ttl_minutes": ttl_minutes}
    body = {k: v for k, v in body.items() if v is not None}
    return _request("POST", "/trades/request-approval", body=body)


# ── Agent memory (heartbeat & friends) ───────────────────────────────────────

def list_events(limit=20, event_type=None):
    """Read the user's activity ledger — everything the agent has reported.

    This is your cross-run memory: heartbeat runs start in a fresh chat, so
    call this FIRST to see what you've already told the user and never repeat
    it. event_type filters to one kind: insight | alert | job_run |
    trade_proposed | trade_decided | brief.

    Returns {"events": [{event_type, title, body, data, created_at, ...}]}.
    """
    qs = f"?limit={int(limit)}"
    if event_type:
        qs += f"&event_type={event_type}"
    return _request("GET", f"/activity{qs}")


def search_past_chats(query, limit=10):
    """Content-search the user's past conversations (including automation runs).

    Use when the ledger isn't enough and you need deeper context — e.g.
    search_past_chats("GTLB thesis") to find what was said about a position.

    Returns {"results": [{chat_id, title, snippet, timestamp}]}.
    """
    import urllib.parse
    return _request("GET", f"/activity/search-chats?q={urllib.parse.quote(query)}&limit={int(limit)}")


# ── Agent insights (heartbeat & friends) ─────────────────────────────────────

def explain_move(symbol):
    """Finch's measured read of a stock's move today — call this before you
    characterize any move to the user, so the call is grounded in numbers.

    Returns {verdict, driver, headline, explanation, watch, context, sources}:
      verdict: "noise" | "news" | "narrative_shift"
      driver:  "macro" | "sector" | "company"
      context: typical_move_pct, move_multiple (today vs typical), spy/sector
               change, idiosyncratic_pct, volume_ratio, earnings timing.
    Cached and shared across users, so it's cheap. Treat it as a strong prior:
    dig deeper (news, filings, transcripts) only when it says narrative_shift or
    the user holds a big position.
    """
    return _request("GET", f"/insights/why/{urllib.parse.quote(symbol.upper())}")


def list_theses():
    """The user's theses — why they own/watch/avoid each stock, what would make
    them wrong, and a dated story log. Also readable at
    /home/user/store/theses/ (README.md is the index), but write only via
    save_thesis / log_story so the app sees the change.

    Returns {"theses": [{symbol, stance, why, breaks, written, updated, log: [...]}],
             "owned": [symbols held per the last brokerage sync]}.
    Held names without a thesis are the ones worth asking the user about.
    """
    return _request("GET", "/theses")


def get_thesis(symbol):
    """One thesis, or None if the user hasn't written one for this symbol."""
    return _request("GET", f"/theses/{urllib.parse.quote(symbol.upper())}")


def save_thesis(symbol, why, breaks=None, stance="own"):
    """Create or rewrite the user's thesis on `symbol` (story log is kept).

    Save the USER's reasoning in their words — confirm it with them first;
    never invent a thesis for them.
    why: why they own/watch it (1-3 sentences).
    breaks: what would make them wrong — the concrete, checkable condition
      every future development is judged against. Push for this; it's the
      most useful line in the file.
    stance: "own" | "watch" | "avoid".
    """
    body = {"why": why, "stance": stance}
    if breaks is not None:
        body["breaks"] = breaks
    return _request("PUT", f"/theses/{urllib.parse.quote(symbol.upper())}", body=body)


def log_story(symbol, note, verdict="news", status=None, source=None):
    """Append a dated development to a thesis's story log.

    note: what happened and what it means for THEIR thesis (one or two lines).
    verdict: "noise" | "news" | "narrative_shift" (see explain_move).
    status: "intact" | "weakened" | "broken" — your judgment against what they
      said would make them wrong.
    Only log things that matter; the log is the thesis's memory, not a feed.
    """
    body = {"note": note, "verdict": verdict, "status": status, "source": source}
    body = {k: v for k, v in body.items() if v is not None}
    return _request("POST", f"/theses/{urllib.parse.quote(symbol.upper())}/log", body=body)


def report_insight(title, body=None, alert=False, chat_id=None, verdict=None, driver=None, symbol=None):
    """Report an insight to the user's activity ledger ("while you were gone").

    Use this from heartbeat/automation runs when you find something the user
    should know about their portfolio, watchlist, or the market.

    title: one punchy, specific line with numbers (<= 80 chars ideally).
    body: up to ~3 short supporting lines (optional).
    alert: True ALSO sends a push notification — reserve for urgent,
      decision-relevant items; a wrong alert erodes trust fast. Never alert
      on a move you'd call noise.
    verdict: "noise" | "news" | "narrative_shift" — your call on the move
      (see explain_move); shown to the user as a label.
    driver: "macro" | "sector" | "company".
    symbol: the ticker the insight is about, so the app can link to it.
    chat_id: deep-links the insight/alert to a chat in the app. Defaults to
      the current run's chat (FINCH_CHAT_ID), so tapping it opens your work.

    Returns {"recorded": bool, "alerted": bool}.
    """
    import os
    if chat_id is None:
        chat_id = os.getenv("FINCH_CHAT_ID") or None
    payload = {"title": title, "body": body, "alert": alert, "chat_id": chat_id,
               "verdict": verdict, "driver": driver, "symbol": symbol}
    payload = {k: v for k, v in payload.items() if v is not None}
    return _request("POST", "/activity/insight", body=payload)


# ── Morning brief delivery ───────────────────────────────────────────────────

def send_morning_brief(subject, markdown, chat_id=None):
    """Deliver the user's morning brief by email + push notification.

    Use this from the morning-brief automation after composing the brief.
    subject: email subject / push title, e.g. "Finch brief: NVDA +4% pre-market".
    markdown: the full brief body (rendered to styled HTML for email).
    chat_id: optional — links the email CTA to that chat in the app.

    Returns {"email": bool, "push": bool} indicating what was delivered.
    """
    body = {"subject": subject, "markdown": markdown, "chat_id": chat_id}
    body = {k: v for k, v in body.items() if v is not None}
    return _request("POST", "/brief/send", body=body)


# ── Trade ideas ──────────────────────────────────────────────────────────────

def propose_idea(symbol, catalyst_type, catalyst_summary, thesis,
                 entry_ref, stop, target, horizon_days=3, conviction=3,
                 bear_case=None, sources=None, direction="long"):
    """Propose a short-term, catalyst-driven trade idea for the user to decide on.

    The idea is recorded and scored on its horizon **whether or not the user
    approves it** — that's how we learn if the ideas are any good, separately
    from whether they got traded. So propose the ones you believe in and skip
    the ones you don't; a rejected idea still counts against your hit rate.

    Args:
      symbol:           ticker, e.g. "NVDA"
      catalyst_type:    earnings_beat | earnings_miss | guidance_raise |
                        guidance_cut | analyst_upgrade | analyst_downgrade |
                        m_and_a | fda | contract_win | product_launch |
                        legal_regulatory | insider_buying | index_inclusion |
                        macro | other
      catalyst_summary: the specific headline, QUOTED — not a paraphrase
      thesis:           why this moves the stock over the horizon
      entry_ref:        the price RIGHT NOW (from a tool call this run). This is
                        the scoring reference, not a fill.
      stop:             level that invalidates the thesis
      target:           where you'd take profit
      horizon_days:     1-15 trading days (default 3)
      conviction:       1-5 (bear_case is REQUIRED above 3)
      sources:          [{"title": ..., "url": ...}] backing the catalyst
      direction:        "long" (default) or "short"

    Levels must be ordered stop < entry_ref < target for a long (reversed for a
    short) or the call is rejected.

    Returns the created idea, including its id.
    """
    body = {"symbol": symbol, "catalyst_type": catalyst_type,
            "catalyst_summary": catalyst_summary, "thesis": thesis,
            "entry_ref": entry_ref, "stop": stop, "target": target,
            "horizon_days": horizon_days, "conviction": conviction,
            "bear_case": bear_case, "sources": sources or [],
            "direction": direction}
    body = {k: v for k, v in body.items() if v is not None}
    return _request("POST", "/ideas", body=body)


def list_ideas(limit=100):
    """List the user's trade ideas with the scorecard.

    Returns {"ideas": [...], "scorecard": {...}, "by_catalyst": {...}}.
    `scorecard` covers ALL ideas (traded or not): hit_rate, avg_return_pct,
    avg_alpha_pct (return over SPY — the number that matters), avg_r_multiple.
    `by_catalyst` breaks the same metrics down by catalyst_type, which tells you
    which catalysts actually work for this account. Read this before proposing:
    lean into the catalyst types that are earning alpha, drop the ones that aren't.
    """
    return _request("GET", "/ideas", params={"limit": limit})


# ── Strategy / playbook library (pillar 5) ────────────────────────────────────

def list_strategies():
    """The strategy library: starter playbooks + the user's adopted/authored ones.

    Returns {"starters": [{slug, name, style, description, spec}, ...],
             "mine": [{id, name, slug, style, spec, source, status, ...}, ...]}.
    Use this to show the user a menu of strategies to try, then adopt one.
    """
    return _request("GET", "/strategies")


def save_strategy(spec, name=None, style="custom", description=None, source="custom"):
    """Persist a strategy the agent authored/distilled (e.g. from a Reddit
    community or a pasted playbook), WITHOUT adopting it yet.

    `spec` is the strategy_distiller shape (universe/entry/exit/sizing/risk/cadence).
    Returns the saved strategy row (including its id). Call adopt_strategy to bind it.
    """
    body = {"spec": spec, "name": name or (spec.get("name") if isinstance(spec, dict) else None) or "My strategy",
            "style": style, "description": description, "source": source}
    body = {k: v for k, v in body.items() if v is not None}
    return _request("POST", "/strategies", body=body)


def adopt_strategy(starter_slug=None, spec=None, name=None, style=None, source="custom"):
    """Adopt a strategy: persist it for the user AND bind it to their goal so the
    agent's <mission> runs it every session.

    Provide EITHER `starter_slug` (adopt a starter from list_strategies().starters)
    OR a distilled `spec`. Returns {"strategy": {...}, "bound_to_goal": true}.
    After adopting, offer to schedule a routine (schedule_job) — only if the user says yes.
    """
    body = {"starter_slug": starter_slug, "spec": spec, "name": name,
            "style": style, "source": source}
    body = {k: v for k, v in body.items() if v is not None}
    return _request("POST", "/strategies/adopt", body=body)


# ── Catalyst Drift (Model B2) trained PEAD model ─────────────────────────────

def get_catalyst_model_scorecard() -> Dict[str, Any]:
    """Fetch Model B2's audited 14-quarter walk-forward OOS scorecard + live SPY regime.

    Returns {model_name, regime: {spy_uptrend, spy_ret_20d_pct, ...}, scorecard,
    by_liquidity, by_year, equity_curve_weekly, highlights}.
    """
    return _request("GET", "/catalyst-model/scorecard", timeout=30)


def scan_catalyst_model(
    days_back: int = 2,
    top_n: int = 20,
    only_beats: bool = True,
    liquidity_focus: str = "small_mid",
    refresh: bool = False,
) -> Dict[str, Any]:
    """Run the trained calibrated PEAD Model B2 over recent FMP earnings.

    Returns {as_of, window, regime: {spy_uptrend, spy_ret_20d_pct, ...},
    qualifying_count, qualifying_candidates: [...], candidates: [...]}.
    Each candidate carries p_hit_target, passes_target_top10_cutoff, liquidity_tier,
    levels: {entry_ref, stop, target, atr14_pre, horizon_days}, top_drivers,
    and a ready-to-submit `idea_create_payload` for propose_idea().
    """
    params = {
        "days_back": days_back,
        "top_n": top_n,
        "only_beats": str(only_beats).lower(),
        "liquidity_focus": liquidity_focus,
        "refresh": str(refresh).lower(),
    }
    return _request("GET", "/catalyst-model/scan", params=params, timeout=90)


# ── Trade Autopsy & Personal Mistake Guard (Engine 1) ────────────────────────

def get_trade_autopsy(
    limit: int = 500,
    source: str = "auto",
    refresh: bool = False,
) -> Dict[str, Any]:
    """Run the 60-Second Brokerage Trade Autopsy on the user's real trade history.

    Reconstructs FIFO closed round-trips, benchmarks every trade against SPY,
    detects quantified behavioral leaks (Chasing, Tilt, Disposition/Bag-Holding,
    Holding Period, Sizing Alpha, Exit Timing), and returns `top_dollar_leaks`,
    `personal_edge`, `summary`, `thesis_coverage`, and `markdown_summary`.
    """
    params = {"limit": limit, "source": source, "refresh": str(refresh).lower()}
    return _request("GET", "/trade-autopsy", params=params, timeout=60)


def check_mistake_guard(
    symbol: str,
    side: str,
    amount: float,
    current_day_change_pct: Optional[float] = None,
    rvol: Optional[float] = None,
    recent_5d_return_pct: Optional[float] = None,
    intended_hold_days: Optional[int] = None,
) -> Dict[str, Any]:
    """Score a planned trade strictly against THIS user's own historical losing patterns.

    Returns {planned, autopsy_closed_count, guard: {risk_score, verdict, warnings,
    edge_alignments, suggested_position_size, summary}}. Zero false positives on
    behaviors where the user historically makes money.
    """
    body: Dict[str, Any] = {
        "symbol": symbol.upper(),
        "side": side.upper(),
        "amount": float(amount),
    }
    if current_day_change_pct is not None:
        body["current_day_change_pct"] = float(current_day_change_pct)
    if rvol is not None:
        body["rvol"] = float(rvol)
    if recent_5d_return_pct is not None:
        body["recent_5d_return_pct"] = float(recent_5d_return_pct)
    if intended_hold_days is not None:
        body["intended_hold_days"] = int(intended_hold_days)
    return _request("POST", "/trade-autopsy/guard", body=body, timeout=45)


# ── Biotech Clinical Trial & FDA Outcome Odds Model (Engine 2) ───────────────

def get_biotech_model_overview() -> Dict[str, Any]:
    """Fetch audited OOS Biotech/FDA model validation metrics + featured Phase 3 trials."""
    return _request("GET", "/biotech-model/overview", timeout=30)


def search_biotech_trials(
    ticker: Optional[str] = None,
    sponsor: Optional[str] = None,
    condition: Optional[str] = None,
    phase: str = "PHASE3",
    limit: int = 8,
) -> Dict[str, Any]:
    """Search active industry Phase 2/3 biotech trials on ClinicalTrials.gov v2."""
    params: Dict[str, Any] = {"phase": phase, "limit": limit}
    if ticker:
        params["ticker"] = ticker
    if sponsor:
        params["sponsor"] = sponsor
    if condition:
        params["condition"] = condition
    return _request("GET", "/biotech-model/search", params=params, timeout=45)


def score_biotech_trial(
    nct_id: str,
    ticker: Optional[str] = None,
    kalshi_yes_price: Optional[float] = None,
    completed: bool = False,
) -> Dict[str, Any]:
    """Score any live ClinicalTrials.gov trial with calibrated FDA/completion odds + options/Kalshi edge.

    Returns calibrated P(Complete), P(FDA Approval), TA base-rate comparison,
    local feature drivers, caveats, and live MarketData.app options implied move /
    Kalshi binary EV & quarter-Kelly sizing.
    """
    params: Dict[str, Any] = {"nct_id": nct_id, "completed": str(completed).lower()}
    if ticker:
        params["ticker"] = ticker
    if kalshi_yes_price is not None:
        params["kalshi_yes_price"] = kalshi_yes_price
    return _request("GET", "/biotech-model/score", params=params, timeout=60)


# ── Kalshi Non-Sports Mentions Tracker (Engine 3 · Model M1) ─────────────────

def get_kalshi_mentions_overview() -> Dict[str, Any]:
    """Fetch audited walk-forward OOS scorecard and Empirical Bayes priors for Kalshi Mentions (Model M1)."""
    return _request("GET", "/kalshi-mentions/overview", timeout=30)


def scan_kalshi_mentions(
    bankroll_dollars: float = 10_000.0,
    max_event_risk_pct: float = 2.0,
    min_yes_cents: int = 15,
    max_yes_cents: int = 85,
    max_spread_cents: int = 4,
    min_net_roi_pct: float = 4.0,
    include_skips: bool = False,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Scan live open Kalshi non-sports Mentions L2 order books and return fee-adjusted BUY NO setups."""
    params: Dict[str, Any] = {
        "bankroll_dollars": bankroll_dollars,
        "max_event_risk_pct": max_event_risk_pct,
        "min_yes_cents": min_yes_cents,
        "max_yes_cents": max_yes_cents,
        "max_spread_cents": max_spread_cents,
        "min_net_roi_pct": min_net_roi_pct,
        "include_skips": str(include_skips).lower(),
        "refresh": str(refresh).lower(),
    }
    return _request("GET", "/kalshi-mentions/scan", params=params, timeout=60)


def list_kalshi_mention_picks(limit: int = 100) -> Dict[str, Any]:
    """List the user's tracked Kalshi Mentions NO picks, realized P&L, and live CLV decay monitor."""
    return _request("GET", "/kalshi-mentions/picks", params={"limit": limit}, timeout=30)


def log_kalshi_mention_pick(
    ticker: str,
    entry_no_ask_cents: int,
    event_ticker: Optional[str] = None,
    title: Optional[str] = None,
    word_label: Optional[str] = None,
    entry_yes_bid_cents: Optional[int] = None,
    entry_spread_cents: int = 2,
    contracts: int = 100,
    event_close_time: Optional[str] = None,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """Log a Kalshi Mentions NO pick to the paper/live CLV tracker."""
    body: Dict[str, Any] = {
        "ticker": ticker,
        "entry_no_ask_cents": int(entry_no_ask_cents),
        "entry_spread_cents": int(entry_spread_cents),
        "contracts": int(contracts),
    }
    if event_ticker:
        body["event_ticker"] = event_ticker
    if title:
        body["title"] = title
    if word_label:
        body["word_label"] = word_label
    if entry_yes_bid_cents is not None:
        body["entry_yes_bid_cents"] = int(entry_yes_bid_cents)
    if event_close_time:
        body["event_close_time"] = event_close_time
    if notes:
        body["notes"] = notes
    return _request("POST", "/kalshi-mentions/picks", body=body, timeout=30)


def refresh_kalshi_mention_picks() -> Dict[str, Any]:
    """Refresh pre-close CLV snapshots and auto-settle resolved Kalshi Mentions picks."""
    return _request("POST", "/kalshi-mentions/picks/refresh", timeout=60)
