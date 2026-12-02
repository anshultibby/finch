"""Historical earnings dataset builder with disk caching and survivorship mitigation.

Pulls US exchange stocks (both active AND delisted from NYSE/NASDAQ/AMEX), fetches
historical earnings calendars across 2021-07 to 2026-11, downloads daily OHLCV via
batched FMP calls, and constructs the strictly-observable feature + outcome dataset.
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from .config import (
    CACHE_DIR,
    CALENDAR_CACHE_DIR,
    CALENDAR_START_DATE,
    DATASET_PATH,
    EVENTS_END_DATE,
    EVENTS_START_DATE,
    PRICE_END_DATE,
    PRICE_START_DATE,
    PRICES_CACHE_DIR,
    US_EXCHANGES,
)
from .features import compute_forward_outcomes, extract_event_features, parse_bars_arrays, safe_surprise_pct
from .fmp_client import FMPClient


def _is_clean_us_ticker(sym: str) -> bool:
    if not sym or "." in sym or "-" in sym or "^" in sym or "/" in sym:
        return False
    if not sym.isalpha() or len(sym) > 5:
        return False
    # Drop 5-letter OTC foreign ordinaries/ADRs/warrants/units/rights
    if len(sym) == 5 and sym[-1] in ("F", "Y", "W", "U", "R"):
        return False
    return True


def fetch_us_universe(client: FMPClient) -> Tuple[Set[str], Dict[str, str]]:
    """Return (us_symbols, symbol_status_map) combining active + delisted US exchange stocks."""
    stock_list_path = CACHE_DIR / "stock_list.json"
    stock_list = client.get("/stock/list", cache_path=stock_list_path)

    active: Set[str] = set()
    status: Dict[str, str] = {}
    for row in stock_list if isinstance(stock_list, list) else []:
        sym = str(row.get("symbol") or "").upper()
        ex = str(row.get("exchangeShortName") or "").upper()
        typ = str(row.get("type") or "").lower()
        if ex in US_EXCHANGES and typ == "stock" and _is_clean_us_ticker(sym):
            active.add(sym)
            status[sym] = "active"

    # Pull delisted US exchange stocks (mitigates survivorship bias!)
    delisted_path = CACHE_DIR / "delisted_us.json"
    if delisted_path.exists():
        with delisted_path.open("r", encoding="utf-8") as f:
            delisted_rows = json.load(f)
    else:
        delisted_rows = []
        for page in range(30):
            rows = client.get("/delisted-companies", {"page": page, "limit": 100})
            if not isinstance(rows, list) or not rows:
                break
            delisted_rows.extend(rows)
            # Stop once delistedDate goes well before our window
            dates = [str(r.get("delistedDate") or "") for r in rows if r.get("delistedDate")]
            if dates and max(dates) < "2021-12-01":
                break
        delisted_path.parent.mkdir(parents=True, exist_ok=True)
        with delisted_path.open("w", encoding="utf-8") as f:
            json.dump(delisted_rows, f)

    delisted: Set[str] = set()
    for row in delisted_rows:
        sym = str(row.get("symbol") or "").upper()
        ex = str(row.get("exchange") or "").upper()
        d_dt = str(row.get("delistedDate") or "")
        if ex in US_EXCHANGES and _is_clean_us_ticker(sym) and d_dt >= "2022-01-01":
            delisted.add(sym)
            status.setdefault(sym, "delisted")

    combined = active | delisted
    print(f"[universe] active US stocks={len(active)}, delisted US stocks(>=2022)={len(delisted)}, total={len(combined)}")
    return combined, status


def fetch_historical_calendar(
    client: FMPClient,
    start_date: str = CALENDAR_START_DATE,
    end_date: str = EVENTS_END_DATE,
    chunk_days: int = 14,
) -> List[Dict[str, Any]]:
    """Fetch and cache FMP /earning_calendar across the full historical range."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    windows: List[Tuple[str, str]] = []
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=chunk_days - 1), end)
        windows.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)

    CALENDAR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    all_rows: List[Dict[str, Any]] = []

    def _fetch_one(win: Tuple[str, str]) -> List[Dict[str, Any]]:
        frm, to = win
        cpath = CALENDAR_CACHE_DIR / f"cal_{frm}_{to}.json"
        return client.earning_calendar(frm, to, cache_path=cpath)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_fetch_one, w): w for w in windows}
        done = 0
        for fut in as_completed(futures):
            rows = fut.result()
            all_rows.extend(rows)
            done += 1
            if done % 25 == 0 or done == len(windows):
                print(f"[calendar] fetched {done}/{len(windows)} windows ({len(all_rows):,} raw rows)")
    return all_rows


