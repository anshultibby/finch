from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import time

from slowapi.errors import RateLimitExceeded

from core.config import Config
from core.rate_limit import limiter
from routes import chat_router, snaptrade_router, robinhood_router, resources_router, chat_files_router, api_keys_router, credits_router, market_router, watchlist_router, push_router, analysis_router, bot_store_router, account_router, trades_router, apple_notifications_router, casparser_router, widget_router, trade_ideas_router, strategies_router, theses_router, catalyst_model_router, trade_autopsy_router, biotech_model_router, kalshi_mentions_router
from routes.analytics import router as analytics_router
from routes.jobs import router as jobs_router
from routes.brief import router as brief_router
from routes.insights import router as insights_router
from routes.activity import router as activity_router
from routes.tasks import router as tasks_router
from utils.logger import configure_logging, get_logger
from utils.tracing import setup_tracing
from utils.sentry import setup_sentry

# Configure logging for the entire application
configure_logging()
logger = get_logger(__name__)

# Initialize Sentry before the app handles requests (no-op if SENTRY_DSN unset)
setup_sentry()

# Import tool definitions to register all tools
from modules.tools import definitions  # noqa: F401 - imported for side effects (tool registration)
from modules.tools.implementations import delegate  # noqa: F401 - imported for side effects (tool registration)

app = FastAPI(
    title="Finch API",
    description="AI financial partner — research, portfolio analysis, and trade automations",
    version="4.0.0"
)

app.state.limiter = limiter

@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(status_code=429, content={"detail": "Rate limit exceeded. Please try again later."})

# Setup OpenTelemetry tracing (auto-instruments FastAPI, DB, HTTP)
setup_tracing(app)

# Add simple timing middleware for request duration logging
@app.middleware("http")
async def log_requests(request, call_next):
    from core.database import get_pool_status
    from fastapi.responses import JSONResponse
    import traceback

    start_time = time.time()

    try:
        response = await call_next(request)
        duration = (time.time() - start_time) * 1000

        logger.info(
            f"{request.method} {request.url.path} - {response.status_code} ({duration:.0f}ms)",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round(duration, 2),
                "type": "http_request"
            }
        )
        return response
    except Exception as e:
        duration = (time.time() - start_time) * 1000

        # Check if it's a connection pool timeout error
        error_str = str(e)
        if "QueuePool limit" in error_str or "connection timed out" in error_str:
            pool_status = get_pool_status()
            if pool_status.get('pooled', True):
                logger.error(
                    f"DATABASE POOL EXHAUSTED - {request.method} {request.url.path} ({duration:.0f}ms) - "
                    f"Pool: {pool_status['checked_out']}/{pool_status['total']} in use, "
                    f"{pool_status['overflow']} overflow active"
                )
            else:
                logger.error(f"DATABASE CONNECTION FAILED (NullPool) - {request.method} {request.url.path} ({duration:.0f}ms)")
            logger.error(f"Full error: {error_str}")
            logger.error(f"Traceback:\n{traceback.format_exc()}")

            return JSONResponse(
                status_code=503,
                content={
                    "detail": "Database connection pool exhausted. Please try again in a moment.",
                    "error_type": "connection_pool_timeout"
                }
            )

        # Re-raise other exceptions to be handled by FastAPI
        raise

logger.info("Finch API initialized")


# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=Config.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Admin-Secret", "X-User-ID", "Stripe-Signature"],
)


@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response

# Include routers
app.include_router(chat_router)
app.include_router(snaptrade_router)
app.include_router(robinhood_router)
app.include_router(resources_router)
app.include_router(analytics_router)
app.include_router(chat_files_router)
app.include_router(api_keys_router)
app.include_router(credits_router)
app.include_router(market_router)
app.include_router(watchlist_router)
app.include_router(push_router)
app.include_router(analysis_router)
app.include_router(bot_store_router)
app.include_router(jobs_router)
app.include_router(brief_router)
app.include_router(insights_router)
app.include_router(activity_router)
app.include_router(account_router)
app.include_router(trades_router)
app.include_router(apple_notifications_router)
app.include_router(casparser_router)
app.include_router(widget_router)
app.include_router(trade_ideas_router)
app.include_router(tasks_router)
app.include_router(strategies_router)
app.include_router(theses_router)
app.include_router(catalyst_model_router)
app.include_router(trade_autopsy_router)
app.include_router(biotech_model_router)
app.include_router(kalshi_mentions_router)


