"""
API route handlers
"""
from .chat import router as chat_router
from .snaptrade import router as snaptrade_router
from .robinhood import router as robinhood_router
from .resources import router as resources_router
from .chat_files import router as chat_files_router
from .api_keys import router as api_keys_router
from .credits import router as credits_router
from .market import router as market_router
from .watchlist import router as watchlist_router
from .push import router as push_router
from .analysis import router as analysis_router
from .bot_store import router as bot_store_router
from .account import router as account_router
from .trades import router as trades_router
from .apple_notifications import router as apple_notifications_router
from .casparser import router as casparser_router
from .widget import router as widget_router
from .trade_ideas import router as trade_ideas_router
from .strategies import router as strategies_router
from .theses import router as theses_router
from .catalyst_model import router as catalyst_model_router
from .trade_autopsy import router as trade_autopsy_router
from .biotech_model import router as biotech_model_router
from .kalshi_mentions import router as kalshi_mentions_router

__all__ = [
    "chat_router",
    "snaptrade_router",
    "robinhood_router",
    "resources_router",
    "chat_files_router",
    "api_keys_router",
    "credits_router",
    "market_router",
    "watchlist_router",
    "push_router",
    "analysis_router",
    "bot_store_router",
    "account_router",
    "trades_router",
    "apple_notifications_router",
    "casparser_router",
    "widget_router",
    "trade_ideas_router",
    "strategies_router",
    "theses_router",
    "catalyst_model_router",
    "trade_autopsy_router",
    "biotech_model_router",
    "kalshi_mentions_router",
]

