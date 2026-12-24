---
name: kalshi_mentions
description: "Scan live Kalshi Non-Sports Mentions markets (speeches, Fed conferences, press briefings, interviews, corporate earnings calls) using Finch's audited Empirical Bayes speaker/word base-rate model (Model M1), log NO picks with event-level correlation caps, and track live pre-close Closing Line Value (CLV) for alpha-decay monitoring."
metadata:
  emoji: "🎙️"
  category: prediction_markets
  is_system: true
  auto_on: true
  requires:
    env: []
    bins: []
---

# Kalshi Non-Sports Mentions Tracker (Model M1)

Use this skill whenever the user asks about **Kalshi Mentions markets**, **prediction market edges**, **scanning upcoming speech/earnings/Fed mention contracts**, **checking their tracked Kalshi picks**, or **checking live Closing Line Value (CLV) decay**.

## Why this edge exists (and what is explicitly excluded)

Audited across **154.5M Kalshi trades** (2025–2026) under strict **true NO-ask execution (`taker_side='no'`)**, exact Kalshi quadratic taker fees ($\lceil 0.07 \times C \times P \times (1-P) \rceil$), and event/day clustering:
- **Non-sports finite-time Mentions** (Fed press conferences, White House briefings, political speeches, late-night interviews, corporate earnings calls) suffer from **conjunction/base-rate neglect** and lack an external anchor price: opening YES prices average 50–65¢ while true YES base rates are 27–45%, and YES prices systematically drift down before close.
- **3-hour Sports-Announcer Mentions** (`KXNFL*`, `KXNBA*`, `KXMLB*`, `KXNCAA*`) are **explicitly excluded** — announcers talk continuously for 3 hours and our negative control failed OOS (`-2.17%` ROI).
- **Structural High-Hit Word Veto:** Words that historically resolve YES $\ge 72\%$ on that speaker/global base rate (e.g., Powell saying "inflation") are automatically vetoed so you never blindly short guaranteed hits.

## Imports & Usage

```python
from skills.finch_api.scripts import (
    get_kalshi_mentions_overview,
    scan_kalshi_mentions,
    list_kalshi_mention_picks,
    log_kalshi_mention_pick,
    refresh_kalshi_mention_picks,
)

# 1. Get audited 16-shard OOS scorecard + speaker priors
ov = get_kalshi_mentions_overview()
print(ov["scorecard"])

# 2. Scan live open non-sports Mentions L2 order books
scan = scan_kalshi_mentions(bankroll_dollars=10000, max_event_risk_pct=2.0, max_spread_cents=4)
for sig in scan["signals"][:10]:
    print(
        sig["ticker"], sig["word_label"],
        f"NO ask {sig['no_ask_cents']}c (spread {sig['spread_cents']}c)",
        f"model NO {sig['blended_no_prob']*100:.1f}%",
        f"exp ROI {sig['expected_net_roi_pct']:+.1f}%",
        f"size {sig['suggested_contracts']}c (${sig['suggested_risk_dollars']})",
    )

# 3. Log a pick to the user's CLV & settlement tracker
pick = log_kalshi_mention_pick(
    ticker=sig["ticker"],
    event_ticker=sig["event_ticker"],
    title=sig["title"],
    word_label=sig["word_label"],
    entry_no_ask_cents=sig["no_ask_cents"],
    entry_yes_bid_cents=sig["yes_bid_cents"],
    entry_spread_cents=sig["spread_cents"],
    contracts=sig["suggested_contracts"],
)

# 4. Refresh pre-close CLV snapshots & settle resolved picks
status = refresh_kalshi_mention_picks()
print("Kill-switch:", status["summary"]["kill_switch"])
```

## Presentation & Risk Discipline

1. **Always check event-level concentration:** Words inside the same speech (`event_ticker`) are positively correlated. Enforce the 2% per-event cap split across all qualifying words in that speech.
2. **Always batch $\ge 100$ contracts (or warn on small-order cent-rounding fee drag)** and cross the NO ask via marketable limit-IOC only when spread $\le 4\text{¢}$. Do not leave unmanaged passive bids sitting through breaking news.
3. **Surface the live CLV kill-switch:** If rolling 30-pick CLV drops to $\le +0.5\text{¢}$, warn the user that bots may have closed the inefficiency and recommend pausing live sizing.
