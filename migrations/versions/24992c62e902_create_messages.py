"""create messages

Revision ID: 24992c62e902
Revises: c51575ac0130
Create Date: 2026-12-10 23:52:03.026613

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


# revision identifiers, used by Alembic.
revision: str = '24992c62e902'
down_revision: Union[str, Sequence[str], None] = 'c51575ac0130'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("customer_id", sa.String(), nullable=False),
        sa.Column("conversation_id", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("content", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_messages_conversation",
        "messages",
        ["customer_id", "conversation_id", "id"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_messages_conversation", table_name="messages")
    op.drop_table("messages")
