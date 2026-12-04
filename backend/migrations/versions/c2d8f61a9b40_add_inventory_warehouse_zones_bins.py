"""add warehouse zones and bin locations

Revision ID: c2d8f61a9b40
Revises: f791e20ddaf4
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c2d8f61a9b40"
down_revision: Union[str, Sequence[str], None] = "f791e20ddaf4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "inventory_warehouse_zones",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("owner_id", "warehouse_id", "code", name="uq_inventory_zone_warehouse_code"),
        sa.CheckConstraint("length(trim(code)) > 0", name="ck_inventory_zone_code"),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_inventory_zone_name"),
    )
    op.create_index("ix_inventory_warehouse_zones_owner_id", "inventory_warehouse_zones", ["owner_id"])
    op.create_index("ix_inventory_warehouse_zones_warehouse_id", "inventory_warehouse_zones", ["warehouse_id"])

    op.create_table(
        "inventory_warehouse_bins",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("zone_id", sa.Integer(), sa.ForeignKey("inventory_warehouse_zones.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("owner_id", "zone_id", "code", name="uq_inventory_bin_zone_code"),
        sa.CheckConstraint("length(trim(code)) > 0", name="ck_inventory_bin_code"),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_inventory_bin_name"),
    )
    op.create_index("ix_inventory_warehouse_bins_owner_id", "inventory_warehouse_bins", ["owner_id"])
    op.create_index("ix_inventory_warehouse_bins_warehouse_id", "inventory_warehouse_bins", ["warehouse_id"])
    op.create_index("ix_inventory_warehouse_bins_zone_id", "inventory_warehouse_bins", ["zone_id"])


def downgrade() -> None:
    op.drop_index("ix_inventory_warehouse_bins_zone_id", table_name="inventory_warehouse_bins")
    op.drop_index("ix_inventory_warehouse_bins_warehouse_id", table_name="inventory_warehouse_bins")
    op.drop_index("ix_inventory_warehouse_bins_owner_id", table_name="inventory_warehouse_bins")
    op.drop_table("inventory_warehouse_bins")

    op.drop_index("ix_inventory_warehouse_zones_warehouse_id", table_name="inventory_warehouse_zones")
    op.drop_index("ix_inventory_warehouse_zones_owner_id", table_name="inventory_warehouse_zones")
    op.drop_table("inventory_warehouse_zones")
