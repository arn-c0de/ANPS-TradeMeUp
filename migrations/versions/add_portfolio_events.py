"""Dividends and stock splits in the portfolio

Revision ID: portfolio_events
Revises: portfolio
Create Date: 2027-01-02
"""
from alembic import op

revision = 'portfolio_events'
down_revision = 'portfolio'
branch_labels = None
depends_on = None


def _allow(kinds):
    op.execute('ALTER TABLE portfolio_transactions DROP CONSTRAINT IF EXISTS ck_portfolio_kind')
    op.execute(f'ALTER TABLE portfolio_transactions ADD CONSTRAINT ck_portfolio_kind CHECK (kind IN ({kinds}))')


def upgrade():
    op.execute('ALTER TABLE portfolio_transactions ALTER COLUMN kind TYPE varchar(10)')
    _allow("'buy', 'sell', 'dividend', 'split'")


def downgrade():
    # The old schema cannot represent them
    op.execute("DELETE FROM portfolio_transactions WHERE kind IN ('dividend', 'split')")
    _allow("'buy', 'sell'")
    op.execute('ALTER TABLE portfolio_transactions ALTER COLUMN kind TYPE varchar(4)')
