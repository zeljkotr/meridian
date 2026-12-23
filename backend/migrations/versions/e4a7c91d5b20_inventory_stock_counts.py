"""Create inventory stock count sessions and lines.

Revision ID: e4a7c91d5b20
Revises: d91f6b8a2c40
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e4a7c91d5b20"
down_revision: Union[str, Sequence[str], None] = "d91f6b8a2c40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inventory_stock_counts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "owner_id", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False,
        ),
        sa.Column(
            "warehouse_id", sa.Integer(),
            sa.ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "zone_id", sa.Integer(),
            sa.ForeignKey("inventory_warehouse_zones.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "bin_id", sa.Integer(),
            sa.ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("count_number", sa.String(80), nullable=False),
        sa.Column("count_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(24), server_default="draft", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_by", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False,
        ),
        sa.Column(
            "approved_by", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True,
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "posted_by", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True,
        ),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            server_default=sa.text("now()"), nullable=False,
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True),
            server_default=sa.text("now()"), nullable=False,
        ),
        sa.UniqueConstraint(
            "owner_id", "count_number",
            name="uq_inventory_stock_count_number",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'in_progress', 'review', 'approved', 'posted', 'cancelled')",
            name="ck_inventory_stock_count_status",
        ),
    )
    op.create_index(
        "ix_inventory_stock_counts_owner_id",
        "inventory_stock_counts", ["owner_id"],
    )
    op.create_index(
        "ix_inventory_stock_counts_warehouse_id",
        "inventory_stock_counts", ["warehouse_id"],
    )
    op.create_index(
        "ix_inventory_stock_counts_owner_date",
        "inventory_stock_counts", ["owner_id", "count_date"],
    )

    op.create_table(
        "inventory_stock_count_lines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "owner_id", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False,
        ),
        sa.Column(
            "stock_count_id", sa.Integer(),
            sa.ForeignKey("inventory_stock_counts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "product_id", sa.Integer(),
            sa.ForeignKey("inventory_products.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "bin_id", sa.Integer(),
            sa.ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("system_quantity", sa.Numeric(14, 3), nullable=False),
        sa.Column("counted_quantity", sa.Numeric(14, 3), nullable=True),
        sa.Column("variance", sa.Numeric(14, 3), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "counted_by", sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True,
        ),
        sa.Column("counted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "owner_id", "stock_count_id", "product_id", "bin_id",
            name="uq_inventory_stock_count_line",
        ),
        sa.CheckConstraint(
            "system_quantity >= 0",
            name="ck_inventory_stock_count_line_system_quantity",
        ),
        sa.CheckConstraint(
            "counted_quantity IS NULL OR counted_quantity >= 0",
            name="ck_inventory_stock_count_line_counted_quantity",
        ),
    )
    op.create_index(
        "ix_inventory_stock_count_lines_owner_id",
        "inventory_stock_count_lines", ["owner_id"],
    )
    op.create_index(
        "ix_inventory_stock_count_lines_stock_count_id",
        "inventory_stock_count_lines", ["stock_count_id"],
    )
    op.create_index(
        "ix_inventory_stock_count_lines_product_id",
        "inventory_stock_count_lines", ["product_id"],
    )
    op.create_index(
        "ix_inventory_stock_count_lines_bin_id",
        "inventory_stock_count_lines", ["bin_id"],
    )

    op.drop_constraint(
        op.f("ck_inventory_stock_movements_ck_inventory_movement_type"),
        "inventory_stock_movements",
        type_="check",
    )
    op.create_check_constraint(
        "ck_inventory_movement_type",
        "inventory_stock_movements",
        "movement_type IN ('receipt', 'issue', 'transfer', 'adjustment')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_inventory_stock_movements_ck_inventory_movement_type"),
        "inventory_stock_movements",
        type_="check",
    )
    op.create_check_constraint(
        "ck_inventory_movement_type",
        "inventory_stock_movements",
        "movement_type IN ('receipt', 'issue', 'transfer')",
    )

    op.drop_table("inventory_stock_count_lines")
    op.drop_table("inventory_stock_counts")
