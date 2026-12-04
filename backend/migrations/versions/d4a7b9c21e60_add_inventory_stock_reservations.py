"""add inventory stock reservations

Revision ID: d4a7b9c21e60
Revises: c2d8f61a9b40
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4a7b9c21e60"
down_revision: Union[str, Sequence[str], None] = "c2d8f61a9b40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "inventory_stock_reservations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("inventory_products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 3), nullable=False),
        sa.Column("status", sa.String(20), server_default="reserved", nullable=False),
        sa.Column("reference", sa.String(120)),
        sa.Column("notes", sa.Text()),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_inventory_reservation_quantity"),
        sa.CheckConstraint(
            "status IN ('reserved', 'released', 'consumed', 'cancelled', 'expired')",
            name="ck_inventory_reservation_status",
        ),
    )
    op.create_index("ix_inventory_stock_reservations_owner_id", "inventory_stock_reservations", ["owner_id"])
    op.create_index("ix_inventory_stock_reservations_product_id", "inventory_stock_reservations", ["product_id"])
    op.create_index("ix_inventory_stock_reservations_warehouse_id", "inventory_stock_reservations", ["warehouse_id"])
    op.create_index(
        "ix_inventory_reservation_owner_stock_status",
        "inventory_stock_reservations",
        ["owner_id", "product_id", "warehouse_id", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_inventory_reservation_owner_stock_status", table_name="inventory_stock_reservations")
    op.drop_index("ix_inventory_stock_reservations_warehouse_id", table_name="inventory_stock_reservations")
    op.drop_index("ix_inventory_stock_reservations_product_id", table_name="inventory_stock_reservations")
    op.drop_index("ix_inventory_stock_reservations_owner_id", table_name="inventory_stock_reservations")
    op.drop_table("inventory_stock_reservations")
