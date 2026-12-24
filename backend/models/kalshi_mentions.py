"""
Kalshi Mentions Tracker ORM model (Engine 3).

Logs pre-event non-sports Mentions NO picks per user, records pre-close
Closing Line Value (CLV) snapshots to detect alpha decay live, and auto-settles
realized P&L net of Kalshi's quadratic taker fees when contracts resolve.
"""
from sqlalchemy import Column, DateTime, Float, Integer, String, Text, func

from core.database import Base


class KalshiMentionPick(Base):
    __tablename__ = "kalshi_mention_picks"

    id = Column(String, primary_key=True)  # uuid4 hex[:12]
    user_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Market identifiers
    ticker = Column(String, nullable=False, index=True)
    event_ticker = Column(String, nullable=False, index=True)
    series = Column(String, nullable=False, index=True)
    bucket = Column(String, nullable=False, server_default="Other Speeches & Events")
    title = Column(Text, nullable=False)
    word_label = Column(String, nullable=False)
    side = Column(String, nullable=False, server_default="no")  # always "no" for M1

    # Entry snapshot (true NO ask at entry)
    entry_no_ask_cents = Column(Integer, nullable=False)
    entry_yes_bid_cents = Column(Integer, nullable=False)
    entry_spread_cents = Column(Integer, nullable=False, server_default="0")
    model_no_prob = Column(Float, nullable=False)
    expected_net_roi_pct = Column(Float, nullable=False)
    fee_cents = Column(Float, nullable=False, server_default="0")
    contracts = Column(Integer, nullable=False, server_default="100")
    risk_dollars = Column(Float, nullable=False)
    event_close_time = Column(DateTime(timezone=True), nullable=True)

    # Live pre-close CLV tracking (positive clv_cents => NO price moved up / YES drifted down as expected)
    clv_snapshot_no_cents = Column(Float, nullable=True)
    clv_snapshot_at = Column(DateTime(timezone=True), nullable=True)
    clv_cents = Column(Float, nullable=True)

    # Settlement lifecycle: open | settled | cancelled
    status = Column(String, nullable=False, server_default="open", index=True)
    result = Column(String, nullable=True)  # yes | no | void
    realized_pnl_dollars = Column(Float, nullable=True)
    realized_roi_pct = Column(Float, nullable=True)
    settled_at = Column(DateTime(timezone=True), nullable=True)
    notes = Column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<KalshiMentionPick({self.ticker} {self.side}@{self.entry_no_ask_cents}c status={self.status})>"
