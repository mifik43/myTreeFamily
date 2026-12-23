"""Новости, альбомы, тексты документов и история правок."""
from alembic import op
import sqlalchemy as sa

revision = 'f8a742bc1e10'
down_revision = 'e73a390b462d'
branch_labels = None
depends_on = None


def upgrade():
    # При обычном запуске приложения отсутствующие таблицы создаёт db.create_all().
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if 'news_post' not in existing:
        op.create_table('news_post',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('author_id', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(length=160), nullable=False),
            sa.Column('body', sa.Text(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['author_id'], ['user.id'], ),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index(op.f('ix_news_post_tree_id'), 'news_post', ['tree_id'], unique=False)
    if 'album' not in existing:
        op.create_table('album',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(length=160), nullable=False),
            sa.ForeignKeyConstraint(['tree_id'], ['tree.id'], ),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index(op.f('ix_album_tree_id'), 'album', ['tree_id'], unique=False)
    if 'album_photo' not in existing:
        op.create_table('album_photo',
            sa.Column('album_id', sa.Integer(), nullable=False),
            sa.Column('photo_id', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['album_id'], ['album.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['photo_id'], ['photo.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('album_id', 'photo_id')
        )
    if 'document_text' not in existing:
        op.create_table('document_text',
            sa.Column('document_id', sa.Integer(), nullable=False),
            sa.Column('content', sa.Text(), nullable=False),
            sa.ForeignKeyConstraint(['document_id'], ['document.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('document_id')
        )
    if 'person_revision' not in existing:
        op.create_table('person_revision',
            sa.Column('audit_id', sa.Integer(), nullable=False),
            sa.Column('tree_id', sa.Integer(), nullable=False),
            sa.Column('person_id', sa.Integer(), nullable=False),
            sa.Column('before', sa.JSON(), nullable=False),
            sa.Column('after', sa.JSON(), nullable=False),
            sa.ForeignKeyConstraint(['audit_id'], ['audit_log.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('audit_id')
        )


def downgrade():
    op.drop_table('person_revision')
    op.drop_table('document_text')
    op.drop_table('album_photo')
    op.drop_table('album')
    op.drop_table('news_post')
