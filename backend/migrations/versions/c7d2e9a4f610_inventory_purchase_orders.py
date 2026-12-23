"""create inventory purchase orders

Revision ID: c7d2e9a4f610
Revises: b61e2f8a4c30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c7d2e9a4f610"
down_revision: Union[str, Sequence[str], None] = "b61e2f8a4c30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inventory_purchase_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("inventory_suppliers.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("order_number", sa.String(80), nullable=False),
        sa.Column("status", sa.String(24), server_default="draft", nullable=False),
        sa.Column("order_date", sa.Date(), nullable=False),
        sa.Column("expected_date", sa.Date(), nullable=True),
        sa.Column("currency", sa.String(3), server_default="RSD", nullable=False),
        sa.Column("subtotal", sa.Numeric(14, 4), server_default="0", nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 4), server_default="0", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("owner_id", "order_number", name="uq_inventory_purchase_order_number"),
        sa.CheckConstraint("status IN ('draft', 'submitted', 'cancelled', 'partially_received', 'received')", name="ck_inventory_purchase_order_status"),
        sa.CheckConstraint("total_amount >= 0", name="ck_inventory_purchase_order_total"),
    )
    op.create_index("ix_inventory_purchase_orders_owner_id", "inventory_purchase_orders", ["owner_id"])
    op.create_index("ix_inventory_purchase_orders_supplier_id", "inventory_purchase_orders", ["supplier_id"])
    op.create_index("ix_inventory_purchase_orders_warehouse_id", "inventory_purchase_orders", ["warehouse_id"])
    op.create_index("ix_inventory_purchase_orders_owner_date", "inventory_purchase_orders", ["owner_id", "order_date"])

    op.create_table(
        "inventory_purchase_order_lines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("purchase_order_id", sa.Integer(), sa.ForeignKey("inventory_purchase_orders.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("inventory_products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 3), nullable=False),
        sa.Column("received_quantity", sa.Numeric(14, 3), server_default="0", nullable=False),
        sa.Column("unit_price", sa.Numeric(14, 4), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 4), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_inventory_purchase_order_line_quantity"),
        sa.CheckConstraint("received_quantity >= 0 AND received_quantity <= quantity", name="ck_inventory_purchase_order_line_received"),
        sa.CheckConstraint("unit_price >= 0", name="ck_inventory_purchase_order_line_price"),
    )
    op.create_index("ix_inventory_purchase_order_lines_owner_id", "inventory_purchase_order_lines", ["owner_id"])
    op.create_index("ix_inventory_purchase_order_lines_purchase_order_id", "inventory_purchase_order_lines", ["purchase_order_id"])
    op.create_index("ix_inventory_purchase_order_lines_product_id", "inventory_purchase_order_lines", ["product_id"])
    op.create_index("ix_inventory_purchase_order_lines_order", "inventory_purchase_order_lines", ["owner_id", "purchase_order_id"])


def downgrade() -> None:
    op.drop_table("inventory_purchase_order_lines")
    op.drop_table("inventory_purchase_orders")
