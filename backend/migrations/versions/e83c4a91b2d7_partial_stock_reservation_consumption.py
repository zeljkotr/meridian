"""add partial stock reservation consumption

Revision ID: e83c4a91b2d7
Revises: d4a7b9c21e60
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e83c4a91b2d7"
down_revision: Union[str, Sequence[str], None] = "d4a7b9c21e60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "inventory_stock_reservations",
        sa.Column(
            "consumed_quantity",
            sa.Numeric(14, 3),
            server_default="0",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_inventory_reservation_consumed_quantity",
        "inventory_stock_reservations",
        "consumed_quantity >= 0 AND consumed_quantity <= quantity",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_inventory_reservation_consumed_quantity",
        "inventory_stock_reservations",
        type_="check",
    )
    op.drop_column("inventory_stock_reservations", "consumed_quantity")
