"""Уведомления, галерея и летопись."""
from alembic import op
import sqlalchemy as sa

revision = 'd40f27ba4501'
down_revision = 'c316e57d7a11'
branch_labels = None
depends_on = None


def upgrade():
    # При обычном запуске приложения отсутствующие таблицы создаёт db.create_all().
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if 'photo_info' not in existing:
        op.create_table('photo_info',
            sa.Column('photo_id', sa.Integer(), nullable=False),
            sa.Column('caption', sa.String(length=300), nullable=True),
            sa.Column('place', sa.String(length=200), nullable=True),
            sa.Column('year', sa.Integer(), nullable=True),
            sa.ForeignKeyConstraint(['photo_id'], ['photo.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('photo_id')
        )
    if 'photo_tag' not in existing:
        op.create_table('photo_tag',
            sa.Column('photo_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.Column('x', sa.Float(), nullable=True),
            sa.Column('y', sa.Float(), nullable=True),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['photo_id'], ['photo.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('photo_id', 'person_id')
        )
    if 'story' not in existing:
        op.create_table('story',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(length=200), nullable=False),
            sa.Column('body', sa.Text(), nullable=False),
            sa.Column('place', sa.String(length=200), nullable=True),
            sa.Column('year', sa.Integer(), nullable=False),
            sa.Column('month', sa.Integer(), nullable=True),
            sa.Column('day', sa.Integer(), nullable=True),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index(op.f('ix_story_tree_id'), 'story', ['tree_id'], unique=False)
    if 'story_people' not in existing:
        op.create_table('story_people',
            sa.Column('story_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['story_id'], ['story.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('story_id', 'person_id')
        )
    if 'notice' not in existing:
        op.create_table('notice',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=True),
            sa.Column('photo_id', sa.Integer(), nullable=True),
            sa.Column('story_id', sa.Integer(), nullable=True),
            sa.Column('kind', sa.String(length=20), nullable=False),
            sa.Column('subject', sa.String(length=150), nullable=False),
            sa.Column('body', sa.Text(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('read_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['photo_id'], ['photo.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['story_id'], ['story.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_notice_inbox', 'notice', ['user_id', 'read_at', 'tree_id'], unique=False)


def downgrade():
    op.drop_table('notice')
    op.drop_table('story_people')
    op.drop_table('story')
    op.drop_table('photo_tag')
    op.drop_table('photo_info')
