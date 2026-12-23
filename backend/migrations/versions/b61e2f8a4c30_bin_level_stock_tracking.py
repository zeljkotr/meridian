"""add bin-level stock tracking

Revision ID: b61e2f8a4c30
Revises: e83c4a91b2d7
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b61e2f8a4c30"
down_revision: Union[str, Sequence[str], None] = "e83c4a91b2d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "inventory_stock_movements",
        sa.Column("source_bin_id", sa.Integer(),
                  sa.ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"),
                  nullable=True),
    )
    op.add_column(
        "inventory_stock_movements",
        sa.Column("destination_bin_id", sa.Integer(),
                  sa.ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"),
                  nullable=True),
    )

    op.create_table(
        "inventory_bin_stock_balances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("product_id", sa.Integer(),
                  sa.ForeignKey("inventory_products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("bin_id", sa.Integer(),
                  sa.ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 3), server_default="0", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("owner_id", "product_id", "bin_id",
                            name="uq_inventory_bin_stock_balance"),
        sa.CheckConstraint("quantity >= 0", name="ck_inventory_bin_stock_quantity"),
    )
    op.create_index("ix_inventory_bin_stock_balances_owner_id",
                    "inventory_bin_stock_balances", ["owner_id"])
    op.create_index("ix_inventory_bin_stock_balances_product_id",
                    "inventory_bin_stock_balances", ["product_id"])
    op.create_index("ix_inventory_bin_stock_balances_bin_id",
                    "inventory_bin_stock_balances", ["bin_id"])
    op.create_index("ix_inventory_bin_stock_owner_product",
                    "inventory_bin_stock_balances", ["owner_id", "product_id"])
    op.create_index("ix_inventory_bin_stock_bin",
                    "inventory_bin_stock_balances", ["bin_id"])

    conn = op.get_bind()
    balances = conn.execute(sa.text("""
        SELECT owner_id, product_id, warehouse_id, quantity
        FROM inventory_stock_balances
        ORDER BY owner_id, warehouse_id, product_id
    """)).mappings().all()

    zones = {}
    bins = {}

    for row in balances:
        owner_id = row["owner_id"]
        warehouse_id = row["warehouse_id"]
        key = (owner_id, warehouse_id)

        if key not in zones:
            zone_id = conn.execute(sa.text("""
                SELECT id FROM inventory_warehouse_zones
                WHERE owner_id = :owner_id
                  AND warehouse_id = :warehouse_id
                  AND code = 'UNASSIGNED'
            """), {"owner_id": owner_id, "warehouse_id": warehouse_id}).scalar()

            if zone_id is None:
                zone_id = conn.execute(sa.text("""
                    INSERT INTO inventory_warehouse_zones
                        (owner_id, warehouse_id, code, name, description, is_active)
                    VALUES
                        (:owner_id, :warehouse_id, 'UNASSIGNED', 'Unassigned',
                         'Default location for legacy and unassigned stock', true)
                    RETURNING id
                """), {"owner_id": owner_id, "warehouse_id": warehouse_id}).scalar_one()
            zones[key] = zone_id

        if key not in bins:
            bin_id = conn.execute(sa.text("""
                SELECT id FROM inventory_warehouse_bins
                WHERE owner_id = :owner_id
                  AND warehouse_id = :warehouse_id
                  AND zone_id = :zone_id
                  AND code = 'UNASSIGNED'
            """), {
                "owner_id": owner_id,
                "warehouse_id": warehouse_id,
                "zone_id": zones[key],
            }).scalar()

            if bin_id is None:
                bin_id = conn.execute(sa.text("""
                    INSERT INTO inventory_warehouse_bins
                        (owner_id, warehouse_id, zone_id, code, name, description, is_active)
                    VALUES
                        (:owner_id, :warehouse_id, :zone_id, 'UNASSIGNED',
                         'Unassigned', 'Default bin for legacy and unassigned stock', true)
                    RETURNING id
                """), {
                    "owner_id": owner_id,
                    "warehouse_id": warehouse_id,
                    "zone_id": zones[key],
                }).scalar_one()
            bins[key] = bin_id

        conn.execute(sa.text("""
            INSERT INTO inventory_bin_stock_balances
                (owner_id, product_id, bin_id, quantity)
            VALUES (:owner_id, :product_id, :bin_id, :quantity)
            ON CONFLICT (owner_id, product_id, bin_id) DO NOTHING
        """), {
            "owner_id": owner_id,
            "product_id": row["product_id"],
            "bin_id": bins[key],
            "quantity": row["quantity"],
        })


def downgrade() -> None:
    op.drop_index("ix_inventory_bin_stock_bin",
                  table_name="inventory_bin_stock_balances")
    op.drop_index("ix_inventory_bin_stock_owner_product",
                  table_name="inventory_bin_stock_balances")
    op.drop_index("ix_inventory_bin_stock_balances_bin_id",
                  table_name="inventory_bin_stock_balances")
    op.drop_index("ix_inventory_bin_stock_balances_product_id",
                  table_name="inventory_bin_stock_balances")
    op.drop_index("ix_inventory_bin_stock_balances_owner_id",
                  table_name="inventory_bin_stock_balances")
    op.drop_table("inventory_bin_stock_balances")
    op.drop_column("inventory_stock_movements", "destination_bin_id")
    op.drop_column("inventory_stock_movements", "source_bin_id")