def _price_cache_path(symbol: str) -> Path:
    return PRICES_CACHE_DIR / f"{symbol}.json"


def fetch_prices_for_symbols(
    client: FMPClient,
    symbols: List[str],
    frm: str = PRICE_START_DATE,
    to: str = PRICE_END_DATE,
) -> Dict[str, Dict[str, Any]]:
    """Fetch and disk-cache full multi-year daily OHLCV for symbols (single-symbol FMP endpoint)."""
    PRICES_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    missing = [s for s in symbols if not _price_cache_path(s).exists()]
    print(f"[prices] total symbols={len(symbols)}, cached={len(symbols) - len(missing)}, to_fetch={len(missing)}")

    if missing:
        def _fetch_one(sym: str) -> int:
            try:
                hist = client.historical_prices(sym, frm, to)
            except Exception as e:
                print(f"[prices] warning: failed {sym}: {e}")
                return 0
            p = _price_cache_path(sym)
            tmp = p.with_suffix(".json.tmp")
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(hist, f)
            tmp.replace(p)
            return 1 if hist else 0

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_fetch_one, s) for s in missing]
            done = 0
            non_empty = 0
            for fut in as_completed(futs):
                non_empty += fut.result()
                done += 1
                if done % 100 == 0 or done == len(missing):
                    print(f"[prices] fetched {done}/{len(missing)} symbols ({non_empty} non-empty)")

    parsed: Dict[str, Dict[str, Any]] = {}
    for sym in symbols:
        p = _price_cache_path(sym)
        if not p.exists():
            continue
        with p.open("r", encoding="utf-8") as f:
            hist = json.load(f)
        arr = parse_bars_arrays(hist)
        if arr is not None:
            parsed[sym] = arr
    print(f"[prices] loaded valid OHLCV series for {len(parsed)}/{len(symbols)} symbols")
    return parsed


