"""Add optional business code to inventory suppliers."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f2a8c6d91e40"
down_revision: Union[str, Sequence[str], None] = "e4a7c91d5b20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "inventory_suppliers",
        sa.Column("code", sa.String(length=50), nullable=True),
    )
    op.create_index(
        "uq_inventory_supplier_owner_code",
        "inventory_suppliers",
        ["owner_id", "code"],
        unique=True,
        postgresql_where=sa.text("code IS NOT NULL"),
        sqlite_where=sa.text("code IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_inventory_supplier_owner_code",
        table_name="inventory_suppliers",
    )
    op.drop_column("inventory_suppliers", "code")
