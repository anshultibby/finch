"""
Configuration settings for the backend

Uses Pydantic Settings for validation and type coercion.
All environment variables are defined here with their types and defaults.
"""
import os
from typing import Optional, List
from pydantic_settings import BaseSettings
from pydantic import Field, field_validator

from core.constants import Models

class Settings(BaseSettings):
    """
    Application configuration loaded from environment variables.

    All env vars are defined here - if you add a new one, add it here too.
    Pydantic will validate types and provide helpful error messages.
    """

    # =========================================================================
    # Database
    # =========================================================================
    DATABASE_URL: str = Field(
        default="postgresql://user:password@localhost/finch",
        description="PostgreSQL connection string"
    )
    DATABASE_URL_POOLER: str = Field(
        default="",
        description="PostgreSQL connection pooler URL (for IPv4/network issues)"
    )
    USE_POOLER: bool = Field(
        default=False,
        description="Use connection pooler instead of direct connection"
    )

    # =========================================================================
    # LLM Configuration
    # =========================================================================
    AGENT_LLM_MODEL: str = Field(
        default=Models.GEMINI_4_NEON,
        description="LLM model for the agent"
    )
    AGY_CLI_BIN: str = Field(
        default="agy",
        description="Path to the Antigravity CLI (`agy`) executable for agy/* models"
    )
    AGY_USE_G1_CREDITS: bool = Field(
        default=True,
        description="Enable Google AI (G1) credits fallback (`useG1Credits: true`) in the agy harness"
    )
    AGY_PRINT_TIMEOUT: str = Field(
        default="15m",
        description="Max wall-clock timeout passed to `agy --print-timeout` per turn"
    )
    SUBAGENT_LLM_MODEL: str = Field(
        default=Models.CLAUDE_HAIKU_4_5,
        description="LLM model for delegated sub-agents (cheaper than the coordinator)"
    )
    SUBAGENT_MAX_PER_CHAT: int = Field(
        default=2,
        description="Max sub-agents the delegate tool may spawn per chat (cost guard)"
    )
    # Day-trading jobs (nightly planner + intraday entry scans) run on this model
    # at the model's default effort ("high" for Haiku 5.5) instead of the global
    # coordinator default — ~30x cheaper per token than Sonnet 4.6.
    DAY_TRADING_LLM_MODEL: str = Field(
        default=Models.CLAUDE_HAIKU_5_5,
        description="LLM model for day-trading automation jobs (entry + nightly)"
    )
    # Pre-flight screen (OpenAI Decisions API) for intraday entry-scan jobs: skip
    # the full thinking session when the market backdrop doesn't warrant it.
    TRADE_SCREEN_ENABLED: bool = Field(
        default=True,
        description="Gate day-trading entry scans through the OpenAI Decisions API"
    )
    TRADE_SCREEN_MIN_PROBABILITY: float = Field(
        default=0.35,
        description="Run the entry-scan session when the screen's 'warrants a "
                    "session' probability is at least this; below it, skip. Biased "
                    "low so borderline setups still get a full look."
    )
    LLM_NUM_RETRIES: int = Field(
        default=3,
        description="How many times LiteLLM retries a transient LLM error (429 "
                    "rate limit, 529/503 overload, timeout) with exponential "
                    "backoff before giving up. Honors provider Retry-After headers."
    )
    LLM_TIMEOUT_SECONDS: Optional[float] = Field(
        default=120.0,
        description="Per-request timeout (seconds) passed to LiteLLM. "
                    "None = library default."
    )
    OPENAI_API_KEY: Optional[str] = Field(
        default=None,
        description="OpenAI API key (required for OpenAI models)"
    )
    ANTHROPIC_API_KEY: Optional[str] = Field(
        default=None,
        description="Anthropic API key (required for Claude models)"
    )
    GEMINI_API_KEY: Optional[str] = Field(
        default=None,
        description="Google Gemini API key (required for Gemini models)"
    )
    ZAI_API_KEY: Optional[str] = Field(
        default=None,
        description="Z.ai (Zhipu) API key (required for GLM models, e.g. zai/glm-5.1)"
    )

    # =========================================================================
    # External API Keys
    # =========================================================================
    SNAPTRADE_CLIENT_ID: Optional[str] = Field(
        default=None,
        description="SnapTrade client ID for portfolio access"
    )
    SNAPTRADE_CONSUMER_KEY: Optional[str] = Field(
        default=None,
        description="SnapTrade consumer key (secret)"
    )
    FMP_API_KEY: Optional[str] = Field(
        default=None,
        description="Financial Modeling Prep API key"
    )
    POLYGON_API_KEY: Optional[str] = Field(
        default=None,
        description="Polygon.io API key for market data"
    )
    INDIAN_API_KEY: Optional[str] = Field(
        default=None,
        description="indianapi.in key for Indian (NSE/BSE) stock market data"
    )
    CASPARSER_API_KEY: Optional[str] = Field(
        default=None,
        description="CASParser API key for Indian demat account holdings via CDSL OTP flow"
    )
    MARKETDATA_API_KEY: Optional[str] = Field(
        default=None,
        description="MarketData.app API key for options data (real-time & historical chains, Greeks, IV)"
    )
    SERPER_API_KEY: Optional[str] = Field(
        default=None,
        description="Serper API key for Google search"
    )
    FRED_API_KEY: Optional[str] = Field(
        default=None,
        description="St. Louis Fed FRED API key for macro data & release calendar"
    )
    REDDIT_CLIENT_ID: Optional[str] = Field(
        default=None,
        description="Reddit app client ID for sentiment data"
    )
    REDDIT_CLIENT_SECRET: Optional[str] = Field(
        default=None,
        description="Reddit app client secret"
    )
    FETCHLAYER_API_KEY: Optional[str] = Field(
        default=None,
        description="FetchLayer third-party Reddit data API key (sk-...) — provider backend for community reading"
    )
    REDDIT_BACKEND: str = Field(
        default="official",
        description="Which backend reddit_api uses to read communities: 'official' or 'fetchlayer'"
    )
    ODDS_API_KEY: Optional[str] = Field(
        default=None,
        description="The Odds API key for live sports odds data"
    )
    E2B_API_KEY: Optional[str] = Field(
        default=None,
        description="E2B API key for sandboxed code execution"
    )
    E2B_TEMPLATE_ID: Optional[str] = Field(
        default=None,
        description=(
            "E2B sandbox template ID with pre-installed packages. "
            "Build with: python backend/sandbox/build_template.py. "
            "If unset, falls back to the default E2B code-interpreter template "
            "and installs packages at runtime (slower, less reliable)."
        )
    )

    # =========================================================================
    # Supabase Storage & Auth
    # =========================================================================
    SUPABASE_URL: str = Field(
        default="",
        description="Supabase project URL (required for auth + storage)"
    )
    SUPABASE_SERVICE_KEY: str = Field(
        default="",
        description="Supabase service role key (server-side only)"
    )
    SUPABASE_STORAGE_BUCKET: str = Field(
        default="chat-files",
        description="Supabase storage bucket name"
    )

    # =========================================================================
    # Security
    # =========================================================================
    ENCRYPTION_KEY: Optional[str] = Field(
        default=None,
        description="Fernet encryption key for sensitive data"
    )

    # =========================================================================
    # API Server
    # =========================================================================
    API_HOST: str = Field(
        default="0.0.0.0",
        description="Host to bind the API server"
    )
    API_PORT: int = Field(
        default=8000,
        description="Port for the API server"
    )
    FRONTEND_URL: str = Field(
        default="http://localhost:3000",
        description="Frontend base URL for Stripe redirects"
    )
    CORS_ORIGINS: str = Field(
        default="http://localhost:3000,http://localhost:3001,http://localhost:3002,http://localhost:3003,http://localhost:3004,http://localhost:8081,http://192.168.1.66:8081,http://192.168.1.66:19006,https://finch-omega.vercel.app,https://finchapp.ai,https://www.finchapp.ai",
        description="Allowed CORS origins (comma-separated)"
    )

    # =========================================================================
    # Chat Configuration
    # =========================================================================
    CHAT_HISTORY_LIMIT: int = Field(
        default=500,
        description=(
            "Max messages loaded into LLM context. This is a coarse backstop only — "
            "actual context size is managed by the token-aware session pruner "
            "(CONTEXT_* settings) and compaction (COMPACTION_*). Kept high so that "
            "tool-heavy chats (many tool results per turn) don't prematurely drop "
            "conversational history that still fits comfortably in the window."
        )
    )

    # =========================================================================
    # Agent Tool Configuration
    # =========================================================================
    AGENT_TOOLS: List[str] = Field(
        default=[
            # Research
            'web_search',
            'news_search',
            'scrape_url',
            # Sandbox
            'bash',
            # File management
            'write_chat_file',
            'read_chat_file',
            'replace_in_chat_file',
            # Brokerage / SnapTrade
            'connect_brokerage',
            'get_brokerage_status',
            'get_portfolio',
            # Orchestration
            'delegate',
        ],
        description="All agent tools"
    )

    # =========================================================================
    # Context Management
    # =========================================================================
    CONTEXT_WINDOW_TOKENS: int = Field(
        default=800000,
        description="Working context budget in tokens. Opus 4.8 and Sonnet 4.6 "
                    "both support a 1M-token window by default (no beta header, "
                    "no long-context premium); we cap at 800K to leave headroom "
                    "for the final tool-loop call and output tokens before the "
                    "hard 1M limit."
    )
    CONTEXT_PRUNE_ENABLED: bool = Field(
        default=True,
        description="Evict old tool results from in-memory context before each LLM call"
    )
    CONTEXT_PRUNE_KEEP_LAST_ASSISTANTS: int = Field(
        default=3,
        description="Number of recent assistant messages whose tool results are protected from eviction"
    )
    CONTEXT_BUDGET_RATIO: float = Field(
        default=0.50,
        description="Fraction of context window allocated to total content (tool results evicted oldest-first beyond this)"
    )
    CONTEXT_SINGLE_TOOL_RESULT_RATIO: float = Field(
        default=0.15,
        description="Max fraction of context window any single tool result may occupy"
    )
    CONTEXT_OVERFLOW_RATIO: float = Field(
        default=0.90,
        description="If estimated tokens exceed this ratio after pruning, force early compaction"
    )
    STORAGE_MAX_TOOL_RESULT_CHARS: int = Field(
        default=400000,
        description="Hard cap on tool result size at persistence time (chars)"
    )
    TOOL_READ_FILE_MAX_CHARS: int = Field(
        default=40000,
        description="Cap on a whole-file read_chat_file result (chars, ~10K tokens). "
                    "Over this, head+tail are returned with a pointer to "
                    "start_line/end_line. A tool result is re-sent on every "
                    "subsequent LLM call of the run, so an uncapped read of a "
                    "large file is charged dozens of times, not once. Explicit "
                    "start_line/end_line ranges bypass the cap."
    )
    COMPACTION_ENABLED: bool = Field(
        default=True,
        description="Summarize old history into a persistent compaction message when context is large"
    )
    COMPACTION_THRESHOLD_RATIO: float = Field(
        default=0.80,
        description="Fraction of context window at which compaction is triggered"
    )
    COMPACTION_MODEL: str = Field(
        default=Models.CLAUDE_SONNET_4_5,
        description="Model used for compaction summarization (prefer a cheap/fast model)"
    )
    COMPACTION_SUMMARY_MAX_TOKENS: int = Field(
        default=8192,
        description="Max tokens for compaction summary output"
    )

    # =========================================================================
    # Dreaming (post-chat reflection)
    # =========================================================================
    DREAMING_ENABLED: bool = Field(
        default=True,
        description="Enable post-chat dreaming (background reflection)"
    )
    DREAMING_COOLDOWN_MINUTES: int = Field(
        default=30,
        description="Minimum minutes between dreams for the same bot"
    )
    DREAMING_MODEL: str = Field(
        default=Models.CLAUDE_SONNET_4_6,
        description="Model used for dreaming reflection"
    )
    DREAMING_MAX_CHAT_HISTORY: int = Field(
        default=5,
        description="Max recent chats to include in dream context"
    )

    # =========================================================================
    # Observability (LangFuse)
    # =========================================================================
    LANGFUSE_PUBLIC_KEY: Optional[str] = Field(
        default=None,
        description="LangFuse public key for LLM observability"
    )
    LANGFUSE_SECRET_KEY: Optional[str] = Field(
        default=None,
        description="LangFuse secret key"
    )
    LANGFUSE_HOST: str = Field(
        default="https://cloud.langfuse.com",
        description="LangFuse host URL"
    )

    # =========================================================================
    # Trade Notifications (SMS/Email confirmation)
    # =========================================================================
    TWILIO_ACCOUNT_SID: Optional[str] = Field(
        default=None,
        description="Twilio account SID for SMS trade confirmations"
    )
    TWILIO_AUTH_TOKEN: Optional[str] = Field(
        default=None,
        description="Twilio auth token"
    )
    TWILIO_FROM_NUMBER: Optional[str] = Field(
        default=None,
        description="Twilio phone number to send from (e.g. +1234567890)"
    )
    NOTIFICATION_PHONE: Optional[str] = Field(
        default=None,
        description="Your phone number to receive trade confirmations (e.g. +1234567890)"
    )
    RESEND_API_KEY: Optional[str] = Field(
        default=None,
        description="Resend API key for email trade confirmations"
    )
    NOTIFICATION_EMAIL: Optional[str] = Field(
        default=None,
        description="Your email to receive trade confirmations"
    )
    RESEND_FROM_EMAIL: Optional[str] = Field(
        default=None,
        description="Sender email for notifications (must match a verified Resend domain)"
    )
    APP_BASE_URL: str = Field(
        default="https://finchapp.ai",
        description="Base URL for approval links in notifications"
    )
    FINCH_BACKEND_URL: str = Field(
        default="http://localhost:8000",
        description="Public URL of this backend, used by E2B sandbox to call back. Must be internet-reachable in production."
    )

    # =========================================================================
    # Robinhood Agentic Trading (MCP)
    # =========================================================================
    # Robinhood's agentic-trading MCP is a standard remote MCP server gated by
    # OAuth 2.1 + PKCE + dynamic client registration (RFC 7591). No pre-arranged
    # credentials are needed — Finch self-registers a public client at connect
    # time. These defaults come from the server's published OAuth metadata
    # (/.well-known/oauth-authorization-server) and are overridable via .env.
    ROBINHOOD_MCP_URL: str = Field(
        default="https://agent.robinhood.com/mcp/trading",
        description="Robinhood agentic-trading MCP server (Streamable HTTP)."
    )
    ROBINHOOD_OAUTH_REGISTRATION_URL: str = Field(
        default="https://agent.robinhood.com/oauth/trading/register",
        description="RFC 7591 dynamic client registration endpoint."
    )
    ROBINHOOD_OAUTH_AUTHORIZE_URL: str = Field(
        default="https://robinhood.com/oauth",
        description="User-facing authorization endpoint (login + consent + funding)."
    )
    ROBINHOOD_OAUTH_TOKEN_URL: str = Field(
        default="https://api.robinhood.com/oauth2/token/",
        description="OAuth token endpoint (authorization_code + refresh_token grants)."
    )
    ROBINHOOD_OAUTH_SCOPE: str = Field(
        default="internal",
        description="OAuth scope advertised by the Robinhood MCP server."
    )

    # =========================================================================
    # Payments (Stripe)
    # =========================================================================
    STRIPE_SECRET_KEY: Optional[str] = Field(
        default=None,
        description="Stripe secret key (sk_live_... or sk_test_...)"
    )
    STRIPE_WEBHOOK_SECRET: Optional[str] = Field(
        default=None,
        description="Stripe webhook signing secret (whsec_...)"
    )
    STRIPE_PRO_PRICE_ID: Optional[str] = Field(
        default=None,
        description="Stripe Price ID for the Pro subscription (price_...)"
    )
    # In-App Purchase (Apple, via RevenueCat) — iOS Pro subscription.
    REVENUECAT_WEBHOOK_AUTH: Optional[str] = Field(
        default=None,
        description="Shared secret RevenueCat sends verbatim in the Authorization header "
                    "of webhook POSTs (set the same value in the RevenueCat dashboard)."
    )
    ADMIN_SECRET: Optional[str] = Field(
        default=None,
        description="Secret token for admin-only API endpoints (set a strong random value)"
    )

    # =========================================================================
    # Observability & Alerting
    # =========================================================================
    SENTRY_DSN: Optional[str] = Field(
        default=None,
        description="Sentry DSN. If unset, Sentry is disabled (no-op)."
    )
    SENTRY_ENVIRONMENT: str = Field(
        default="development",
        description="Sentry environment tag (e.g. 'production', 'development')"
    )
    SENTRY_TRACES_SAMPLE_RATE: float = Field(
        default=0.0,
        description="Fraction of transactions to send to Sentry for performance tracing (0.0-1.0)"
    )
    TOOL_ALERTS_ENABLED: bool = Field(
        default=False,
        description=(
            "Send Finch's own email when a tool fails/runs slow. Off by default: "
            "Sentry is the single alert channel (its dashboard rule emails on the "
            "events we report). Turn on only if you want Finch's email in addition."
        )
    )
    TOOL_ALERT_SLOW_MS: int = Field(
        default=30000,
        description="Tool calls slower than this (ms) trigger a slow-call alert"
    )
    TOOL_ALERT_THROTTLE_SECONDS: int = Field(
        default=3600,
        description=(
            "Once a signature crosses TOOL_ALERT_MIN_FAILURES, suppress further "
            "alerts for it for this many seconds (so the 6th, 7th... failures don't re-fire)"
        )
    )
    TOOL_ALERT_MIN_FAILURES: int = Field(
        default=5,
        description=(
            "Only report a tool+error signature to Sentry once it has failed this many "
            "times within TOOL_ALERT_WINDOW_SECONDS. Keeps one-off blips out of Sentry."
        )
    )
    TOOL_ALERT_WINDOW_SECONDS: int = Field(
        default=3600,
        description="Rolling window (seconds) over which repeated failures are counted toward TOOL_ALERT_MIN_FAILURES"
    )

    # =========================================================================
    # Debug Settings
    # =========================================================================
    DEBUG_CHAT_LOGS: bool = Field(
        default=False,
        description="Save full conversation logs to chat_logs/"
    )
    ENABLE_TIMING_LOGS: bool = Field(
        default=True,
        description="Log performance timing (backend only)"
    )

    # =========================================================================
    # Validators
    # =========================================================================
    @property
    def cors_origins_list(self) -> List[str]:
        """Parse comma-separated CORS origins into a list"""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(',') if origin.strip()]

    @field_validator('API_PORT', mode='before')
    @classmethod
    def parse_port(cls, v):
        """Handle Railway's PORT env var"""
        if v is None:
            # Check for Railway's PORT
            return int(os.getenv('PORT', 8000))
        return int(v)

    # =========================================================================
    # Helper Methods
    # =========================================================================
    def get_database_url(self) -> str:
        """Get the appropriate database URL based on USE_POOLER setting"""
        if self.USE_POOLER and self.DATABASE_URL_POOLER:
            return self.DATABASE_URL_POOLER
        return self.DATABASE_URL

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",  # Ignore extra env vars not defined here
    }


# Global settings instance - import this
settings = Settings()

# Alias for backward compatibility with code using `from config import Config`
Config = settings
