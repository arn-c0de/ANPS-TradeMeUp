"""Add dashboard query indexes and the tables no migration created

Revision ID: dashboard_query_idx
Revises: add_system_logs
Create Date: 2027-01-01

Covers foreign keys and timestamps that were filtered on without an index.
raw_news.fetched_at and predictions(horizon, created_at) were declared in the
models but never created by a migration.

fact_verifications and chart_overlays only came into being through create_all()
in scripts/db/init_database.py, so a plain `alembic upgrade head` lacked them.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = 'dashboard_query_idx'
down_revision = 'add_system_logs'
branch_labels = None
depends_on = None

# (index name, table, indexed expression)
INDEXES = (
    ('idx_raw_news_fetched', 'raw_news', '(fetched_at)'),
    ('idx_processed_news_time', 'processed_news', '(processing_timestamp)'),
    ('idx_impact_news', 'impact_scores', '(news_id)'),
    ('idx_impact_created', 'impact_scores', '(created_at)'),
    ('idx_surprise_news', 'surprise_scores', '(news_id)'),
    ('idx_surprise_created', 'surprise_scores', '(created_at)'),
    ('idx_fact_verification_news', 'fact_verifications', '(news_id)'),
    ('idx_fact_verification_time', 'fact_verifications', '(verified_at)'),
    ('idx_predictions_horizon', 'predictions', '(horizon, created_at)'),
    ('idx_predictions_related_news_gin', 'predictions',
     'USING gin (related_news_ids jsonb_path_ops)'),
    ('idx_simulation_created', 'trading_simulations', '(created_at)'),
    ('ix_chart_overlays_symbol', 'chart_overlays', '(symbol)'),
    ('idx_symbol_timeframe', 'chart_overlays', '(symbol, timeframe)'),
)


def upgrade():
    # Databases set up through init_database.py already have both tables
    op.create_table(
        'fact_verifications',
        sa.Column('verification_id', UUID(as_uuid=True), primary_key=True),
        sa.Column('news_id', UUID(as_uuid=True), sa.ForeignKey('raw_news.news_id'),
                  nullable=False),
        sa.Column('claims_verified', JSONB, nullable=False),
        sa.Column('contradictions_found', sa.Integer()),
        sa.Column('contradiction_details', JSONB),
        sa.Column('credibility_score', sa.Float(), nullable=False),
        sa.Column('verification_method', sa.String(50)),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('verification_notes', sa.String(1000)),
        if_not_exists=True,
    )
    op.create_table(
        'chart_overlays',
        sa.Column('overlay_id', UUID(as_uuid=True), primary_key=True),
        sa.Column('symbol', sa.String(20), nullable=False),
        sa.Column('timeframe', sa.String(20), nullable=False),
        sa.Column('group', sa.String(20), nullable=False),
        sa.Column('price', sa.Float(), nullable=False),
        sa.Column('name', sa.String(100)),
        sa.Column('color', sa.String(20), nullable=False),
        sa.Column('visible', sa.Boolean()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )

    for name, table, expression in INDEXES:
        op.execute(f'CREATE INDEX IF NOT EXISTS {name} ON {table} {expression}')


def downgrade():
    # The tables stay: they may predate this revision and hold data
    for name, _table, _expression in INDEXES:
        op.execute(f'DROP INDEX IF EXISTS {name}')
