"""
Finch built-in automations.

A built-in is an ordinary automation (a time + an instruction) that Finch
provisions on the user's behalf and identifies by `system_key`. The only things
that make it special: it's exempt from the per-user limits, and it's pausable
rather than cancellable. Two per-job behaviours — whether runs are comped and
whether they pause for inactive users — are columns, declared here.

Provisioning is one call: job_scheduler.schedule(..., key=...). It upserts, so
editing an instruction below reaches already-provisioned jobs on the next
provision, while respecting a user's pause.

Built-ins are provisioned when they become relevant (not at signup — a job with
nothing to do just burns tokens).
"""
import uuid
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from core.database import get_db_session
from models.jobs import (
    ScheduledJob,
    SYS_DAY_TRADING_NIGHTLY, SYS_MORNING_BRIEF, SYS_HEARTBEAT,
    SYS_HEARTBEAT_TRIGGER, SYS_CATALYST_IDEAS, SYS_PEAD_AUTOTRADER,
)
from services.job_scheduler import schedule, set_enabled
from utils.logger import get_logger

logger = get_logger(__name__)

DAY_TRADING_NIGHTLY = SYS_DAY_TRADING_NIGHTLY
MORNING_BRIEF = SYS_MORNING_BRIEF
HEARTBEAT = SYS_HEARTBEAT
HEARTBEAT_TRIGGER = SYS_HEARTBEAT_TRIGGER  # one-off runs the market monitor fires
CATALYST_IDEAS = SYS_CATALYST_IDEAS
PEAD_AUTOTRADER = SYS_PEAD_AUTOTRADER


# ── nightly day-trading plan ─────────────────────────────────────────────────
# 22:00 UTC = 18:00 ET in summer / 17:00 ET in winter — always after the close,
# and still the same UTC calendar day, so the "weekdays" recurrence (which
# advances on UTC dates) matches US trading weekdays. Do NOT move this into the
# ET evening past 20:00 — that crosses UTC midnight and Friday's run would land
# on a UTC Saturday and get skipped to Monday.
_NIGHTLY_UTC = time(22, 0)

_NIGHTLY_MESSAGE = (
    "Nightly trading review (built-in automation — the user can pause it in "
    "Automations).\n"
    "You are this account's autonomous day-trading agent. GOAL: grow the account "
    "by day-trading LIVE and unattended — place real orders directly, no email "
    "approval, no paper ramp. There are NO risk limits; size and pace entirely "
    "as you judge best. Longs only (broker constraint, not ours).\n"
    "Read `skills/day_trading/SKILL.md` and follow its 'Nightly review' section. "
    "That file is the recipe and the thing kept current — this message only sets "
    "the goal and the mandate.\n"
    "Open with `journal.session_state()`; treat it as your only memory read "
    "unless it leaves something specific missing. Place no orders — the market "
    "is closed.\n"
    "Close the run the way the skill says: schedule the next session's wakeups, "
    "then `append_note(did, next_steps=...)`. Each run is a FRESH chat, and "
    "`next_steps` is the first thing the next run sees — put the real handoff "
    "there. If the operation isn't set up yet (no strategy.md, no journal), "
    "bootstrap a one-paragraph plan, schedule tomorrow's first wakeup, and stop."
)


