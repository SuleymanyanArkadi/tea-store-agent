"""add search column in knowledge_chunks

Revision ID: 6cb47c1ee385
Revises: 1b4bb13d36a3
Create Date: 2026-12-08 23:15:49.373461

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6cb47c1ee385'
down_revision: Union[str, Sequence[str], None] = '1b4bb13d36a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TABLE knowledge_chunks ADD COLUMN search tsvector GENERATED ALWAYS AS (setweight(to_tsvector('english', title), 'A') || setweight(to_tsvector('english', text), 'B')) STORED;")
    op.execute("CREATE INDEX ix_knowledge_chunks_search ON knowledge_chunks USING gin(search);")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP INDEX ix_knowledge_chunks_search;")
    op.execute("ALTER TABLE knowledge_chunks DROP COLUMN search;")
