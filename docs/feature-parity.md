# Web ↔ Mobile feature parity

Two frontends must stay in parity:
- **Web**: Next.js in `frontend/` (App Router + Tailwind)
- **Mobile**: Expo/React Native in `frontend-mobile/` (Expo Router + NativeWind)

**Convention.** When adding or changing a feature in one frontend, check whether the other
needs a matching update, and note it in the PR description. Features should exist in both
unless there's a platform-specific reason not to.

**Shared API layer.** Both call the same backend; function names in `lib/api.ts` should
match across web and mobile.

## Thesis-driven investor workspace (Dec 2026 redesign)

Anchored around thesis-driven investors rather than a 6-card launcher or split day-trader/terminal UI:
- **Today** opens directly onto Finch's ranked brief + thesis coverage + live scannable **Your stocks** list (held + watched, with 1D move, thesis status pills, and 1-click thesis writing) + **Your upcoming earnings** (with 1-click thesis-aware previews).
- **Web sidebar** provides direct 1-click navigation to 4 core destinations (`Today`, `Portfolio`, `Screener`, `Workspace`) + unified `New chat`, retiring pogo-sticking through Home and removing redundant `Ask Finch` / `Financials` / legacy 5-tab `Markets` surfaces.
- **Mobile Home** mirrors Today with a compact horizontal quick-nav strip (`Portfolio`, `Theses & Checks`, `Screener`, `Earnings`, `Boards`, `Chats`, plus `Approvals` only when pending) above the brief, live stocks & theses list, and upcoming earnings.
- **Onboarding (`MeetFinch`)** asks investing style + starter tickers to watch instead of starting-capital / aggressive-profit prompts.
- **Markets** filters out leveraged/inverse ETFs and sub-$5 noise from movers on both web and mobile.

