"""
Credits management service

Handles credit tracking, deduction, and transaction logging.
Uses actual token usage from LLM calls with 20% premium on costs.
"""
from typing import Dict, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from models.user import UserAccount, CreditTransaction
from utils.logger import get_logger
import uuid

logger = get_logger(__name__)


# Pricing per million tokens (from llm_handler.py)
# Format: {model_prefix: {"input": price, "output": price, "cache_read": price, "cache_write": price}}
MODEL_PRICING = {
    # Claude 5 models. Both were previously absent and fell through to the
    # $3/$15 default at the bottom of _get_model_pricing — Fable undercharged
    # 3.3x (Finch ate the difference) and Haiku overcharged 3x. Both are
    # user-selectable in the chat model picker, so both were live.
    "claude-fable-5":    {"input": 10.0, "output": 50.0, "cache_read": 1.00, "cache_write": 12.50},
    # Haiku 5.5 (Oct 2026) — ~30x cheaper than Sonnet. Must precede claude-haiku-4-5
    # here too (substring scan), though neither is a substring of the other.
    # Opus 5.5 / Sonnet 5.5 (Oct 2026). Without these, Opus 5.5 would fall
    # through to the $3/$15 default.
    "claude-opus-5-5":   {"input": 4.0, "output": 20.0, "cache_read": 0.20, "cache_write": 5.00},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.20, "cache_write": 2.50},
    "claude-haiku-5-5":  {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "claude-haiku-4-5":  {"input": 1.0, "output": 5.0, "cache_read": 0.10, "cache_write": 1.25},
    # Claude 4 models
    "claude-opus-4-8":   {"input": 5.0, "output": 25.0, "cache_read": 0.50, "cache_write": 6.25},
    "claude-sonnet-4-6": {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75},
    "claude-opus-4-6":   {"input": 15.0, "output": 75.0, "cache_read": 1.50, "cache_write": 18.75},
    "claude-sonnet-4-5": {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75},
    "claude-opus-4-5": {"input": 15.0, "output": 75.0, "cache_read": 1.50, "cache_write": 18.75},
    "claude-sonnet-4": {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75},
    "claude-opus-4": {"input": 15.0, "output": 75.0, "cache_read": 1.50, "cache_write": 18.75},
    # Claude 3.5 models
    "claude-3-5-sonnet": {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75},
    "claude-3-5-haiku": {"input": 0.80, "output": 4.0, "cache_read": 0.08, "cache_write": 1.0},
    "claude-3-opus": {"input": 15.0, "output": 75.0, "cache_read": 1.50, "cache_write": 18.75},
    # OpenAI models
    "gpt-4o": {"input": 2.50, "output": 10.0, "cache_read": 1.25, "cache_write": 2.50},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60, "cache_read": 0.075, "cache_write": 0.15},
    "o1": {"input": 15.0, "output": 60.0, "cache_read": 7.50, "cache_write": 15.0},
    "o3-mini": {"input": 1.10, "output": 4.40, "cache_read": 0.55, "cache_write": 1.10},
    "gpt-5": {"input": 2.0, "output": 8.0, "cache_read": 1.0, "cache_write": 2.0},
    # OpenAI Decisions API (gpt-6-luna): $0.10/Mtok in, no output/cache charge.
    "gpt-6-luna": {"input": 0.10, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0},
    # Gemini models
    "gemini-4-neon": {"input": 1.25, "output": 10.0, "cache_read": 0.125, "cache_write": 0.0},
    "gemini-2.0": {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0},  # Free tier
    "gemini-2.5": {"input": 1.25, "output": 5.0, "cache_read": 0.125, "cache_write": 1.5625},
    # Flash keys MUST precede "gemini-3" — _get_model_pricing is a substring scan
    # in insertion order, so "gemini-3" would otherwise swallow "gemini-3.6-flash"
    # and bill Flash at Pro rates (3.3x over). Only confirmed rates are listed;
    # other Flash/-lite variants still fall through to the Pro entry above.
    "gemini-3.7-flash": {"input": 0.75, "output": 3.75, "cache_read": 0.075, "cache_write": 0.0},
    "gemini-3.6-flash": {"input": 0.75, "output": 3.75, "cache_read": 0.075, "cache_write": 0.0},
    "gemini-3": {"input": 2.5, "output": 10.0, "cache_read": 0.25, "cache_write": 3.125},
    # Z.ai / Zhipu GLM (matches pricing in core.model_registry; estimated)
    "glm-": {"input": 0.60, "output": 2.20, "cache_read": 0.11, "cache_write": 0.0},
}

