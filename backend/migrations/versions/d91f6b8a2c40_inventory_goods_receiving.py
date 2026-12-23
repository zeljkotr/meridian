"""Create inventory goods receiving tables.

Revision ID: d91f6b8a2c40
Revises: c7d2e9a4f610
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "d91f6b8a2c40"
down_revision: Union[str, Sequence[str], None] = "c7d2e9a4f610"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inventory_goods_receipts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("purchase_order_id", sa.Integer(), sa.ForeignKey("inventory_purchase_orders.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("receipt_number", sa.String(80), nullable=False),
        sa.Column("received_date", sa.Date(), nullable=False),
        sa.Column("supplier_reference", sa.String(120), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("owner_id", "receipt_number", name="uq_inventory_goods_receipt_number"),
    )
    op.create_index("ix_inventory_goods_receipts_owner", "inventory_goods_receipts", ["owner_id"])
    op.create_index("ix_inventory_goods_receipts_order", "inventory_goods_receipts", ["purchase_order_id"])

    op.create_table(
        "inventory_goods_receipt_lines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("goods_receipt_id", sa.Integer(), sa.ForeignKey("inventory_goods_receipts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("purchase_order_line_id", sa.Integer(), sa.ForeignKey("inventory_purchase_order_lines.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("inventory_products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("bin_id", sa.Integer(), sa.ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 3), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.CheckConstraint("quantity > 0", name="ck_inventory_goods_receipt_line_quantity"),
    )
    op.create_index("ix_inventory_goods_receipt_lines_receipt", "inventory_goods_receipt_lines", ["goods_receipt_id"])
    op.create_index("ix_inventory_goods_receipt_lines_order_line", "inventory_goods_receipt_lines", ["purchase_order_line_id"])


def downgrade() -> None:
    op.drop_table("inventory_goods_receipt_lines")
    op.drop_table("inventory_goods_receipts")
