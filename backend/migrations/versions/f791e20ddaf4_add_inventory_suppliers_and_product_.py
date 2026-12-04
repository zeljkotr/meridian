"""add inventory suppliers and product supplier relations

Revision ID: f791e20ddaf4
Revises: a98aa6a4857b
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f791e20ddaf4"
down_revision: Union[str, Sequence[str], None] = "a98aa6a4857b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "inventory_suppliers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("contact_person", sa.String(length=160)),
        sa.Column("email", sa.String(length=255)),
        sa.Column("phone", sa.String(length=60)),
        sa.Column("website", sa.String(length=255)),
        sa.Column("tax_id", sa.String(length=80)),
        sa.Column("address", sa.String(length=255)),
        sa.Column("city", sa.String(length=120)),
        sa.Column("country", sa.String(length=120)),
        sa.Column("payment_terms_days", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("notes", sa.Text()),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("payment_terms_days >= 0", name="ck_inventory_supplier_payment_terms"),
    )
    op.create_index("ix_inventory_suppliers_owner_id", "inventory_suppliers", ["owner_id"])
    op.create_index("ix_inventory_suppliers_owner_name", "inventory_suppliers", ["owner_id", "name"])

    op.create_table(
        "inventory_product_suppliers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("inventory_products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("inventory_suppliers.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("supplier_sku", sa.String(length=100)),
        sa.Column("purchase_price", sa.Numeric(14, 4)),
        sa.Column("currency", sa.String(length=3)),
        sa.Column("minimum_order_quantity", sa.Numeric(14, 3), server_default=sa.text("0"), nullable=False),
        sa.Column("lead_time_days", sa.Integer()),
        sa.Column("is_preferred", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("notes", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("owner_id", "product_id", "supplier_id", name="uq_inventory_product_supplier"),
        sa.CheckConstraint("purchase_price IS NULL OR purchase_price >= 0", name="ck_inventory_product_supplier_price"),
        sa.CheckConstraint("minimum_order_quantity >= 0", name="ck_inventory_product_supplier_minimum_order"),
        sa.CheckConstraint("lead_time_days IS NULL OR lead_time_days >= 0", name="ck_inventory_product_supplier_lead_time"),
    )
    op.create_index("ix_inventory_product_suppliers_owner_id", "inventory_product_suppliers", ["owner_id"])
    op.create_index("ix_inventory_product_suppliers_product_id", "inventory_product_suppliers", ["product_id"])
    op.create_index("ix_inventory_product_suppliers_supplier_id", "inventory_product_suppliers", ["supplier_id"])
    op.create_index(
        "uq_inventory_product_preferred_supplier",
        "inventory_product_suppliers",
        ["owner_id", "product_id"],
        unique=True,
        postgresql_where=sa.text("is_preferred = true"),
    )
    op.create_index(
        "ix_inventory_product_suppliers_supplier",
        "inventory_product_suppliers",
        ["owner_id", "supplier_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_inventory_product_suppliers_supplier", table_name="inventory_product_suppliers")
    op.drop_index("uq_inventory_product_preferred_supplier", table_name="inventory_product_suppliers")
    op.drop_index("ix_inventory_product_suppliers_supplier_id", table_name="inventory_product_suppliers")
    op.drop_index("ix_inventory_product_suppliers_product_id", table_name="inventory_product_suppliers")
    op.drop_index("ix_inventory_product_suppliers_owner_id", table_name="inventory_product_suppliers")
    op.drop_table("inventory_product_suppliers")

    op.drop_index("ix_inventory_suppliers_owner_name", table_name="inventory_suppliers")
    op.drop_index("ix_inventory_suppliers_owner_id", table_name="inventory_suppliers")
    op.drop_table("inventory_suppliers")
