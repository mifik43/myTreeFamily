"""Remove historical one-tree-per-owner constraint, not user ownership."""
from alembic import context, op

from migrations.legacy_tree_owner import upgrade_sqlite, upgrade_postgres

revision = '64f3bc1a928d'
down_revision = '741ce1b27b90'
branch_labels = None
depends_on = None


def upgrade():
    if context.is_offline_mode():
        raise RuntimeError('Legacy tree migration requires online inspection of an isolated maintenance database.')
    connection = op.get_bind()
    if connection.dialect.name == 'sqlite':
        upgrade_sqlite(connection)
    elif connection.dialect.name == 'postgresql':
        upgrade_postgres(connection)
    else:
        raise RuntimeError('Legacy tree migration supports only SQLite and PostgreSQL.')


def downgrade():
    # More than one tree per owner is valid now. A blind downgrade could fail
    # or encourage removing valid trees; use a verified full backup to revert.
    raise RuntimeError('This migration cannot restore one-tree-per-owner uniqueness. Restore a verified backup instead.')
