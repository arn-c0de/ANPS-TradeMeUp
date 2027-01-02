"""Store the effect of an article on each entity it names

Revision ID: entity_sentiment
Revises: news_fingerprints
Create Date: 2027-01-02

The column stays empty for existing mappings. Their predictions keep using the
sentiment of the whole article.
"""
from alembic import op

revision = 'entity_sentiment'
down_revision = 'news_fingerprints'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('ALTER TABLE news_entity_mapping ADD COLUMN IF NOT EXISTS sentiment double precision')


def downgrade():
    op.execute('ALTER TABLE news_entity_mapping DROP COLUMN IF EXISTS sentiment')