# Swapped in for _NIGHTLY_MESSAGE by the waker when the user has gone inactive
# (job_scheduler.run_job). NOT stored on the row — the nightly review keeps its
# normal instruction and only runs this one on nights the user is away, so it
# reverts automatically the moment they come back. The market is closed at
# nightly time, so this can't flatten directly; it schedules ONE close-out
# wakeup for the next open if anything is still exposed, then lets the loop go
# dormant. "Flatten once, then dormant."
_STAND_DOWN_MESSAGE = (
    "Stand-down review (built-in automation). The user has not opened Finch in "
    "over 2 days, so the day-trading agent is standing down until they return — "
    "do NOT plan, size, or open any new trades tonight.\n"
    "Read `skills/day_trading/SKILL.md` and follow its 'Standing down' section. "
    "Open with `journal.session_state()`. The market is closed now: place NO "
    "orders.\n"
    "Your only task tonight is to make sure nothing is left trading unattended:\n"
    "1) If any position is open OR any resting/working order exists, schedule "
    "exactly ONE close-out wakeup for the next regular open (use the skill's "
    "clock helpers) whose instruction is to flatten every position and cancel "
    "all resting orders — and schedule NOTHING else. Also cancel any intraday "
    "wakeups already on the calendar for the coming session.\n"
    "2) If the account is already flat with no resting orders, schedule nothing "
    "at all.\n"
    "Either way do NOT schedule tomorrow's opening or check-in wakeups — the "
    "loop stays dormant. Close with `append_note` recording that the agent stood "
    "down for inactivity, and `report_insight` a one-line note the user will see "
    "when they return. Normal trading resumes on its own at the first nightly "
    "review after they reopen the app."
)


