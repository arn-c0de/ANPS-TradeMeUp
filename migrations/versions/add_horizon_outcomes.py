"""Store the return at the end of each prediction's horizon

Revision ID: horizon_outcomes
Revises: dashboard_query_idx
Create Date: 2027-01-01

The columns stay empty until the pipeline or
scripts/backfill_prediction_performance.py fills them.
"""
from alembic import op

revision = 'horizon_outcomes'
down_revision = 'dashboard_query_idx'
branch_labels = None
depends_on = None

COLUMNS = (
    ('horizon_return', 'double precision'),
    ('horizon_correct', 'boolean'),
    ('horizon_resolved_at', 'timestamp with time zone'),
)
INDEX = 'idx_outcomes_horizon_resolved'


def upgrade():
    for name, sql_type in COLUMNS:
        op.execute(f'ALTER TABLE prediction_outcomes ADD COLUMN IF NOT EXISTS {name} {sql_type}')
    op.execute(f'CREATE INDEX IF NOT EXISTS {INDEX} ON prediction_outcomes (horizon_resolved_at)')


def downgrade():
    op.execute(f'DROP INDEX IF EXISTS {INDEX}')
    for name, _sql_type in COLUMNS:
        op.execute(f'ALTER TABLE prediction_outcomes DROP COLUMN IF EXISTS {name}')
