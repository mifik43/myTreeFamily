"""Учётные записи, поздравления и семейный архив."""
from alembic import op
import sqlalchemy as sa

revision = 'c316e57d7a11'
down_revision = 'b290e9651429'
branch_labels = None
depends_on = None


def upgrade():
    # При обычном запуске приложения отсутствующие таблицы создаёт db.create_all().
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if 'account' not in existing:
        op.create_table('account',
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('blocked', sa.Boolean(), nullable=False),
            sa.Column('session_key', sa.String(length=48), nullable=True),
            sa.Column('last_seen', sa.DateTime(), nullable=True),
            sa.Column('verified_email', sa.String(length=120), nullable=True),
            sa.Column('reset_digest', sa.String(length=64), nullable=True),
            sa.Column('reset_sent', sa.DateTime(), nullable=True),
            sa.Column('greetings', sa.Boolean(), nullable=False),
            sa.Column('week', sa.Boolean(), nullable=False),
            sa.Column('tomorrow', sa.Boolean(), nullable=False),
            sa.Column('today', sa.Boolean(), nullable=False),
            sa.Column('anniversaries', sa.Boolean(), nullable=False),
            sa.Column('memorials', sa.Boolean(), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('user_id'),
            sa.UniqueConstraint('reset_digest')
        )
        op.create_index(op.f('ix_account_last_seen'), 'account', ['last_seen'], unique=False)
    if 'admin_log' not in existing:
        op.create_table('admin_log',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('actor_id', sa.Integer(), nullable=False),
            sa.Column('action', sa.String(length=300), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['actor_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('id')
        )
    if 'identity' not in existing:
        op.create_table('identity',
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('user_id', 'tree_id'),
            sa.UniqueConstraint('person_id')
        )
    if 'greeting_text' not in existing:
        op.create_table('greeting_text',
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('birthday', sa.Text(), nullable=False),
            sa.Column('anniversary', sa.Text(), nullable=False),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.PrimaryKeyConstraint('tree_id')
        )
    if 'event_delivery' not in existing:
        op.create_table('event_delivery',
            sa.Column('key', sa.String(length=200), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint('key')
        )
    if 'document' not in existing:
        op.create_table('document',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('uploader_id', sa.Integer(), nullable=False),
            sa.Column('filename', sa.String(length=48), nullable=False),
            sa.Column('title', sa.String(length=200), nullable=False),
            sa.Column('category', sa.String(length=30), nullable=False),
            sa.Column('description', sa.Text(), nullable=True),
            sa.Column('date', sa.Date(), nullable=True),
            sa.Column('source', sa.String(length=500), nullable=True),
            sa.Column('archive', sa.String(length=200), nullable=True),
            sa.Column('fund', sa.String(length=100), nullable=True),
            sa.Column('inventory', sa.String(length=100), nullable=True),
            sa.Column('case_number', sa.String(length=100), nullable=True),
            sa.Column('private', sa.Boolean(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.ForeignKeyConstraint(['uploader_id'], ['user.id'], ),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('filename')
        )
        op.create_index(op.f('ix_document_tree_id'), 'document', ['tree_id'], unique=False)
    if 'document_people' not in existing:
        op.create_table('document_people',
            sa.Column('document_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['document_id'], ['document.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['person_id'], ['person.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('document_id', 'person_id')
        )


def downgrade():
    op.drop_table('document_people')
    op.drop_table('document')
    op.drop_table('event_delivery')
    op.drop_table('greeting_text')
    op.drop_table('identity')
    op.drop_table('admin_log')
    op.drop_table('account')