# Credits conversion: 100 credits = $1 USD (1 credit = 1 cent)
CREDITS_PER_DOLLAR = 100

# Premium multiplier (25% markup over raw API cost)
PREMIUM_MULTIPLIER = 1.25

DEFAULT_NEW_USER_CREDITS = 1_000

# Daily refresh: credits accrued per day (computed on-the-fly, no cron needed)
DAILY_REFRESH = {
    "free":  100,
    "pro":   100,
    "max":   100,
    "admin": 0,
}

# Max credits a plan can accumulate to via refresh (cap)
MAX_CREDIT_CAP = {
    "free":  1_000,
    "pro":   2_500,
    "max":   5_000,
    "admin": None,
}



def _get_model_pricing(model: str) -> Dict[str, float]:
    """Get pricing for a model by matching prefix."""
    model_lower = model.lower()
    for prefix, pricing in MODEL_PRICING.items():
        if prefix in model_lower:
            return pricing
    # Default fallback pricing (Claude Sonnet 4.5)
    return {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75}


def calculate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0
) -> float:
    """
    Calculate the cost in USD for an LLM call based on token usage.
    
    Args:
        model: Model name (e.g., "claude-sonnet-4-5", "gpt-4o")
        prompt_tokens: Total prompt tokens
        completion_tokens: Completion tokens
        cache_read_tokens: Tokens read from cache (cheaper)
        cache_creation_tokens: Tokens written to cache (more expensive)
    
    Returns:
        Cost in USD
    """
    pricing = _get_model_pricing(model)

    # prompt_tokens (litellm) is the TOTAL input = cache_read + cache_creation + new_input.
    # Subtract BOTH cache buckets so each token is billed exactly once: new input at the
    # input rate, cache reads at the read rate, cache writes at the write rate. Subtracting
    # only cache_read here double-charges cache_creation (input rate + write rate).
    uncached_input = max(0, prompt_tokens - cache_read_tokens - cache_creation_tokens)

    # Calculate costs (pricing is per million tokens)
    input_cost = (uncached_input / 1_000_000) * pricing["input"]
    cache_read_cost = (cache_read_tokens / 1_000_000) * pricing["cache_read"]
    cache_write_cost = (cache_creation_tokens / 1_000_000) * pricing["cache_write"]
    output_cost = (completion_tokens / 1_000_000) * pricing["output"]
    
    total_cost = input_cost + cache_read_cost + cache_write_cost + output_cost
    
    return total_cost


def usd_to_credits(usd_cost: float) -> int:
    """
    Convert USD cost to credits, applying the premium markup.

    Args:
        usd_cost: Cost in USD

    Returns:
        Credits to deduct (rounded up to nearest integer)
    """
    cost_with_premium = usd_cost * PREMIUM_MULTIPLIER

    # Convert to credits (100 credits = $1)
    credits = cost_with_premium * CREDITS_PER_DOLLAR
    
    # Round up to ensure we don't undercharge
    import math
    return math.ceil(credits)


def calculate_credits_for_llm_call(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0
) -> int:
    """
    Calculate credits to deduct for an LLM call (includes 20% premium).
    
    Args:
        model: Model name
        prompt_tokens: Total prompt tokens
        completion_tokens: Completion tokens
        cache_read_tokens: Tokens read from cache
        cache_creation_tokens: Tokens written to cache
    
    Returns:
        Credits to deduct
    """
    usd_cost = calculate_cost_usd(
        model,
        prompt_tokens,
        completion_tokens,
        cache_read_tokens,
        cache_creation_tokens
    )
    
    return usd_to_credits(usd_cost)


