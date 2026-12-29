"""Support scoped active directory paging in both SQLite and PostgreSQL."""
from alembic import op
import sqlalchemy as sa

revision = '741ce1b27b90'
down_revision = '51c7a2ef8d30'
branch_labels = None
depends_on = None


def upgrade():
    indexes = sa.inspect(op.get_bind()).get_indexes('person')
    if not any(item['name'] == 'ix_person_tree_directory' for item in indexes):
        op.create_index('ix_person_tree_directory', 'person', ['tree_id', 'deleted_at', 'surname', 'name', 'id'])


def downgrade():
    op.drop_index('ix_person_tree_directory', table_name='person')