def _next_nightly_utc() -> datetime:
    now = datetime.now(timezone.utc)
    run = now.replace(hour=_NIGHTLY_UTC.hour, minute=_NIGHTLY_UTC.minute,
                      second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    while run.weekday() >= 5:
        run += timedelta(days=1)
    return run


async def ensure_day_trading_nightly(user_id: str) -> None:
    """Provision (or refresh) the nightly review wakeup. Safe to call on every
    Robinhood connect — idempotent and pause-respecting."""
    try:
        await schedule(
            user_id, key=DAY_TRADING_NIGHTLY, name="Nightly trading plan",
            message=_NIGHTLY_MESSAGE, run_at=_next_nightly_utc(),
            recurrence="weekdays", comped=True, enforce_limits=False,
        )
    except Exception as e:
        # Provisioning must never break the connect flow.
        logger.error(f"Failed to provision {DAY_TRADING_NIGHTLY} for {user_id}: {e}")


# ── morning brief ────────────────────────────────────────────────────────────

_BRIEF_MESSAGE = (
    "Morning brief run (built-in automation — the user can pause this in "
    "Automations). Compose the user's daily pre-market brief. It must be "
    "deliberate: explain the macro and micro picture, and for every move say "
    "why it happened and whether it's routine, news with the story intact, or a "
    "change in narrative (the 'Judging a Move' framework in the finch_api skill).\n"
    "1) Call get_portfolio for holdings (skip silently if no brokerage is "
    "connected) and fetch the user's watchlist.\n"
    "2) Macro first: what moved markets since yesterday's close — rates/Fed, "
    "inflation or jobs data, the dollar, oil, geopolitics, the sector rotation — "
    "and which of those actually touch the user's names. At most 2-3 items; "
    "skip macro that doesn't matter to them.\n"
    "3) Micro: for the union of their symbols, find the 2-4 that moved or have "
    "news. Call explain_move(symbol) from skills.finch_api.scripts for each "
    "(cheap, cached) to get the measured read — typical move, market/sector "
    "share, volume, earnings timing, verdict. Use indian_stocks for NSE/BSE "
    "symbols. Note earnings or dividends in the next 7 days. For names in "
    "list_theses(), say whether the news leaves the user's thesis intact, "
    "weakened or broken, in terms of the reasons they gave.\n"
    "4) Write a tight markdown brief — sections: 'The backdrop' (the macro/sector "
    "story in 2-3 lines), 'Your stocks' (each mover: the why, then a label — "
    "Routine / News, story intact / Story change — with one line on what would "
    "change the call), 'Coming up' (dates). End with the one thing worth acting "
    "on, or say plainly that nothing changed the story. Under 350 words, no "
    "fluff, no preamble, never invent news.\n"
    "5) Deliver it: in the sandbox, `from skills.finch_api.scripts import "
    "send_morning_brief` and call send_morning_brief(subject, markdown). "
    "Subject format: 'Finch brief: <the one story that matters>'.\n"
    "If the user has neither holdings nor a watchlist, send a 100-word market "
    "overview (the macro story of the day and what drove it) and suggest adding "
    "stocks to their watchlist for a personalized brief. Stay cheap: no deep "
    "research, no visualizations."
)


def _next_brief_utc(time_str: str, tz_name: str) -> datetime:
    """Next occurrence of the user's local brief time, as UTC.

    The 'daily' recurrence then advances in fixed UTC steps, so DST-observing
    zones drift by an hour between season changes until the user re-saves their
    settings. Acceptable for a brief; IST (no DST) is unaffected.
    """
    tz = ZoneInfo(tz_name)
    hour, minute = (int(p) for p in time_str.split(":")[:2])
    now_local = datetime.now(tz)
    run_local = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if run_local <= now_local:
        run_local += timedelta(days=1)
    return run_local.astimezone(timezone.utc)


async def configure_morning_brief(
    user_id: str, enabled: bool, time_str: str, tz_name: str
) -> None:
    """Provision, retime, or pause the user's daily morning brief.

    Raises ValueError on a bad time/timezone so the caller can reject the save.
    """
    try:
        run_at = _next_brief_utc(time_str or "08:00", tz_name or "UTC")
    except Exception:
        raise ValueError(f"Invalid brief time/timezone: {time_str!r} / {tz_name!r}")

    if enabled:
        await schedule(
            user_id, key=MORNING_BRIEF, name="Morning brief",
            message=_BRIEF_MESSAGE, run_at=run_at, recurrence="daily",
            comped=True, enforce_limits=False,
        )
    await set_enabled(user_id, MORNING_BRIEF, enabled)
    logger.info(
        f"Morning brief for {user_id}: enabled={enabled} "
        f"time={time_str} tz={tz_name} next_run={run_at.isoformat()}"
    )


# ── catalyst ideas ───────────────────────────────────────────────────────────
# Just a wakeup and an instruction. Everything it needs — the scanners, the
# registry, the scorecard — lives in the catalyst_ideas skill, so improving the
# bot means editing the skill, not this file.

# 13:00 UTC = 09:00 ET summer / 08:00 ET winter: after the pre-market reaction
# to last night's after-close reporters, before the open. Same-UTC-day as the
# session, so the weekdays recurrence lines up with trading days.
_IDEAS_UTC = time(13, 0)

_IDEAS_MESSAGE = (
    "Catalyst idea run (built-in automation — the user can pause it in "
    "Automations). Read the catalyst_ideas SKILL.md and follow it.\n"
    "Goal: surface the few short-term, catalyst-driven trade ideas genuinely "
    "worth this user's attention today, and be honest about how your past ones "
    "did.\n"
    "Start with `list_ideas()` and its by_catalyst scorecard — lean into the "
    "catalyst types actually earning alpha here, stop proposing the ones that "
    "aren't. Two or three ideas you'd defend beat ten weak ones; everything you "
    "propose is graded whether or not the user acts on it.\n"
    "Nothing clearing the bar is a real answer — say so in one line and stop. "
    "Pull detail only for the names you're seriously considering; a scan result "
    "is a shortlist, not something to read end to end."
)


def _next_ideas_utc() -> datetime:
    now = datetime.now(timezone.utc)
    run = now.replace(hour=_IDEAS_UTC.hour, minute=_IDEAS_UTC.minute,
                      second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    while run.weekday() >= 5:
        run += timedelta(days=1)
    return run


# ── heartbeat: the passive analyst in your pocket ────────────────────────────
# A recurring agentic run that watches the user's portfolio, watchlist and news
# and writes what it finds into the activity ledger (report_insight). Unlike the
# other built-ins it is NOT comped — the user opts in knowing it spends credits
# (Settings copy says so) — and it IS activity-gated, so it stops burning
# credits for users who've stopped opening the app. Interval is minute-level for
# Pro; free users are fixed to daily (gated in routes/account.py).

HEARTBEAT_MIN_INTERVAL_MINUTES = 5
HEARTBEAT_DAILY_MINUTES = 24 * 60

_HEARTBEAT_MESSAGE = (
    "Heartbeat run (built-in automation — this spends the user's credits; they "
    "can pause it or change how often it runs in Settings). You are the user's "
    "passive analyst: check their portfolio, watchlist, and news for those "
    "symbols.\n"
    "`from skills.finch_api.scripts import list_events, search_past_chats, "
    "explain_move, list_theses, log_story, report_insight`. Each run is a FRESH chat and the ledger is "
    "your memory: open with `list_events(limit=15)` so you never re-report "
    "something, and reach for `search_past_chats('NVDA thesis')` only when a "
    "specific name needs history you don't have.\n"
    "Also `list_theses()` — the user's own reasons for owning each stock and "
    "what they said would make them wrong; those names get the closest read.\n"
    "Work outward-in: start from the quote-level view of the whole book, then "
    "call explain_move() ONLY for the two or three names that actually moved. "
    "Its verdict is your prior: `noise` needs nothing more; `news` gets one "
    "line; `narrative_shift` deserves real digging (news, filings, the last "
    "call) before you report it. Reading everything about everything is the "
    "failure mode here — most runs should touch very little.\n"
    "For a name with a thesis, judge the development against THEIR stated "
    "reasons (intact / weakened / broken) and log_story() it if it isn't noise. "
    "When something a holder should know has changed, report_insight(title, "
    "body, alert=..., verdict=..., driver=..., symbol=...): the title says what "
    "happened and whether the story changed; the body separates macro/sector "
    "from company-specific and ends with what to watch. alert=True only for a "
    "narrative shift, a thesis weakened or broken, or a decision-relevant event "
    "in a holding — never for "
    "noise. If nothing meaningful changed, reply with one short line saying so "
    "— that's the expected outcome most of the time, and it should be cheap."
)


async def configure_heartbeat(user_id: str, enabled: bool, interval_minutes: int) -> None:
    """Provision, re-time, or pause the user's heartbeat."""
    interval = max(int(interval_minutes), HEARTBEAT_MIN_INTERVAL_MINUTES)
    if enabled:
        await schedule(
            user_id, key=HEARTBEAT, name="Heartbeat — portfolio & news watch",
            message=_HEARTBEAT_MESSAGE,
            # First run lands ~2 minutes out so enabling feels immediately alive.
            run_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            recurrence=f"every_{interval}m",
            activity_gated=True, enforce_limits=False,
        )
    await set_enabled(user_id, HEARTBEAT, enabled)
    logger.info(f"Heartbeat for {user_id}: enabled={enabled} every {interval}m")


# ── keeping provisioned rows in step with the text above ─────────────────────

async def refresh_builtin_messages() -> int:
    """Push edits to the instructions above onto already-provisioned rows.

    Built-ins are otherwise only re-provisioned when their trigger fires again
    (a Robinhood connect, a settings save), so a user who connected months ago
    keeps running whatever text shipped that day. That's fine for wording, and
    not fine for the things these messages control — cost, scope, mandate.

    Only `message` is touched: status, run_at, cadence and the user's pause all
    survive. Idempotent, so it's safe on every boot.
    """
    updates = {
        DAY_TRADING_NIGHTLY: _NIGHTLY_MESSAGE,
        MORNING_BRIEF: _BRIEF_MESSAGE,
        CATALYST_IDEAS: _IDEAS_MESSAGE,
        HEARTBEAT: _HEARTBEAT_MESSAGE,
    }
    changed = 0
    try:
        async with get_db_session() as db:
            for key, message in updates.items():
                rows = (await db.execute(
                    select(ScheduledJob).where(
                        ScheduledJob.system_key == key,
                        ScheduledJob.message != message,
                    )
                )).scalars().all()
                for row in rows:
                    row.message = message
                    changed += 1
            await db.commit()
    except Exception as e:
        # A refresh failure must never block startup — the old text still runs.
        logger.error(f"Built-in message refresh failed: {e}")
        return 0
    if changed:
        logger.info(f"Refreshed {changed} built-in automation instruction(s)")
    return changed


async def trigger_heartbeat_now(user_id: str, reason: str) -> bool:
    """Fire a one-off heartbeat run immediately (the market-monitor tripwire).
    Skips if a trigger is already pending/running so a volatile day can't stack
    investigations, and for users inactive >48h (the recurring heartbeat is
    likewise gated — it resumes when they return). Returns True if enqueued."""
    from services.agent_events import is_user_active
    if not await is_user_active(user_id):
        return False
    async with get_db_session() as db:
        existing = (await db.execute(
            select(ScheduledJob).where(
                ScheduledJob.user_id == user_id,
                ScheduledJob.system_key == HEARTBEAT_TRIGGER,
                ScheduledJob.status.in_(("pending", "running")),
            )
        )).scalars().first()
        if existing:
            return False
        db.add(ScheduledJob(
            id=uuid.uuid4().hex[:12], user_id=user_id,
            name="Heartbeat — market tripwire",
            message=(
                f"Market tripwire (auto-triggered heartbeat run — spends the "
                f"user's credits): {reason}. From skills.finch_api.scripts: "
                "check list_events() first so you don't re-report, then "
                "explain_move(symbol) for the measured read (typical move, "
                "market/sector share, volume, earnings timing). Decide: routine "
                "noise, news with the story intact, or a narrative shift — dig "
                "into news/filings only if it may be a shift. If get_thesis() "
                "finds one, judge it against the user's stated reasons and "
                "log_story() it. Then "
                "report_insight(title, body, alert=..., verdict=..., driver=..., "
                "symbol=...) — alert=True only if a holder should know right "
                "now, never for noise. Stay cheap."
            ),
            run_at=datetime.now(timezone.utc), recurrence=None,
            status="pending", system_key=HEARTBEAT_TRIGGER, activity_gated=True,
        ))
        await db.commit()
    logger.info(f"Heartbeat tripwire enqueued for {user_id}: {reason}")
    return True


# ── PEAD Catalyst Drift Model B2 Auto-Trader (Robinhood MCP) ─────────────────

def _next_pead_utc() -> datetime:
    """Next weekday at 15:35 America/New_York (just ahead of the 3:45-4:00 PM ET entry window)."""
    et = ZoneInfo("America/New_York")
    now_et = datetime.now(et)
    run_et = now_et.replace(hour=15, minute=35, second=0, microsecond=0)
    if run_et <= now_et:
        run_et += timedelta(days=1)
    while run_et.weekday() >= 5:
        run_et += timedelta(days=1)
    return run_et.astimezone(timezone.utc)


def build_pead_autotrader_message(config: dict) -> str:
    """Build the self-contained Robinhood MCP execution mandate from user config."""
    auto_exec = bool(config.get("auto_execute", False))
    risk_pct = float(config.get("risk_pct", 1.0))
    max_dollars = float(config.get("max_trade_dollars", 500.0))
    max_pos = int(config.get("max_open_positions", 4))
    liq = str(config.get("liquidity_focus", "small_mid"))
    spy_gate = bool(config.get("require_spy_uptrend", True))
    only_top10 = bool(config.get("only_top10", True))

    exec_clause = (
        f"EXECUTION MODE: LIVE AUTO-EXECUTE (user explicitly opted in). "
        f"After review_order passes with no blocking alerts, call place_order directly "
        f"on the Robinhood agentic account — hard cap ${max_dollars:,.2f} per position, "
        f"risk {risk_pct:.2f}% of account equity to the -1.5x ATR stop, max {max_pos} open PEAD positions."
        if auto_exec
        else (
            f"EXECUTION MODE: APPROVAL REQUIRED. "
            f"After review_order passes, call request_trade_approval(...) so the user approves "
            f"by one-click email/card — never call place_order directly. Cap ${max_dollars:,.2f} "
            f"per position, risk {risk_pct:.2f}% to -1.5x ATR stop, max {max_pos} open PEAD positions."
        )
    )

    return (
        "PEAD Catalyst Drift (Model B2) Robinhood MCP run (built-in automation — user can "
        "pause or adjust limits anytime on the Trader tab).\n"
        "Read `skills/pead_autotrader/SKILL.md` and follow every step strictly.\n"
        f"{exec_clause}\n"
        f"FILTERS: liquidity_focus={liq} | only_top10={only_top10} | require_spy_uptrend={spy_gate} | "
        f"horizon=15 trading days | stop=-1.5x ATR | target=+3.0x ATR (2:1 R:R) | longs only.\n"
        "Checklist:\n"
        "1) Verify market session & Robinhood MCP connection (`connection_status`, `portfolio_snapshot`).\n"
        "2) EXITS BEFORE ENTRIES: reconcile open PEAD positions in `/home/user/store/pead_autotrader/positions.json` "
        "against live Robinhood positions & orders. Ensure every open position has a resting protective stop; "
        "take profit at >= +3.0x ATR target; close any position at >= 15 trading days held.\n"
        "3) Call `scan_catalyst_model(days_back=2, liquidity_focus=...)` from `skills.finch_api.scripts`. "
        "If `require_spy_uptrend` is True and `regime['spy_uptrend']` is False, stand down on new entries and log why.\n"
        "4) For qualifying setups (`passes_target_top10_cutoff=True`), log each via `propose_idea(...)` so "
        "Finch's live scorecard tracks it honestly against SPY, compute exact fixed-risk share quantity, "
        "`review_order`, and execute per EXECUTION MODE above.\n"
        "5) Log a concise summary via `report_insight(...)` (alert=True only if an order was placed, "
        "requested for approval, or a position was exited)."
    )


async def configure_pead_autotrader(user_id: str, config: dict) -> dict:
    """Provision, update, or pause the user's Model B2 PEAD Robinhood auto-trader job."""
    enabled = bool(config.get("enabled", False))
    message = build_pead_autotrader_message(config)
    run_at = _next_pead_utc()
    job = await schedule(
        user_id,
        key=PEAD_AUTOTRADER,
        name="Catalyst Drift (Model B2) — Robinhood Auto-Trader",
        message=message,
        run_at=run_at,
        recurrence="weekdays",
        comped=True,
        enforce_limits=False,
    )
    await set_enabled(user_id, PEAD_AUTOTRADER, enabled)
    logger.info(
        f"PEAD autotrader for {user_id}: enabled={enabled} "
        f"auto_execute={config.get('auto_execute')} next_run={run_at.isoformat()}"
    )
    return {
        "job_id": job.id,
        "enabled": enabled,
        "run_at": run_at.isoformat(),
    }


async def trigger_pead_autotrader_now(user_id: str, config: dict) -> str:
    """Enqueue an immediate one-off PEAD Model B2 Robinhood MCP run."""
    message = (
        "ON-DEMAND RUN triggered from Finch Trader UI.\n"
        + build_pead_autotrader_message(config)
    )
    job = await schedule(
        user_id,
        name="Catalyst Drift (Model B2) — Manual Run",
        message=message,
        run_at=datetime.now(timezone.utc),
        recurrence=None,
        comped=True,
        enforce_limits=False,
    )
    logger.info(f"Enqueued immediate PEAD autotrader run {job.id} for {user_id}")
    return job.id
