"""Purchases and sales of the user's own portfolio

Revision ID: portfolio
Revises: entity_sentiment
Create Date: 2027-01-02
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = 'portfolio'
down_revision = 'entity_sentiment'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'portfolio_assets',
        sa.Column('symbol', sa.String(20), primary_key=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('asset_type', sa.String(30)),
        sa.Column('sector', sa.String(80)),
        sa.Column('prediction_ticker', sa.String(50)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        'portfolio_transactions',
        sa.Column('transaction_id', UUID(as_uuid=True), primary_key=True),
        sa.Column('symbol', sa.String(20), sa.ForeignKey('portfolio_assets.symbol'), nullable=False),
        sa.Column('broker', sa.String(80), nullable=False),
        sa.Column('kind', sa.String(4), nullable=False),
        sa.Column('traded_on', sa.Date, nullable=False),
        sa.Column('quantity', sa.Numeric(24, 10), nullable=False),
        sa.Column('price', sa.Numeric(24, 10), nullable=False),
        sa.Column('fee', sa.Numeric(24, 10), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False),
        sa.Column('note', sa.String(300)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('buy', 'sell')", name='ck_portfolio_kind'),
        sa.CheckConstraint('quantity > 0 AND price >= 0 AND fee >= 0', name='ck_portfolio_amounts'),
        if_not_exists=True,
    )
    op.execute('CREATE INDEX IF NOT EXISTS idx_portfolio_transactions_symbol '
               'ON portfolio_transactions (symbol, traded_on)')


def downgrade():
    op.drop_table('portfolio_transactions')
    op.drop_table('portfolio_assets')
