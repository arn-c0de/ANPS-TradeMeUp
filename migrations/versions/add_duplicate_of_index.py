"""Index the article a reprint points to

Revision ID: duplicate_of_idx
Revises: news_relations
Create Date: 2027-01-02

Deleting an article makes PostgreSQL look for quality scores that name it as
their original. Without an index that read the whole table once per deleted
article. Few rows are reprints, so only those are indexed.
"""
from alembic import op

revision = 'duplicate_of_idx'
down_revision = 'news_relations'
branch_labels = None
depends_on = None

INDEX = 'idx_quality_duplicate_of'


def upgrade():
    op.execute(
        f'CREATE INDEX IF NOT EXISTS {INDEX} ON data_quality_scores (duplicate_of) '
        'WHERE duplicate_of IS NOT NULL'
    )


def downgrade():
    op.execute(f'DROP INDEX IF EXISTS {INDEX}')
