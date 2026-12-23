"""Энциклопедия, избранное и журнал действий."""
from alembic import op
import sqlalchemy as sa

revision = '19cbde7ad6e4'
down_revision = 'f8a742bc1e10'
branch_labels = None
depends_on = None


def upgrade():
    # При обычном запуске приложения отсутствующие таблицы создаёт db.create_all().
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if 'article' not in existing:
        op.create_table('article',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('editor_id', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(length=200), nullable=False),
            sa.Column('category', sa.String(length=30), nullable=False),
            sa.Column('body', sa.Text(), nullable=False),
            sa.Column('source', sa.String(length=500), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['editor_id'], ['user.id'], ),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index(op.f('ix_article_tree_id'), 'article', ['tree_id'], unique=False)
    if 'article_people' not in existing:
        op.create_table('article_people',
            sa.Column('article_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['article_id'], ['article.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('article_id', 'person_id')
        )
    if 'favorite' not in existing:
        op.create_table('favorite',
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('user_id', 'tree_id', 'person_id')
        )
    if 'activity' not in existing:
        op.create_table('activity',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=True),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=True),
            sa.Column('kind', sa.String(length=24), nullable=False),
            sa.Column('action', sa.String(length=250), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='SET NULL'),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_activity_tree_id_id', 'activity', ['tree_id', 'id'], unique=False)
        op.create_index('ix_activity_user_id_id', 'activity', ['user_id', 'id'], unique=False)


def downgrade():
    op.drop_table('activity')
    op.drop_table('favorite')
    op.drop_table('article_people')
    op.drop_table('article')
