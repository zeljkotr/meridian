from sqlalchemy import (
    Column, Integer, String, Date, DateTime, Text, Numeric,
    ForeignKey, CheckConstraint, Index, UniqueConstraint, text
)
from app.models.base import Base


class InventoryGoodsReceipt(Base):
    __tablename__ = "inventory_goods_receipts"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    purchase_order_id = Column(Integer, ForeignKey("inventory_purchase_orders.id", ondelete="RESTRICT"), nullable=False)
    warehouse_id = Column(Integer, ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), nullable=False)
    receipt_number = Column(String(80), nullable=False)
    received_date = Column(Date, nullable=False)
    supplier_reference = Column(String(120), nullable=True)
    notes = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=text("now()"), nullable=False)

    __table_args__ = (
        UniqueConstraint("owner_id", "receipt_number", name="uq_inventory_goods_receipt_number"),
        Index("ix_inventory_goods_receipts_owner", "owner_id"),
        Index("ix_inventory_goods_receipts_order", "purchase_order_id"),
    )


class InventoryGoodsReceiptLine(Base):
    __tablename__ = "inventory_goods_receipt_lines"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    goods_receipt_id = Column(Integer, ForeignKey("inventory_goods_receipts.id", ondelete="RESTRICT"), nullable=False)
    purchase_order_line_id = Column(Integer, ForeignKey("inventory_purchase_order_lines.id", ondelete="RESTRICT"), nullable=False)
    product_id = Column(Integer, ForeignKey("inventory_products.id", ondelete="RESTRICT"), nullable=False)
    bin_id = Column(Integer, ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"), nullable=False)
    quantity = Column(Numeric(14, 3), nullable=False)
    notes = Column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_inventory_goods_receipt_line_quantity"),
        Index("ix_inventory_goods_receipt_lines_receipt", "goods_receipt_id"),
        Index("ix_inventory_goods_receipt_lines_order_line", "purchase_order_line_id"),
    )
