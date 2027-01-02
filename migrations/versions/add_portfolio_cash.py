"""Cash at the user's brokers

Revision ID: portfolio_cash
Revises: portfolio_events
Create Date: 2027-01-02
"""
import sqlalchemy as sa
from alembic import op

revision = 'portfolio_cash'
down_revision = 'portfolio_events'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'portfolio_cash',
        sa.Column('broker', sa.String(80), primary_key=True),
        sa.Column('currency', sa.String(3), primary_key=True),
        sa.Column('amount', sa.Numeric(24, 10), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )


def downgrade():
    op.drop_table('portfolio_cash')
