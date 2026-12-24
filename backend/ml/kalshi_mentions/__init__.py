"""Kalshi Non-Sports Mentions Tracker & Empirical Bayes Base-Rate Model (Engine 3)."""
from .model import (
    EXCLUDED_MENTION_PREFIXES,
    SPORTS_MENTION_PREFIXES,
    KalshiMentionsModel,
    classify_mention_bucket,
    is_excluded_mention,
    is_mention_ticker,
    is_sports_mention,
    kalshi_taker_fee_per_contract,
    normalize_word_token,
    allocate_event_sizing,
)

__all__ = [
    "EXCLUDED_MENTION_PREFIXES",
    "SPORTS_MENTION_PREFIXES",
    "KalshiMentionsModel",
    "classify_mention_bucket",
    "is_excluded_mention",
    "is_mention_ticker",
    "is_sports_mention",
    "kalshi_taker_fee_per_contract",
    "normalize_word_token",
    "allocate_event_sizing",
]
