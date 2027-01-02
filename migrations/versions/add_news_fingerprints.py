"""Remember every fetched article, also after it was deleted

Revision ID: news_fingerprints
Revises: horizon_outcomes
Create Date: 2027-01-01

Hashes title and text instead of the text alone, and recalculates the stored
hashes accordingly.
"""
import hashlib
import unicodedata

import sqlalchemy as sa
from alembic import op

revision = 'news_fingerprints'
down_revision = 'horizon_outcomes'
branch_labels = None
depends_on = None

BATCH_SIZE = 500


# Copied from src/utils/news_identity.py: a migration must not change with the code
def _normalize(text):
    return ' '.join(unicodedata.normalize('NFKC', text or '').casefold().split())


def _sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _rehash(content_hash, remember):
    """Store content_hash(row) for all articles; the oldest keeps a shared hash."""
    db = op.get_bind()
    rows = db.execute(sa.text(
        'SELECT news_id FROM raw_news ORDER BY fetched_at, news_id'
    )).scalars().all()
    # The new hashes must not collide with old ones that are still to be replaced
    db.execute(sa.text('UPDATE raw_news SET content_hash = NULL'))
    taken = set()
    for start in range(0, len(rows), BATCH_SIZE):
        articles = db.execute(sa.text(
            'SELECT news_id, title, full_text, url, fetched_at FROM raw_news '
            'WHERE news_id = ANY(:ids) ORDER BY fetched_at, news_id'
        ), {'ids': rows[start:start + BATCH_SIZE]}).all()
        hashes, fingerprints = [], []
        for article in articles:
            value = content_hash(article)
            fingerprints.append({
                'content': value, 'url': _sha256(article.url), 'seen': article.fetched_at,
            })
            if value not in taken:
                taken.add(value)
                hashes.append({'id': article.news_id, 'content': value})
        if hashes:
            db.execute(sa.text(
                'UPDATE raw_news SET content_hash = :content WHERE news_id = :id'
            ), hashes)
        if remember:
            db.execute(sa.text(
                'INSERT INTO news_fingerprints (content_hash, url_hash, first_seen_at) '
                'VALUES (:content, :url, :seen) ON CONFLICT DO NOTHING'
            ), fingerprints)


def upgrade():
    op.create_table(
        'news_fingerprints',
        sa.Column('content_hash', sa.String(64), primary_key=True),
        sa.Column('url_hash', sa.String(64), primary_key=True),
        sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.execute('CREATE INDEX IF NOT EXISTS idx_news_fingerprints_url '
               'ON news_fingerprints (url_hash)')
    _rehash(lambda a: _sha256(f'{_normalize(a.title)}\n{_normalize(a.full_text)}'), remember=True)


def downgrade():
    _rehash(lambda a: _sha256(a.full_text), remember=False)
    op.drop_table('news_fingerprints')
