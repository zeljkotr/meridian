from sqlalchemy import (
    CheckConstraint, Date, DateTime, ForeignKey, Index, Numeric, String,
    Text, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class InventoryPurchaseOrder(Base):
    __tablename__ = "inventory_purchase_orders"
    __table_args__ = (
        UniqueConstraint("owner_id", "order_number", name="uq_inventory_purchase_order_number"),
        CheckConstraint(
            "status IN ('draft', 'submitted', 'cancelled', 'partially_received', 'received')",
            name="ck_inventory_purchase_order_status",
        ),
        CheckConstraint("total_amount >= 0", name="ck_inventory_purchase_order_total"),
        Index("ix_inventory_purchase_orders_owner_date", "owner_id", "order_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("inventory_suppliers.id", ondelete="RESTRICT"), nullable=False, index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), nullable=False, index=True)
    order_number: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", nullable=False)
    order_date: Mapped[Date] = mapped_column(Date, nullable=False)
    expected_date: Mapped[Date | None] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3), default="RSD", nullable=False)
    subtotal: Mapped[float] = mapped_column(Numeric(14, 4), default=0, nullable=False)
    total_amount: Mapped[float] = mapped_column(Numeric(14, 4), default=0, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class InventoryPurchaseOrderLine(Base):
    __tablename__ = "inventory_purchase_order_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_inventory_purchase_order_line_quantity"),
        CheckConstraint("received_quantity >= 0 AND received_quantity <= quantity", name="ck_inventory_purchase_order_line_received"),
        CheckConstraint("unit_price >= 0", name="ck_inventory_purchase_order_line_price"),
        Index("ix_inventory_purchase_order_lines_order", "owner_id", "purchase_order_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True)
    purchase_order_id: Mapped[int] = mapped_column(ForeignKey("inventory_purchase_orders.id", ondelete="RESTRICT"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("inventory_products.id", ondelete="RESTRICT"), nullable=False, index=True)
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), nullable=False)
    received_quantity: Mapped[float] = mapped_column(Numeric(14, 3), default=0, nullable=False)
    unit_price: Mapped[float] = mapped_column(Numeric(14, 4), nullable=False)
    line_total: Mapped[float] = mapped_column(Numeric(14, 4), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