| Feature | Web | Mobile | Notes |
|---------|-----|--------|-------|
| Today: brief + thesis coverage + live stocks & theses + upcoming earnings | ✅ | ✅ | Web: `components/proactive/ProactiveHome.tsx`; Mobile: `app/(tabs)/index.tsx` |
| Direct navigation (4-item web sidebar / compact mobile nav strip) | ✅ | ✅ | No 6-card launcher grid; `Trader` approvals surface only when needed or via Portfolio → Trading |
| Unified Ask Finch / New chat (personalized to holdings + open ideas) | ✅ | ✅ | Web: `NewChatWelcome.tsx`; Mobile: `app/(tabs)/chat/index.tsx` |
| Portfolio & Watch hub (Book & Theses / Earnings / Checks / Trading) | ✅ | ✅ | Web: `PortfolioWatchPanel.tsx`; Mobile: `/portfolio`, `/watching`, `/calendar`, `/trader` |
| Workspace hub (Boards / Tasks / Memory) | ✅ | ✅ | Web: `WorkspacePanel.tsx`; Mobile: `/widgets`, `/tasks` |
| Screener (filters + plain-English + watch screen) | ✅ | ✅ | `GET /market/screener`; `marketApi.screen` |
| Thesis-first Stock page (5 core tabs: Overview, Financials, Earnings, Analysis, News) | ✅ | ✅ | Related peers folded into Overview; Trades tab on web only when held |
| Thesis-driven onboarding (`MeetFinch`: style + starter tickers) | ✅ | ✅ | Web & Mobile `components/onboarding/MeetFinch.tsx` |
| Clean Markets view (noise-filtered movers + indices + headlines) | ✅ | ✅ | Web: `HomePage.tsx`; Mobile: `app/markets.tsx` |
| Theses: "Your thesis" card on stock page (write / draft with Finch / today's check / story log) | ✅ | ✅ | `ThesisCard`; backend `services/theses.py`, files in memory store `store/theses/` |
| "Why is it moving" verdict + measured context | ✅ | ✅ | `WhyChip` / `WhyMoveCard` |
| Brief labels (verdict / thesis weakened-broken) | ✅ | ✅ | |

## Checklist

| Feature | Web | Mobile | Notes |
|---------|-----|--------|-------|
| Google OAuth login | ✅ | ✅ | |
| Chat (streaming + tools) | ✅ | ✅ | |
| Markets (movers, news) | ✅ | ✅ | |
| Market region toggle (US/India) | ✅ | ✅ | |
| Index cards with sparklines | ✅ | ✅ | |
| Watchlist with sparklines | ✅ | ✅ | |
| Earnings calendar | ✅ | ✅ | |
| Portfolio (SnapTrade multi-broker) | ✅ | ✅ | |
| Stock detail (overview, stats, peers) | ✅ | ✅ | |
| Financials (5 statement types) | ✅ | ✅ | |
| Earnings tab | ✅ | ✅ | |
| News tab | ✅ | ✅ | |
| Analysis tab (grades, AI notes) | ✅ | ✅ | |
| Trades tab (order history) | ✅ | ❌ | Mobile in-app trading removed (b9e66af) |
| Holdings display on stock page | ✅ | ❌ | Removed with mobile trading (b9e66af) |
| Trade modal (buy/sell) | ✅ | ❌ | Removed with mobile trading (b9e66af) |
| Orders page | ✅ | ❌ | Removed with mobile trading (b9e66af) |
| Message actions (copy, feedback) | ✅ | ✅ | |
| Tool call expansion (view output) | ✅ | ✅ | |
| Sidebar/drawer navigation | ✅ | ✅ | |
| "Automation runs" sidebar section | ✅ | ✅ | Collapsed by default, fetched on first open; `GET /chat/user/{id}/chats?source=automation`. Run chats are `job-{job_id}-r{n}` and carry no title, so the automation's name stands in |
| Chat file uploads (PDF/CSV) | ✅ | ✅ | |
| Live task checklist (update_todos) | ✅ | ✅ | |
| Live thinking stream | ✅ | ✅ | Mobile shows pulsing tail line |
| Multiple reasoning cards per turn (live) | ✅ | ❌ | Backend persists per-round reasoning (each tool round + final answer), so both show multiple collapsed cards **after reload**. Web also shows them live: `saveTools` folds each round's thinking onto its committed message. Mobile still lumps all tool rounds into one message and keeps only the last round's reasoning live — needs a stream-hook restructure to commit per-round |
| Stream drop recovery (poll /chat/status) | ✅ | ✅ | Mobile also recovers on app foreground |
| Morning brief settings | ✅ | ✅ | |
| Pro subscription | ✅ | ✅ | Web = Stripe; iOS = Apple IAP (RevenueCat). See `docs/iap-setup.md` |
| "Why is it moving?" AI chip (stock page) | ✅ | ✅ | `/insights/why/{symbol}`, cached server-side |
| "While you were gone" recap + agent ledger | ✅ | ✅ | `/activity/recap`; `agent_events` table; mobile full ledger at `/activity` |
| In-app trade approval (hold-to-approve) | ✅ | ✅ | `/trades/pending` + approve/reject; email links remain as fallback |
| Heartbeat (agentic portfolio/news watch) | ✅ | ✅ | Settings toggle + interval; spends credits (not comped); Pro = minute-level interval, free = daily |
| Tasks (agent's long-running work) | ✅ | ✅ | One markdown file per task at `tasks/{slug}.md` with YAML frontmatter (status/opened/symbols/review); syncs to `agent_tasks` via the same hook pattern as stock analysis. Read-only API — the file is the source of truth, so users steer tasks by asking the agent. See `skills/library/SKILL.md` |
| Widgets (agent-built live dashboards) | ✅ | ✅ | Declarative JSON spec + fixed tile renderer; `/widgets` API + `skills/widgets`; public share page `/share/widget/[slug]` w/ OG + clone CTA; view-driven refresh cache; per-tile source citations. **Replaced the old Visualizations gallery** (deleted Aug 2026). Mobile parity shipped Aug 5 2026: `frontend-mobile/components/widgets/` (SVG charts, WebView Plotly for `chart_spec`), list/detail screens under `app/widgets/`, Sidebar entry; publish→share sheet (web share URL); edit-via-chat-drawer is web-only. See `docs/widgets/spec.md` |
| Portfolio "Today" AI digest | ✅ | ✅ | `/insights/portfolio-digest`; watchlist fallback |
| Strategy library (explore/adopt playbooks) | ✅ | ✅ | Agent-driven via the `strategy_library` skill: home "Explore strategies" entry seeds a chat → skill lists starter playbooks (`services/strategy_starters.py`) + the user's saved ones (`finch_api.list_strategies` → `GET /strategies`), explains one, and `adopt_strategy` persists it (`strategies` table, migration 098) + binds it to the goal (`UserGoal.config.strategy`, surfaced in the `<mission>` block). Distills new ones from Reddit/pasted playbooks via `strategy_distiller`. Gallery/publish/clone deferred (§4) |
| Trade feedback (review a recent trade) | ✅ | ✅ | Agent-driven via the `trade_feedback` skill: home "Review my trades" entry seeds a chat → skill pulls trades (`finch_api.get_recent_trades` → `GET /trades/recent`, unified SnapTrade `Transaction` + Robinhood filled orders), shows a ranked table, asks which to dig into, then critiques it + suggests alternatives. Realized-P&L ranking deferred |
| Catalyst Drift Model B2 + Robinhood MCP Auto-Trader | ✅ | 🟡 | Web: `CatalystModelPanel` on Trader tab (`/catalyst-model/scorecard`, `/scan`, `/autotrader`, `/autotrader/run-now`) + `pead_autotrader` agent skill. Mobile: matching `catalystModelApi` client added in `frontend-mobile/lib/api.ts`; mobile Trader UI card deferred (mobile in-app trading was removed in b9e66af) |
| 60-Second Brokerage Trade Autopsy + Mistake Guard | ✅ | 🟡 | Web: `TradeAutopsyPanel` on Trader tab (`/trade-autopsy`, `/trade-autopsy/guard`) + `get_trade_autopsy`/`check_mistake_guard` in `trade_feedback` skill. Mobile: matching `tradeAutopsyApi` added in `frontend-mobile/lib/api.ts`; mobile UI screen deferred |
| Biotech / FDA Outcome Odds Model | ✅ | 🟡 | Web: `BiotechModelPanel` on Trader tab (`/biotech-model/overview`, `/search`, `/score`) + `biotech_odds` system skill (`0.814` AUC on completed P3 → FDA). Mobile: matching `biotechModelApi` added in `frontend-mobile/lib/api.ts`; mobile UI screen deferred |
| Smart move alerts (push + why) | — | ✅ | `services/market_monitor.py`; push is mobile-only |
| App icon badge (unread) | — | ✅ | Mobile-only by nature |
| Swaps (tax-loss harvesting) | ✅ | ❌ | Complex feature |
| TradingView chart | ✅ | ❌ | Needs WebView embed |
| Agent peek panel | ✅ | ❌ | |
| Chat message pagination | ✅ | ❌ | |
| Email notification banner | ✅ | ❌ | |
| PDF export | ✅ | ❌ | |
| Earnings transcript | ✅ | ❌ | |
| Privacy page | ✅ | ✅ | `app/privacy.tsx` |
