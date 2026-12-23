from sqlalchemy import (
    Boolean,
    CheckConstraint,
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


class InventoryProduct(Base):
    __tablename__ = "inventory_products"
    __table_args__ = (
        UniqueConstraint("owner_id", "sku", name="uq_inventory_product_owner_sku"),
        CheckConstraint("unit_cost >= 0", name="ck_inventory_product_unit_cost"),
        CheckConstraint("reorder_level >= 0", name="ck_inventory_product_reorder"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    sku: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str | None] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(String(30), default="pcs", nullable=False)
    unit_cost: Mapped[float] = mapped_column(Numeric(14, 4), default=0, nullable=False)
    reorder_level: Mapped[float] = mapped_column(Numeric(14, 3), default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class InventoryWarehouse(Base):
    __tablename__ = "inventory_warehouses"
    __table_args__ = (
        UniqueConstraint("owner_id", "code", name="uq_inventory_warehouse_owner_code"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    code: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    location: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InventoryStockBalance(Base):
    __tablename__ = "inventory_stock_balances"
    __table_args__ = (
        UniqueConstraint("owner_id", "product_id", "warehouse_id", name="uq_inventory_stock_balance"),
        CheckConstraint("quantity >= 0", name="ck_inventory_stock_quantity"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("inventory_products.id", ondelete="RESTRICT"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), index=True)
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), default=0, nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class InventoryStockMovement(Base):
    __tablename__ = "inventory_stock_movements"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_inventory_movement_quantity"),
        CheckConstraint(
            "movement_type IN ('receipt', 'issue', 'transfer', 'adjustment')",
            name="ck_inventory_movement_type",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("inventory_products.id", ondelete="RESTRICT"), index=True)
    movement_type: Mapped[str] = mapped_column(String(20), nullable=False)
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), nullable=False)
    source_warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"))
    destination_warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"))
    source_bin_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"))
    destination_bin_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"))
    reference: Mapped[str | None] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class InventoryWarehouseZone(Base):
    __tablename__ = "inventory_warehouse_zones"
    __table_args__ = (
        UniqueConstraint("owner_id", "warehouse_id", "code", name="uq_inventory_zone_warehouse_code"),
        CheckConstraint("length(trim(code)) > 0", name="ck_inventory_zone_code"),
        CheckConstraint("length(trim(name)) > 0", name="ck_inventory_zone_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), index=True)
    code: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class InventoryWarehouseBin(Base):
    __tablename__ = "inventory_warehouse_bins"
    __table_args__ = (
        UniqueConstraint("owner_id", "zone_id", "code", name="uq_inventory_bin_zone_code"),
        CheckConstraint("length(trim(code)) > 0", name="ck_inventory_bin_code"),
        CheckConstraint("length(trim(name)) > 0", name="ck_inventory_bin_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), index=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("inventory_warehouse_zones.id", ondelete="RESTRICT"), index=True)
    code: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class InventoryStockReservation(Base):
    __tablename__ = "inventory_stock_reservations"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_inventory_reservation_quantity"),
        CheckConstraint(
            "consumed_quantity >= 0 AND consumed_quantity <= quantity",
            name="ck_inventory_reservation_consumed_quantity",
        ),
        CheckConstraint(
            "status IN ('reserved', 'released', 'consumed', 'cancelled', 'expired')",
            name="ck_inventory_reservation_status",
        ),
        Index(
            "ix_inventory_reservation_owner_stock_status",
            "owner_id",
            "product_id",
            "warehouse_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("inventory_products.id", ondelete="RESTRICT"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("inventory_warehouses.id", ondelete="RESTRICT"), index=True)
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), nullable=False)
    consumed_quantity: Mapped[float] = mapped_column(
        Numeric(14, 3), default=0, server_default="0", nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), default="reserved", server_default="reserved", nullable=False)
    reference: Mapped[str | None] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    consumed_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class InventoryBinStockBalance(Base):
    __tablename__ = "inventory_bin_stock_balances"
    __table_args__ = (
        UniqueConstraint("owner_id", "product_id", "bin_id", name="uq_inventory_bin_stock_balance"),
        CheckConstraint("quantity >= 0", name="ck_inventory_bin_stock_quantity"),
        Index("ix_inventory_bin_stock_owner_product", "owner_id", "product_id"),
        Index("ix_inventory_bin_stock_bin", "bin_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("inventory_products.id", ondelete="RESTRICT"), index=True)
    bin_id: Mapped[int] = mapped_column(ForeignKey("inventory_warehouse_bins.id", ondelete="RESTRICT"), index=True)
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), default=0, nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
