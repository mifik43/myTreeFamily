"""Позиции графа, переезды и аудиовоспоминания."""
from alembic import op
import sqlalchemy as sa

revision = 'e73a390b462d'
down_revision = 'd40f27ba4501'
branch_labels = None
depends_on = None


def upgrade():
    # При обычном запуске приложения отсутствующие таблицы создаёт db.create_all().
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if 'graph_position' not in existing:
        op.create_table('graph_position',
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.Column('x', sa.Float(), nullable=False),
            sa.Column('y', sa.Float(), nullable=False),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('user_id', 'tree_id', 'person_id')
        )
    if 'relocation' not in existing:
        op.create_table('relocation',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.Column('origin', sa.String(length=200), nullable=False),
            sa.Column('destination', sa.String(length=200), nullable=False),
            sa.Column('year', sa.Integer(), nullable=False),
            sa.Column('month', sa.Integer(), nullable=True),
            sa.Column('day', sa.Integer(), nullable=True),
            sa.Column('note', sa.String(length=1000), nullable=False),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index(op.f('ix_relocation_person_id'), 'relocation', ['person_id'], unique=False)
    if 'memory' not in existing:
        op.create_table('memory',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(length=200), nullable=False),
            sa.Column('description', sa.Text(), nullable=False),
            sa.Column('filename', sa.String(length=48), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('filename')
        )
        op.create_index(op.f('ix_memory_person_id'), 'memory', ['person_id'], unique=False)


def downgrade():
    op.drop_table('memory')
    op.drop_table('relocation')
    op.drop_table('graph_position')
