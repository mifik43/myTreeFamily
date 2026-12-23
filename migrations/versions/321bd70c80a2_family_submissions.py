"""Анкеты, предложенные правки и приватность полей."""
from alembic import op
import sqlalchemy as sa

revision = '321bd70c80a2'
down_revision = '19cbde7ad6e4'
branch_labels = None
depends_on = None


def upgrade():
    # Новые установки создают таблицы при первом запуске приложения.
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if 'card_privacy' not in tables:
        op.create_table('card_privacy',
            sa.Column('person_id', sa.Integer(), sa.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True),
            sa.Column('audiences', sa.JSON(), nullable=False))
    if 'family_submission' not in tables:
        op.create_table('family_submission',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('tree_id', sa.Integer(), sa.ForeignKey('tree.id'), nullable=False),
            sa.Column('person_id', sa.Integer(), sa.ForeignKey('person.id', ondelete='CASCADE')),
            sa.Column('author_id', sa.Integer(), sa.ForeignKey('user.id')),
            sa.Column('token_digest', sa.String(64), unique=True),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('answers', sa.JSON()),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('expires_at', sa.DateTime()),
            sa.Column('submitted_at', sa.DateTime()),
            sa.Column('resolved_at', sa.DateTime()))
        for field in ('tree_id', 'person_id'):
            op.create_index('ix_family_submission_' + field, 'family_submission', [field])


def downgrade():
    op.drop_table('family_submission')
    op.drop_table('card_privacy')