class CreditsService:
    """Service for managing user credits"""

    @staticmethod
    async def _ensure_account(db: AsyncSession, user_id: str) -> None:
        """
        Make sure a user_accounts row exists for this user before a credit write.

        Rows are normally created by the on_auth_user_created trigger, but this is
        a belt-and-suspenders guard so credit writes can never silently no-op for a
        user who has no row yet (e.g. trigger not installed locally, or a paid user
        who never connected a broker). Idempotent: INSERT ... ON CONFLICT DO NOTHING.
        """
        stmt = (
            pg_insert(UserAccount)
            .values(
                user_id=user_id,
                plan="free",
                credits=DEFAULT_NEW_USER_CREDITS,
                total_credits_used=0,
            )
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
        await db.execute(stmt)

    @staticmethod
    async def _apply_refresh(db: AsyncSession, user: UserAccount) -> int:
        """
        Compute and persist accrued daily refresh credits on-the-fly.
        Returns the updated balance.
        """
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)

        def _days_since_refresh(u: UserAccount) -> float:
            last = u.last_credit_refresh or u.created_at
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            return (now - last).total_seconds() / 86400

        # Cheap pre-check on the caller's already-loaded row. A refresh is due
        # less than once a day, but this runs on every balance check, so avoid
        # taking a row lock on the overwhelmingly common no-op path.
        if _days_since_refresh(user) < 1:
            return user.credits

        # A refresh looks due. Re-read under a row lock before the
        # read-modify-write below: this method writes an absolute
        # `credits = <value computed in Python>` (unlike deduct_credits(), which
        # deducts relatively in SQL), so a deduction committing between the
        # caller's unlocked SELECT and this UPDATE would be overwritten --
        # silently refunding the user. The lock also makes the refresh
        # single-shot under concurrency: the second waiter re-reads the bumped
        # last_credit_refresh and finds nothing due.
        locked = (
            await db.execute(
                select(UserAccount)
                .where(UserAccount.user_id == user.user_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if locked is None:
            return user.credits
        user = locked

        elapsed_days = _days_since_refresh(user)
        if elapsed_days < 1:
            return user.credits

        full_days = int(elapsed_days)
        plan = user.plan or "free"
        daily = DAILY_REFRESH.get(plan, DAILY_REFRESH["free"])
        cap = MAX_CREDIT_CAP.get(plan)

        accrued = full_days * daily
        if accrued <= 0:
            return user.credits

        # The cap bounds how much the FREE daily refresh adds, never the balance itself.
        # A user above the cap from a top-up, purchase, or admin grant keeps every credit —
        # refresh just adds nothing until they spend back down below the cap. (Clamping the
        # balance here would silently destroy purchased credits, which is the bug that ate
        # ~19k credits from this account in a single refresh.)
        if cap is not None:
            headroom = max(0, cap - user.credits)
            actual_added = min(accrued, headroom)
        else:
            actual_added = accrued

        if actual_added <= 0:
            return user.credits

        new_balance = user.credits + actual_added
        await db.execute(
            update(UserAccount)
            .where(UserAccount.user_id == user.user_id)
            .values(
                credits=new_balance,
                last_credit_refresh=now,
            )
        )

        transaction = CreditTransaction(
            id=uuid.uuid4(),
            user_id=user.user_id,
            amount=actual_added,
            balance_after=new_balance,
            transaction_type="daily_refresh",
            description=f"Daily refresh ({full_days}d × {daily} credits)",
            transaction_metadata={"days": full_days, "daily_rate": daily, "plan": plan}
        )
        db.add(transaction)
        await db.flush()

        logger.info(f"Refreshed {actual_added} credits for user {user.user_id} ({full_days} days × {daily}/day)")
        return new_balance

    @staticmethod
    async def get_user_credits(db: AsyncSession, user_id: str) -> Optional[int]:
        result = await db.execute(
            select(UserAccount).where(UserAccount.user_id == user_id)
        )
        user = result.scalar_one_or_none()
        if user is None:
            return None
        return await CreditsService._apply_refresh(db, user)
    
    @staticmethod
    async def check_sufficient_credits(
        db: AsyncSession,
        user_id: str,
        required_credits: int
    ) -> bool:
        """
        Check if user has sufficient credits.
        
        Args:
            db: Database session
            user_id: User ID
            required_credits: Credits needed
        
        Returns:
            True if user has enough credits, False otherwise
        """
        current_credits = await CreditsService.get_user_credits(db, user_id)
        if current_credits is None:
            return False
        return current_credits >= required_credits
    
    @staticmethod
    async def deduct_credits(
        db: AsyncSession,
        user_id: str,
        credits: int,
        transaction_type: str,
        description: str,
        chat_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        metadata: Optional[Dict] = None
    ) -> bool:
        """
        Deduct credits from user balance and log transaction.
        
        If user doesn't have enough credits, deducts whatever they have (down to 0).
        This ensures users pay for what they used, even if they can't afford the full amount.
        
        Args:
            db: Database session
            user_id: User ID
            credits: Amount to deduct (full cost)
            transaction_type: Type of transaction (e.g., 'llm_call', 'tool_call')
            description: Human-readable description
            chat_id: Optional chat ID
            tool_name: Optional tool name
            metadata: Optional metadata (model, tokens, etc.)
        
        Returns:
            True if successful (deducted at least some credits), False if user not found
        """
        from sqlalchemy import case

        await CreditsService._ensure_account(db, user_id)

        # Atomic deduct: clamp to available balance to prevent negative credits
        # and avoid race conditions from concurrent chat turns
        actual_deduction_expr = case(
            (UserAccount.credits >= credits, credits),
            else_=UserAccount.credits,
        )
        result = await db.execute(
            update(UserAccount)
            .where(UserAccount.user_id == user_id)
            .values(
                credits=UserAccount.credits - actual_deduction_expr,
                total_credits_used=UserAccount.total_credits_used + actual_deduction_expr,
            )
            .returning(
                UserAccount.credits,
                actual_deduction_expr.label("deducted"),
            )
        )
        row = result.first()

        if row is None:
            logger.warning(f"User {user_id} not found for credit deduction")
            return False

        new_balance, actual_deduction = row[0], row[1]

        if actual_deduction < credits:
            logger.warning(
                f"Partial deduction for user {user_id}: "
                f"needs {credits}, has {actual_deduction + new_balance}, deducting {actual_deduction} (balance → {new_balance})"
            )

        transaction_desc = description
        if actual_deduction < credits:
            transaction_desc = f"{description} (partial: {actual_deduction}/{credits} credits)"

        transaction = CreditTransaction(
            id=uuid.uuid4(),
            user_id=user_id,
            amount=-actual_deduction,
            balance_after=new_balance,
            transaction_type=transaction_type,
            description=transaction_desc,
            chat_id=chat_id,
            tool_name=tool_name,
            transaction_metadata=metadata
        )
        db.add(transaction)
        await db.flush()

        logger.info(
            f"Deducted {actual_deduction} credits from user {user_id}: "
            f"{new_balance + actual_deduction} → {new_balance} ({description})"
        )

        return True
    
    @staticmethod
    async def add_credits(
        db: AsyncSession,
        user_id: str,
        credits: int,
        transaction_type: str = "admin_adjustment",
        description: str = "Credits added",
        metadata: Optional[dict] = None,
    ) -> bool:
        """
        Add credits to user balance and log transaction.
        
        Args:
            db: Database session
            user_id: User ID
            credits: Amount to add
            transaction_type: Type of transaction
            description: Human-readable description
        
        Returns:
            True if successful, False if user not found
        """
        await CreditsService._ensure_account(db, user_id)

        result = await db.execute(
            update(UserAccount)
            .where(UserAccount.user_id == user_id)
            .values(credits=UserAccount.credits + credits)
            .returning(UserAccount.credits)
        )
        row = result.first()

        if row is None:
            logger.warning(f"User {user_id} not found for credit addition")
            return False

        new_balance = row[0]

        transaction = CreditTransaction(
            id=uuid.uuid4(),
            user_id=user_id,
            amount=credits,
            balance_after=new_balance,
            transaction_type=transaction_type,
            description=description,
            transaction_metadata=metadata
        )
        db.add(transaction)

        logger.info(
            f"Added {credits} credits to user {user_id}: "
            f"{new_balance - credits} → {new_balance} ({description})"
        )
        
        return True
    
    @staticmethod
    async def get_stripe_customer_id(db: AsyncSession, user_id: str) -> Optional[str]:
        result = await db.execute(
            select(UserAccount.stripe_customer_id).where(UserAccount.user_id == user_id)
        )
        row = result.first()
        return row[0] if row else None

    @staticmethod
    async def set_stripe_customer_id(db: AsyncSession, user_id: str, customer_id: str) -> bool:
        await CreditsService._ensure_account(db, user_id)
        result = await db.execute(
            update(UserAccount)
            .where(UserAccount.user_id == user_id)
            .values(stripe_customer_id=customer_id)
        )
        return result.rowcount > 0

    @staticmethod
    async def get_user_id_by_stripe_customer(db: AsyncSession, customer_id: str) -> Optional[str]:
        result = await db.execute(
            select(UserAccount.user_id).where(UserAccount.stripe_customer_id == customer_id)
        )
        row = result.first()
        return row[0] if row else None

    @staticmethod
    async def set_subscription_info(
        db: AsyncSession, user_id: str, **kwargs
    ) -> bool:
        allowed = {"stripe_subscription_id", "subscription_status", "cancel_at_period_end", "current_period_end", "subscription_provider"}
        values = {k: v for k, v in kwargs.items() if k in allowed}
        if not values:
            return False
        await CreditsService._ensure_account(db, user_id)
        result = await db.execute(
            update(UserAccount)
            .where(UserAccount.user_id == user_id)
            .values(**values)
        )
        return result.rowcount > 0

    @staticmethod
    async def clear_subscription_info(db: AsyncSession, user_id: str) -> bool:
        result = await db.execute(
            update(UserAccount)
            .where(UserAccount.user_id == user_id)
            .values(
                stripe_subscription_id=None,
                subscription_status=None,
                cancel_at_period_end=False,
                current_period_end=None,
                subscription_provider=None,
            )
        )
        return result.rowcount > 0

    @staticmethod
    async def get_user_plan(db: AsyncSession, user_id: str) -> str:
        """Return the user's plan string (free/pro/admin), defaulting to 'free'."""
        result = await db.execute(
            select(UserAccount.plan).where(UserAccount.user_id == user_id)
        )
        row = result.first()
        return row[0] if row else "free"

    @staticmethod
    async def set_user_plan(db: AsyncSession, user_id: str, plan: str) -> bool:
        """Set a user's plan. Returns False if user not found."""
        from sqlalchemy import update
        await CreditsService._ensure_account(db, user_id)
        result = await db.execute(
            update(UserAccount)
            .where(UserAccount.user_id == user_id)
            .values(plan=plan)
        )
        return result.rowcount > 0

    @staticmethod
    async def get_transaction_history(
        db: AsyncSession,
        user_id: str,
        limit: int = 50
    ) -> list:
        """
        Get credit transaction history for a user.
        
        Args:
            db: Database session
            user_id: User ID
            limit: Maximum number of transactions to return
        
        Returns:
            List of transactions (most recent first)
        """
        result = await db.execute(
            select(CreditTransaction)
            .where(CreditTransaction.user_id == user_id)
            .order_by(CreditTransaction.created_at.desc())
            .limit(limit)
        )
        transactions = result.scalars().all()
        
        return [
            {
                "id": str(t.id),
                "amount": t.amount,
                "balance_after": t.balance_after,
                "transaction_type": t.transaction_type,
                "description": t.description,
                "chat_id": t.chat_id,
                "tool_name": t.tool_name,
                "metadata": t.transaction_metadata,
                "created_at": t.created_at.isoformat() if t.created_at else None
            }
            for t in transactions
        ]