import asyncio
import os

# Background task for monitoring connection pool
_pool_monitor_task = None

# Long-lived background loops. asyncio only keeps *weak* references to tasks, so
# a bare create_task() can be garbage-collected mid-execution and silently stop
# the loop (killing job scheduling, the reaper, alerts, etc.). Holding a strong
# reference here also gives shutdown something to cancel.
_background_tasks: set[asyncio.Task] = set()


# Local dev servers share the prod database, so their schedulers/monitors would
# double-run jobs and double-send pushes. Set DISABLE_BACKGROUND_JOBS=1 to serve
# the API only.
_BACKGROUND_DISABLED = os.getenv("DISABLE_BACKGROUND_JOBS", "").lower() in ("1", "true", "yes")


def _spawn_background(coro, name: str) -> asyncio.Task | None:
    """Start a long-lived background loop and keep a strong reference to it."""
    if _BACKGROUND_DISABLED:
        coro.close()
        logger.info(f"Background loop '{name}' skipped (DISABLE_BACKGROUND_JOBS)")
        return None
    task = asyncio.create_task(coro, name=name)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)

    def _log_if_failed(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.error(f"Background loop '{name}' died: {exc}", exc_info=exc)

    task.add_done_callback(_log_if_failed)
    return task

async def monitor_connection_pool():
    """Background task to monitor connection pool usage"""
    from core.database import get_pool_status

    while True:
        try:
            await asyncio.sleep(60)  # Check every minute
            pool_status = get_pool_status()
            if not pool_status.get('pooled', True):
                continue  # NullPool — nothing to monitor
            usage_percent = (pool_status['checked_out'] / pool_status['total']) * 100 if pool_status['total'] > 0 else 0

            # Log warning if pool usage is high
            if usage_percent > 80:
                logger.warning(
                    f"High DB pool usage: {pool_status['checked_out']}/{pool_status['total']} "
                    f"({usage_percent:.1f}% - {pool_status['overflow']} overflow active)"
                )
            elif usage_percent > 60:
                logger.info(
                    f"DB pool usage: {pool_status['checked_out']}/{pool_status['total']} "
                    f"({usage_percent:.1f}%)"
                )
        except Exception as e:
            logger.error(f"Error in pool monitor: {e}")


@app.on_event("startup")
async def startup_event():
    """Initialize services on startup"""
    global _pool_monitor_task
    from services.storage import storage_service
    from core.database import get_pool_status

    # Fail loud if the installed e2b SDK can't create sandboxes (beta_create /
    # auto_pause). Otherwise code execution breaks silently for every user.
    from modules.tools.implementations.code_execution import assert_sandbox_sdk_compatible
    assert_sandbox_sdk_compatible()
    logger.info("e2b sandbox SDK compatibility verified")

    # Log database connection pool configuration
    pool_status = get_pool_status()
    if pool_status.get('pooled', True):
        logger.info(f"Database connection pool: size={pool_status['size']}, overflow={pool_status['overflow']}, total_max={pool_status['total']}, timeout={pool_status['timeout']}s")
    else:
        logger.info("Database: NullPool mode (transaction-mode pgbouncer — no idle connections held)")

    # Start background pool monitoring
    _pool_monitor_task = asyncio.create_task(monitor_connection_pool())
    logger.info("Started connection pool monitoring")

    # Push any edits to the built-in automation instructions onto rows that were
    # provisioned earlier. Runs before the waker so a job firing on this boot
    # already picks up the current text.
    from services.system_jobs import refresh_builtin_messages
    await refresh_builtin_messages()

    # Start the scheduled-job waker (file-backed jobs)
    from services.job_scheduler import run_job_loop
    _spawn_background(run_job_loop(), "job-scheduler")
    logger.info("Started job scheduler")

    # Start the stale SnapTrade connection reaper (de-registers dormant users
    # to stop per-user connection fees; soft purge keeps cached portfolio).
    from services.snaptrade_reaper import run_reaper_loop
    _spawn_background(run_reaper_loop(), "snaptrade-reaper")
    logger.info("Started SnapTrade stale-connection reaper")

    # Start the chat processing-flag reaper (clears leaked chats.is_processing so
    # a chat whose generation died mid-turn doesn't stay stuck "thinking" forever).
    from services.processing_reaper import run_processing_reaper_loop
    _spawn_background(run_processing_reaper_loop(), "processing-reaper")
    logger.info("Started chat processing-flag reaper")

    # Start the market monitor (intraday smart alerts: pushes a "why it moved"
    # explanation when a watched holding crosses a move threshold).
    from services.market_monitor import run_market_monitor_loop
    _spawn_background(run_market_monitor_loop(), "market-monitor")
    logger.info("Started market monitor")

    # Corporate-events watch: earnings heads-up/recap + dividend changes, once
    # per trading day after the close (services/events_watch.py).
    from services.events_watch import run_events_watch_loop
    _spawn_background(run_events_watch_loop(), "events-watch")
    logger.info("Started events watch")

    # Start the nightly ledger review (cheap GLM analysis of each user's
    # watchlist/portfolio written into the agent-activity ledger).
    from services.ledger_review import run_ledger_review_loop
    _spawn_background(run_ledger_review_loop(), "ledger-review")
    logger.info("Started ledger review")

    # Start the trade-idea scoring sweep (marks open ideas target/stop/expired
    # against daily bars). Plumbing, not an automation — deterministic, no model,
    # no credits, and it must keep the scorecard honest even while the idea job
    # is paused.
    from services.trade_ideas import run_scoring_loop
    _spawn_background(run_scoring_loop(), "trade-idea-scoring")
    logger.info("Started trade-idea scoring sweep")

    # Initialize Supabase Storage bucket (if configured)
    if storage_service.is_available():
        logger.info("Initializing Supabase Storage...")
        if storage_service.ensure_bucket_exists():
            logger.info(f"Supabase Storage bucket '{storage_service.bucket_name}' ready")
        else:
            logger.warning("Failed to initialize Supabase Storage bucket")
    else:
        logger.info("Supabase Storage not configured - images will be stored in database")


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown"""
    global _pool_monitor_task

    # Stop pool monitor
    if _pool_monitor_task:
        _pool_monitor_task.cancel()
        try:
            await _pool_monitor_task
        except asyncio.CancelledError:
            pass
        logger.info("Stopped connection pool monitoring")

    # Stop the long-lived background loops
    if _background_tasks:
        pending = list(_background_tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        logger.info(f"Stopped {len(pending)} background loop(s)")


@app.get("/")
async def root():
    """Root endpoint"""
    return {"message": "Finch API", "status": "running"}


@app.get("/health")
async def health():
    """Health check endpoint with database pool status"""
    from core.database import get_pool_status

    pool_status = get_pool_status()

    if not pool_status.get('pooled', True):
        return {"status": "healthy", "database_pool": {"mode": "nullpool"}}

    usage_percent = (pool_status['checked_out'] / pool_status['total']) * 100 if pool_status['total'] > 0 else 0
    return {
        "status": "healthy",
        "database_pool": {
            "checked_out": pool_status['checked_out'],
            "available": pool_status['checkedin'],
            "total": pool_status['total'],
            "usage_percent": round(usage_percent, 1),
            "overflow_active": pool_status['overflow']
        }
    }


if __name__ == "__main__":
    import uvicorn
    logger.info(f"Finch API starting on {Config.API_HOST}:{Config.API_PORT}")
    logger.info(f"API Documentation: http://localhost:{Config.API_PORT}/docs")
    uvicorn.run(
        app,
        host=Config.API_HOST,
        port=Config.API_PORT,
        timeout_keep_alive=120,  # 2 minutes - long enough for SSE streams
        log_level="info"
    )
