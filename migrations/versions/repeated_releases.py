"""Allow several articles with the same text

Revision ID: repeated_releases
Revises: duplicate_of_idx
Create Date: 2027-01-02

Regular releases, such as the statements of the Federal Reserve, repeat their
headline, and some feeds deliver nothing else. The unique constraint let only the
first one in. Copies within a few days are recognised by the ingestion and the
quality check. The index idx_raw_news_hash remains.
"""
from alembic import op

revision = 'repeated_releases'
down_revision = 'duplicate_of_idx'
branch_labels = None
depends_on = None

CONSTRAINT = 'raw_news_content_hash_key'


def upgrade():
    op.execute(f'ALTER TABLE raw_news DROP CONSTRAINT IF EXISTS {CONSTRAINT}')


def downgrade():
    # The oldest article keeps a shared hash
    op.execute(
        'UPDATE raw_news SET content_hash = NULL WHERE news_id IN ('
        'SELECT news_id FROM (SELECT news_id, row_number() OVER ('
        'PARTITION BY content_hash ORDER BY fetched_at, news_id) AS position '
        'FROM raw_news WHERE content_hash IS NOT NULL) AS ranked WHERE position > 1)'
    )
    op.create_unique_constraint(CONSTRAINT, 'raw_news', ['content_hash'])