def build_dataset(
    *,
    max_symbols: Optional[int] = 1200,
    force_rebuild: bool = False,
) -> pd.DataFrame:
    """Build or load the complete historical earnings catalyst dataset.

    To avoid survivorship bias when sampling symbols (if `max_symbols` is set):
    - Eligible symbols are drawn from BOTH active and delisted US exchange stocks
      that reported earnings with explicit BMO/AMC timing and valid EPS estimates.
    - Sampling (if needed) is strictly by deterministic alphabetical/hash order or
      minimum event count — NEVER by current market cap or future return!
    """
    if DATASET_PATH.exists() and not force_rebuild:
        df = pd.read_parquet(DATASET_PATH)
        print(f"[dataset] loaded cached dataset: {len(df):,} events, {df['symbol'].nunique()} symbols")
        return df

    client = FMPClient(calls_per_second=3.5)
    us_universe, status_map = fetch_us_universe(client)
    raw_cal = fetch_historical_calendar(client)

    # Deduplicate calendar events by (symbol, date) and filter to US exchange stocks
    dedup: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in raw_cal:
        sym = str(r.get("symbol") or "").upper()
        dt = str(r.get("date") or "")
        if not dt or sym not in us_universe:
            continue
        if r.get("eps") is None or r.get("epsEstimated") is None:
            continue
        t = str(r.get("time") or "").strip().lower()
        if t not in ("bmo", "amc"):
            continue
        # Validate surprise hygiene early (strictly observable from reported + est EPS)
        if safe_surprise_pct(r.get("eps"), r.get("epsEstimated")) is None:
            continue
        key = (sym, dt)
        # Keep the entry that has revenue populated if duplicates exist
        prev = dedup.get(key)
        if prev is None or (prev.get("revenue") is None and r.get("revenue") is not None):
            dedup[key] = r

    # Group events by symbol sorted chronologically (needed for prior beat_streak)
    by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for (_, _), row in dedup.items():
        by_sym.setdefault(row["symbol"].upper(), []).append(row)
    for sym in by_sym:
        by_sym[sym].sort(key=lambda x: x["date"])

    # Keep symbols that have at least 2 valid events in [EVENTS_START_DATE, EVENTS_END_DATE]
    # and include BOTH active and delisted stocks without any forward-looking filter.
    eligible_syms = [
        sym for sym, evs in by_sym.items()
        if sum(1 for e in evs if EVENTS_START_DATE <= e["date"] <= EVENTS_END_DATE) >= 2
    ]
    print(f"[calendar] cleaned events={len(dedup):,}, eligible US symbols(>=2 events)={len(eligible_syms)}")

    # Deterministic, unbiased subsetting if max_symbols is specified:
    # use stable hash of ticker so we do NOT bias toward mega-caps, survivors, or A-M tickers!
    if max_symbols is not None and len(eligible_syms) > max_symbols:
        import hashlib
        eligible_syms.sort(key=lambda s: hashlib.md5(s.encode("utf-8")).hexdigest())
        selected_syms = eligible_syms[:max_symbols]
        print(f"[calendar] unbiased hash-sampled {len(selected_syms)}/{len(eligible_syms)} symbols (active+delisted)")
    else:
        selected_syms = sorted(eligible_syms)

    # Fetch SPY + selected symbols
    prices = fetch_prices_for_symbols(client, ["SPY"] + selected_syms)
    spy = prices.get("SPY")
    if spy is None:
        raise RuntimeError("Failed to fetch SPY benchmark prices")

    records: List[Dict[str, Any]] = []
    skipped_liquidity = 0
    skipped_outcomes = 0

    for sym in selected_syms:
        bars = prices.get(sym)
        if bars is None:
            continue
        evs = by_sym[sym]
        beat_streak = 0
        prior_surp: Optional[float] = None

        for ev in evs:
            dt = ev["date"]
            cur_surp = safe_surprise_pct(ev.get("eps"), ev.get("epsEstimated"))

            if EVENTS_START_DATE <= dt <= EVENTS_END_DATE:
                feat = extract_event_features(
                    symbol=sym,
                    announce_date=dt,
                    timing=ev.get("time", ""),
                    eps=ev.get("eps"),
                    eps_est=ev.get("epsEstimated"),
                    rev=ev.get("revenue"),
                    rev_est=ev.get("revenueEstimated"),
                    beat_streak=beat_streak,
                    prior_eps_surprise_pct=prior_surp,
                    bars=bars,
                    spy=spy,
                    enforce_liquidity=True,
                )
                if feat is None:
                    skipped_liquidity += 1
                else:
                    outcomes = compute_forward_outcomes(feat, bars, spy)
                    if outcomes is None:
                        skipped_outcomes += 1
                    else:
                        rec = {**feat, **outcomes, "listing_status": status_map.get(sym, "active")}
                        records.append(rec)

            # Update prior streak strictly AFTER processing current event
            if cur_surp is not None:
                if cur_surp > 0:
                    beat_streak += 1
                else:
                    beat_streak = 0
                prior_surp = cur_surp

    df = pd.DataFrame(records)
    if df.empty:
        raise RuntimeError("No valid historical earnings events built!")

    df = df.sort_values(["rx_date", "symbol"]).reset_index(drop=True)
    DATASET_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(DATASET_PATH, index=False)

    n_delisted = int((df["listing_status"] == "delisted").sum())
    print(
        f"[dataset] built {len(df):,} liquid events across {df['symbol'].nunique()} symbols "
        f"(delisted events={n_delisted}, skipped_liq={skipped_liquidity:,}, skipped_out={skipped_outcomes:,})"
    )
    print(f"[dataset] date range: {df['rx_date'].min()} .. {df['rx_date'].max()}")
    print(f"[dataset] saved to {DATASET_PATH}")
    return df


if __name__ == "__main__":
    force = "--force" in sys.argv
    # Default: pull 1,500 unbiased US symbols (~10,000+ raw -> ~6,000+ liquid events!)
    # That gives rock-solid statistical power across liquidity buckets and regimes.
    max_s = 1500
    for arg in sys.argv[1:]:
        if arg.startswith("--max-symbols="):
            val = arg.split("=", 1)[1]
            max_s = None if val.lower() == "none" else int(val)
    build_dataset(max_symbols=max_s, force_rebuild=force)
