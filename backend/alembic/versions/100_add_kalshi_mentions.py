"""add kalshi_mention_picks table for Engine 3 Kalshi Mentions Tracker & CLV decay monitor

Revision ID: 100
Revises: 099
Create Date: 2026-12-24
"""
from alembic import op
import sqlalchemy as sa

revision = "100"
down_revision = "099"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "kalshi_mention_picks",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("ticker", sa.String(), nullable=False),
        sa.Column("event_ticker", sa.String(), nullable=False),
        sa.Column("series", sa.String(), nullable=False),
        sa.Column("bucket", sa.String(), nullable=False, server_default="Other Speeches & Events"),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("word_label", sa.String(), nullable=False),
        sa.Column("side", sa.String(), nullable=False, server_default="no"),
        sa.Column("entry_no_ask_cents", sa.Integer(), nullable=False),
        sa.Column("entry_yes_bid_cents", sa.Integer(), nullable=False),
        sa.Column("entry_spread_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("model_no_prob", sa.Float(), nullable=False),
        sa.Column("expected_net_roi_pct", sa.Float(), nullable=False),
        sa.Column("fee_cents", sa.Float(), nullable=False, server_default="0"),
        sa.Column("contracts", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("risk_dollars", sa.Float(), nullable=False),
        sa.Column("event_close_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("clv_snapshot_no_cents", sa.Float(), nullable=True),
        sa.Column("clv_snapshot_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("clv_cents", sa.Float(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),
        sa.Column("result", sa.String(), nullable=True),
        sa.Column("realized_pnl_dollars", sa.Float(), nullable=True),
        sa.Column("realized_roi_pct", sa.Float(), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_kalshi_mention_picks_user_id", "kalshi_mention_picks", ["user_id"])
    op.create_index("ix_kalshi_mention_picks_ticker", "kalshi_mention_picks", ["ticker"])
    op.create_index("ix_kalshi_mention_picks_event_ticker", "kalshi_mention_picks", ["event_ticker"])
    op.create_index("ix_kalshi_mention_picks_series", "kalshi_mention_picks", ["series"])
    op.create_index("ix_kalshi_mention_picks_status", "kalshi_mention_picks", ["status"])


def downgrade():
    op.drop_index("ix_kalshi_mention_picks_status", table_name="kalshi_mention_picks")
    op.drop_index("ix_kalshi_mention_picks_series", table_name="kalshi_mention_picks")
    op.drop_index("ix_kalshi_mention_picks_event_ticker", table_name="kalshi_mention_picks")
    op.drop_index("ix_kalshi_mention_picks_ticker", table_name="kalshi_mention_picks")
    op.drop_index("ix_kalshi_mention_picks_user_id", table_name="kalshi_mention_picks")
    op.drop_table("kalshi_mention_picks")
