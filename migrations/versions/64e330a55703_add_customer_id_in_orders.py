"""add customer_id in orders

Revision ID: 64e330a55703
Revises: 6cb47c1ee385
Create Date: 2026-12-09 14:02:02.320588

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "64e330a55703"
down_revision: str | Sequence[str] | None = "6cb47c1ee385"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("orders", sa.Column("customer_id", sa.String(), nullable=True))
    op.execute("UPDATE orders SET customer_id = 'tg-100' WHERE id IN ('T-1001', 'T-1002')")
    op.execute("UPDATE orders SET customer_id = 'tg-200' WHERE id = 'T-1003'")
    op.alter_column("orders", "customer_id", nullable=False)
    op.create_index("ix_orders_customer_id", "orders", ["customer_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_orders_customer_id", table_name="orders")
    op.drop_column("orders", "customer_id")
