from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class InventoryStockCount(Base):
    __tablename__ = "inventory_stock_counts"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "count_number",
            name="uq_inventory_stock_count_number",
        ),
        CheckConstraint(
            "status IN ('draft', 'in_progress', 'review', 'approved', 'posted', 'cancelled')",
            name="ck_inventory_stock_count_status",
        ),
        Index("ix_inventory_stock_counts_owner_date", "owner_id", "count_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    zone_id: Mapped[int | None] = mapped_column(
        ForeignKey("inventory_warehouse_zones.id", ondelete="RESTRICT")
    )
    bin_id: Mapped[int | None] = mapped_column(
        ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT")
    )
    count_number: Mapped[str] = mapped_column(String(80), nullable=False)
    count_date: Mapped[Date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default="draft", server_default="draft", nullable=False
    )
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    approved_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True))
    posted_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    posted_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False
    )


class InventoryStockCountLine(Base):
    __tablename__ = "inventory_stock_count_lines"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "stock_count_id", "product_id", "bin_id",
            name="uq_inventory_stock_count_line",
        ),
        CheckConstraint(
            "system_quantity >= 0",
            name="ck_inventory_stock_count_line_system_quantity",
        ),
        CheckConstraint(
            "counted_quantity IS NULL OR counted_quantity >= 0",
            name="ck_inventory_stock_count_line_counted_quantity",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    stock_count_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_stock_counts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    product_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    bin_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    system_quantity: Mapped[float] = mapped_column(
        Numeric(14, 3), nullable=False
    )
    counted_quantity: Mapped[float | None] = mapped_column(Numeric(14, 3))
    variance: Mapped[float | None] = mapped_column(Numeric(14, 3))
    notes: Mapped[str | None] = mapped_column(Text)
    counted_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    counted_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True))
