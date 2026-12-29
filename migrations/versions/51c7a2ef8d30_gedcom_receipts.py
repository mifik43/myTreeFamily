"""Track successful exact-file imports without storing family file contents."""
from alembic import op
import sqlalchemy as sa

revision = '51c7a2ef8d30'
down_revision = '321bd70c80a2'
branch_labels = None
depends_on = None


def upgrade():
    if 'gedcom_import_receipt' not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table('gedcom_import_receipt',
                        sa.Column('tree_id', sa.Integer(), sa.ForeignKey('tree.id', ondelete='CASCADE'), primary_key=True),
                        sa.Column('digest', sa.String(64), primary_key=True),
                        sa.Column('imported_at', sa.DateTime(), nullable=False),
                        sa.Column('person_count', sa.Integer(), nullable=False))


def downgrade():
    op.drop_table('gedcom_import_receipt')
