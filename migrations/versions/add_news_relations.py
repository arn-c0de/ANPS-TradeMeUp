"""Relations between companies and topics named in the news

Revision ID: news_relations
Revises: portfolio_cash
Create Date: 2027-01-02
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = 'news_relations'
down_revision = 'portfolio_cash'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'news_relations',
        sa.Column('relation_id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('news_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('raw_news.news_id'), nullable=False),
        sa.Column('entity_from', sa.String(50), sa.ForeignKey('entities.entity_id'), nullable=False),
        sa.Column('entity_to', sa.String(50), sa.ForeignKey('entities.entity_id'), nullable=False),
        sa.Column('relation_type', sa.String(30), nullable=False),
        sa.Column('effect', sa.Float()),
        sa.Column('confidence', sa.Float()),
        sa.Column('mechanism', sa.String(300)),
        sa.Column('evidence', sa.String(300)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('news_id', 'entity_from', 'entity_to', 'relation_type',
                            name='uq_news_relation'),
        if_not_exists=True,
    )
    op.create_index('idx_news_relations_created', 'news_relations', ['created_at'], if_not_exists=True)
    op.create_table(
        'news_topics',
        sa.Column('news_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('raw_news.news_id'), primary_key=True),
        sa.Column('topic', sa.String(30), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )


def downgrade():
    op.drop_table('news_topics')
    op.drop_table('news_relations')
