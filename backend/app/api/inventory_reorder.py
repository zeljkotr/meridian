from decimal import Decimal, ROUND_CEILING
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.api.deps import get_current_user
from app.models.inventory import (
    InventoryProduct,
    InventoryWarehouse,
    InventoryStockBalance,
    InventoryStockReservation,
    InventoryWarehouseBin,
    InventoryBinStockBalance,
)
from app.models.supplier import InventorySupplier, InventoryProductSupplier
from app.models.purchase_order import (
    InventoryPurchaseOrder,
    InventoryPurchaseOrderLine,
)


router = APIRouter(prefix="/inventory", tags=["Inventory Reorder"])

ZERO = Decimal("0")
OPEN_PO_STATUSES = ("submitted", "partially_received")
WHOLE_UNITS = {"pcs", "piece", "pieces", "unit"}


def _decimal(value):
    return Decimal(str(value or 0))


def _suggested_quantity(product, net_shortage, minimum_order_quantity):
    quantity = max(net_shortage, minimum_order_quantity)

    if (product.unit or "").strip().lower() in WHOLE_UNITS:
        quantity = quantity.quantize(Decimal("1"), rounding=ROUND_CEILING)

    return quantity


@router.get("/reorder/suggestions")
def get_reorder_suggestions(
    warehouse_id: int | None = Query(default=None, gt=0),
    supplier_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    owner_id = user.id
    now = datetime.now(timezone.utc)

    warehouses_query = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.owner_id == owner_id,
        InventoryWarehouse.is_active.is_(True),
    )

    if warehouse_id is not None:
        warehouses_query = warehouses_query.filter(
            InventoryWarehouse.id == warehouse_id
        )

    warehouses = warehouses_query.order_by(InventoryWarehouse.name).all()

    if warehouse_id is not None and not warehouses:
        raise HTTPException(status_code=404, detail="Warehouse not found.")

    products = db.query(InventoryProduct).filter(
        InventoryProduct.owner_id == owner_id,
        InventoryProduct.is_active.is_(True),
        InventoryProduct.reorder_level > ZERO,
    ).order_by(InventoryProduct.name).all()

    suggestions = []

    for warehouse in warehouses:
        for product in products:
            stock_value = db.query(
                InventoryStockBalance.quantity
            ).filter(
                InventoryStockBalance.owner_id == owner_id,
                InventoryStockBalance.product_id == product.id,
                InventoryStockBalance.warehouse_id == warehouse.id,
            ).scalar()

            physical = _decimal(stock_value)

            reserved_value = db.query(
                func.coalesce(
                    func.sum(
                        InventoryStockReservation.quantity
                        - InventoryStockReservation.consumed_quantity
                    ),
                    0,
                )
            ).filter(
                InventoryStockReservation.owner_id == owner_id,
                InventoryStockReservation.product_id == product.id,
                InventoryStockReservation.warehouse_id == warehouse.id,
                InventoryStockReservation.status == "reserved",
                or_(
                    InventoryStockReservation.expires_at.is_(None),
                    InventoryStockReservation.expires_at > now,
                ),
            ).scalar()

            reserved = _decimal(reserved_value)
            available = physical - reserved

            open_po_value = db.query(
                func.coalesce(
                    func.sum(
                        InventoryPurchaseOrderLine.quantity
                        - InventoryPurchaseOrderLine.received_quantity
                    ),
                    0,
                )
            ).join(
                InventoryPurchaseOrder,
                InventoryPurchaseOrder.id
                == InventoryPurchaseOrderLine.purchase_order_id,
            ).filter(
                InventoryPurchaseOrderLine.owner_id == owner_id,
                InventoryPurchaseOrderLine.product_id == product.id,
                InventoryPurchaseOrder.owner_id == owner_id,
                InventoryPurchaseOrder.warehouse_id == warehouse.id,
                InventoryPurchaseOrder.status.in_(OPEN_PO_STATUSES),
            ).scalar()

            open_po_quantity = _decimal(open_po_value)
            reorder_level = _decimal(product.reorder_level)
            shortage = max(ZERO, reorder_level - available)
            net_shortage = max(ZERO, shortage - open_po_quantity)

            if net_shortage <= ZERO:
                continue

            supplier_query = db.query(
                InventoryProductSupplier,
                InventorySupplier,
            ).join(
                InventorySupplier,
                InventorySupplier.id == InventoryProductSupplier.supplier_id,
            ).filter(
                InventoryProductSupplier.owner_id == owner_id,
                InventoryProductSupplier.product_id == product.id,
                InventorySupplier.owner_id == owner_id,
                InventorySupplier.is_active.is_(True),
            )

            if supplier_id is not None:
                supplier_query = supplier_query.filter(
                    InventorySupplier.id == supplier_id
                )

            supplier_rows = supplier_query.order_by(
                InventoryProductSupplier.is_preferred.desc(),
                InventorySupplier.name,
            ).all()

            if supplier_id is not None and not supplier_rows:
                continue

            relation, supplier = (
                supplier_rows[0] if supplier_rows else (None, None)
            )

            minimum_order_quantity = (
                _decimal(relation.minimum_order_quantity)
                if relation is not None
                else ZERO
            )
            suggested = _suggested_quantity(
                product,
                net_shortage,
                minimum_order_quantity,
            )

            purchase_price = (
                _decimal(relation.purchase_price)
                if relation is not None and relation.purchase_price is not None
                else _decimal(product.unit_cost)
            )
            currency = (
                relation.currency.upper()
                if relation is not None and relation.currency
                else "RSD"
            )

            bin_quantity_value = db.query(
                func.coalesce(func.sum(InventoryBinStockBalance.quantity), 0)
            ).join(
                InventoryWarehouseBin,
                InventoryWarehouseBin.id == InventoryBinStockBalance.bin_id,
            ).filter(
                InventoryBinStockBalance.owner_id == owner_id,
                InventoryBinStockBalance.product_id == product.id,
                InventoryWarehouseBin.owner_id == owner_id,
                InventoryWarehouseBin.warehouse_id == warehouse.id,
            ).scalar()

            bin_quantity = _decimal(bin_quantity_value)

            if available <= ZERO:
                priority = "critical"
            elif available <= reorder_level / Decimal("2"):
                priority = "high"
            else:
                priority = "normal"

            suggestions.append({
                "product_id": product.id,
                "sku": product.sku,
                "product_name": product.name,
                "unit": product.unit,
                "warehouse_id": warehouse.id,
                "warehouse_name": warehouse.name,
                "physical_stock": physical,
                "bin_stock": bin_quantity,
                "stock_difference": physical - bin_quantity,
                "reserved_quantity": reserved,
                "available_quantity": available,
                "reorder_level": reorder_level,
                "shortage_quantity": shortage,
                "open_po_quantity": open_po_quantity,
                "net_shortage": net_shortage,
                "suggested_quantity": suggested,
                "priority": priority,
                "supplier_id": supplier.id if supplier else None,
                "supplier_name": supplier.name if supplier else None,
                "supplier_is_preferred": (
                    relation.is_preferred if relation else False
                ),
                "purchase_price": purchase_price,
                "currency": currency,
                "minimum_order_quantity": minimum_order_quantity,
                "lead_time_days": (
                    relation.lead_time_days if relation else None
                ),
                "has_supplier": supplier is not None,
            })

    suggestions.sort(
        key=lambda item: (
            {"critical": 0, "high": 1, "normal": 2}[item["priority"]],
            item["product_name"].lower(),
            item["warehouse_name"].lower(),
        )
    )

    return {
        "total": len(suggestions),
        "critical_count": sum(
            1 for item in suggestions if item["priority"] == "critical"
        ),
        "without_supplier_count": sum(
            1 for item in suggestions if not item["has_supplier"]
        ),
        "items": suggestions,
    }
