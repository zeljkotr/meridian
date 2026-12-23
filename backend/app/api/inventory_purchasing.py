from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.database import get_db
from app.api.deps import get_current_user
from app.models.inventory import InventoryProduct, InventoryWarehouse
from app.models.supplier import InventorySupplier, InventoryProductSupplier
from app.models.purchase_order import InventoryPurchaseOrder, InventoryPurchaseOrderLine


router = APIRouter(prefix="/inventory", tags=["Inventory Purchasing"])


class PurchaseOrderLineInput(BaseModel):
    product_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal | None = Field(default=None, ge=0)
    notes: str | None = None


class PurchaseOrderCreate(BaseModel):
    supplier_id: int = Field(gt=0)
    warehouse_id: int = Field(gt=0)
    order_number: str | None = Field(default=None, max_length=80)
    order_date: date = Field(default_factory=date.today)
    expected_date: date | None = None
    currency: str = Field(default="RSD", min_length=3, max_length=3)
    notes: str | None = None
    lines: list[PurchaseOrderLineInput] = Field(min_length=1)


class PurchaseOrderStatusUpdate(BaseModel):
    status: str = Field(pattern="^(submitted|cancelled)$")


def _get_order(db, owner_id, order_id):
    item = db.query(InventoryPurchaseOrder).filter(
        InventoryPurchaseOrder.id == order_id,
        InventoryPurchaseOrder.owner_id == owner_id,
    ).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Purchase order not found.")
    return item


def _order_dict(db, item):
    supplier = db.query(InventorySupplier).filter(
        InventorySupplier.id == item.supplier_id,
        InventorySupplier.owner_id == item.owner_id,
    ).first()
    warehouse = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.id == item.warehouse_id,
        InventoryWarehouse.owner_id == item.owner_id,
    ).first()
    lines = db.query(InventoryPurchaseOrderLine).filter(
        InventoryPurchaseOrderLine.owner_id == item.owner_id,
        InventoryPurchaseOrderLine.purchase_order_id == item.id,
    ).order_by(InventoryPurchaseOrderLine.id).all()

    return {
        "id": item.id,
        "order_number": item.order_number,
        "supplier_id": item.supplier_id,
        "supplier_name": supplier.name if supplier else None,
        "warehouse_id": item.warehouse_id,
        "warehouse_name": warehouse.name if warehouse else None,
        "status": item.status,
        "order_date": item.order_date,
        "expected_date": item.expected_date,
        "currency": item.currency,
        "subtotal": float(item.subtotal),
        "total_amount": float(item.total_amount),
        "notes": item.notes,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "lines": [{
            "id": line.id,
            "product_id": line.product_id,
            "product_sku": db.query(InventoryProduct.sku).filter(
                InventoryProduct.id == line.product_id,
                InventoryProduct.owner_id == item.owner_id,
            ).scalar(),
            "product_name": db.query(InventoryProduct.name).filter(
                InventoryProduct.id == line.product_id,
                InventoryProduct.owner_id == item.owner_id,
            ).scalar(),
            "quantity": float(line.quantity),
            "received_quantity": float(line.received_quantity),
            "unit_price": float(line.unit_price),
            "line_total": float(line.line_total),
            "notes": line.notes,
        } for line in lines],
    }


@router.get("/purchase-orders")
def list_purchase_orders(
    status: str | None = Query(default=None, max_length=24),
    supplier_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    query = db.query(InventoryPurchaseOrder).filter(
        InventoryPurchaseOrder.owner_id == user.id
    )
    if status:
        query = query.filter(InventoryPurchaseOrder.status == status)
    if supplier_id:
        query = query.filter(InventoryPurchaseOrder.supplier_id == supplier_id)
    items = query.order_by(
        InventoryPurchaseOrder.order_date.desc(),
        InventoryPurchaseOrder.id.desc(),
    ).all()
    return [_order_dict(db, item) for item in items]


@router.get("/purchase-orders/{order_id}")
def get_purchase_order(
    order_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    return _order_dict(db, _get_order(db, user.id, order_id))


@router.post("/purchase-orders", status_code=201)
def create_purchase_order(
    payload: PurchaseOrderCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    supplier = db.query(InventorySupplier).filter(
        InventorySupplier.id == payload.supplier_id,
        InventorySupplier.owner_id == user.id,
        InventorySupplier.is_active.is_(True),
    ).first()
    if supplier is None:
        raise HTTPException(status_code=404, detail="Active supplier not found.")

    warehouse = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.id == payload.warehouse_id,
        InventoryWarehouse.owner_id == user.id,
        InventoryWarehouse.is_active.is_(True),
    ).first()
    if warehouse is None:
        raise HTTPException(status_code=404, detail="Active warehouse not found.")

    if payload.expected_date and payload.expected_date < payload.order_date:
        raise HTTPException(status_code=422, detail="Expected date cannot precede order date.")

    currency = payload.currency.strip().upper()
    if len(currency) != 3:
        raise HTTPException(status_code=422, detail="Currency must contain 3 characters.")

    order_number = (payload.order_number or "").strip()
    if not order_number:
        order_number = f"PO-{date.today():%Y%m%d}-{uuid4().hex[:6].upper()}"

    duplicate = db.query(InventoryPurchaseOrder.id).filter(
        InventoryPurchaseOrder.owner_id == user.id,
        InventoryPurchaseOrder.order_number == order_number,
    ).first()
    if duplicate:
        raise HTTPException(status_code=409, detail="Purchase order number already exists.")

    prepared = []
    subtotal = Decimal("0")
    for entry in payload.lines:
        product = db.query(InventoryProduct).filter(
            InventoryProduct.id == entry.product_id,
            InventoryProduct.owner_id == user.id,
            InventoryProduct.is_active.is_(True),
        ).first()
        if product is None:
            raise HTTPException(status_code=404, detail=f"Active product {entry.product_id} not found.")

        if product.unit.strip().lower() in {"pcs", "piece", "pieces", "unit"} and entry.quantity != entry.quantity.to_integral_value():
            raise HTTPException(status_code=422, detail=f"Product {product.sku} requires whole-number quantities.")

        relation = db.query(InventoryProductSupplier).filter(
            InventoryProductSupplier.owner_id == user.id,
            InventoryProductSupplier.product_id == product.id,
            InventoryProductSupplier.supplier_id == supplier.id,
        ).first()

        price = entry.unit_price
        if price is None:
            price = relation.purchase_price if relation and relation.purchase_price is not None else product.unit_cost
        price = Decimal(str(price))
        line_total = (entry.quantity * price).quantize(Decimal("0.0001"))
        subtotal += line_total
        prepared.append((product, entry, price, line_total))

    item = InventoryPurchaseOrder(
        owner_id=user.id,
        supplier_id=supplier.id,
        warehouse_id=warehouse.id,
        order_number=order_number,
        status="draft",
        order_date=payload.order_date,
        expected_date=payload.expected_date,
        currency=currency,
        subtotal=subtotal,
        total_amount=subtotal,
        notes=payload.notes,
        created_by=user.id,
    )
    db.add(item)
    try:
        db.flush()
        for product, entry, price, line_total in prepared:
            db.add(InventoryPurchaseOrderLine(
                owner_id=user.id,
                purchase_order_id=item.id,
                product_id=product.id,
                quantity=entry.quantity,
                received_quantity=Decimal("0"),
                unit_price=price,
                line_total=line_total,
                notes=entry.notes,
            ))
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Purchase order number already exists.",
        )
    except Exception:
        db.rollback()
        raise

    return _order_dict(db, item)


@router.patch("/purchase-orders/{order_id}/status")
def update_purchase_order_status(
    order_id: int,
    payload: PurchaseOrderStatusUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_order(db, user.id, order_id)
    if item.status != "draft":
        raise HTTPException(
            status_code=409,
            detail="Only draft purchase orders can be submitted or cancelled.",
        )
    item.status = payload.status
    db.commit()
    db.refresh(item)
    return _order_dict(db, item)


# GOODS RECEIVING API
@router.get("/goods-receipts")
def list_goods_receipts(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    from app.models.goods_receipt import InventoryGoodsReceipt, InventoryGoodsReceiptLine
    from app.models.purchase_order import InventoryPurchaseOrder
    from app.models.supplier import InventorySupplier
    from app.models.inventory import InventoryProduct, InventoryWarehouseBin

    receipts = (
        db.query(InventoryGoodsReceipt)
        .filter(InventoryGoodsReceipt.owner_id == user.id)
        .order_by(InventoryGoodsReceipt.received_date.desc(), InventoryGoodsReceipt.id.desc())
        .all()
    )
    result = []
    for receipt in receipts:
        order = db.query(InventoryPurchaseOrder).filter(
            InventoryPurchaseOrder.id == receipt.purchase_order_id,
            InventoryPurchaseOrder.owner_id == user.id,
        ).first()
        supplier = db.query(InventorySupplier).filter(
            InventorySupplier.id == order.supplier_id,
            InventorySupplier.owner_id == user.id,
        ).first() if order else None
        lines = db.query(InventoryGoodsReceiptLine).filter(
            InventoryGoodsReceiptLine.goods_receipt_id == receipt.id,
            InventoryGoodsReceiptLine.owner_id == user.id,
        ).all()
        result.append({
            "id": receipt.id,
            "receipt_number": receipt.receipt_number,
            "purchase_order_id": receipt.purchase_order_id,
            "order_number": order.order_number if order else None,
            "supplier_name": supplier.name if supplier else None,
            "received_date": receipt.received_date.isoformat(),
            "supplier_reference": receipt.supplier_reference,
            "notes": receipt.notes,
            "lines": [{
                "product_id": line.product_id,
                "quantity": float(line.quantity),
                "bin_id": line.bin_id,
            } for line in lines],
        })
    return result


@router.post("/goods-receipts", status_code=201)
def create_goods_receipt(
    payload: dict,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    from decimal import Decimal, InvalidOperation
    from datetime import date
    from sqlalchemy.exc import IntegrityError
    from fastapi import HTTPException
    from app.models.goods_receipt import InventoryGoodsReceipt, InventoryGoodsReceiptLine
    from app.models.purchase_order import InventoryPurchaseOrder, InventoryPurchaseOrderLine
    from app.models.inventory import (
        InventoryProduct, InventoryWarehouse, InventoryWarehouseZone,
        InventoryWarehouseBin, InventoryStockBalance,
        InventoryBinStockBalance, InventoryStockMovement,
    )

    owner_id = user.id
    try:
        order_id = int(payload.get("purchase_order_id"))
        order = db.query(InventoryPurchaseOrder).filter(
            InventoryPurchaseOrder.id == order_id,
            InventoryPurchaseOrder.owner_id == owner_id,
        ).with_for_update().first()

        if order is None:
            raise HTTPException(status_code=404, detail="Purchase order not found.")
        if order.status not in {"submitted", "partially_received"}:
            raise HTTPException(
                status_code=409,
                detail="Only submitted or partially received orders can be received.",
            )

        warehouse = db.query(InventoryWarehouse).filter(
            InventoryWarehouse.id == order.warehouse_id,
            InventoryWarehouse.owner_id == owner_id,
            InventoryWarehouse.is_active.is_(True),
        ).first()
        if warehouse is None:
            raise HTTPException(status_code=409, detail="Purchase order warehouse is unavailable.")

        raw_lines = payload.get("lines")
        if not isinstance(raw_lines, list) or not raw_lines:
            raise HTTPException(status_code=422, detail="At least one receipt line is required.")

        receipt_date = date.fromisoformat(payload["received_date"]) if payload.get("received_date") else date.today()

        receipt = InventoryGoodsReceipt(
            owner_id=owner_id,
            purchase_order_id=order.id,
            warehouse_id=order.warehouse_id,
            receipt_number="PENDING",
            received_date=receipt_date,
            supplier_reference=(payload.get("supplier_reference") or "").strip() or None,
            notes=(payload.get("notes") or "").strip() or None,
            created_by=owner_id,
        )
        db.add(receipt)
        db.flush()
        receipt.receipt_number = f"GR-{receipt_date:%Y%m%d}-{receipt.id:06d}"

        seen = set()
        for item in raw_lines:
            line_id = int(item.get("purchase_order_line_id"))
            if line_id in seen:
                raise HTTPException(status_code=422, detail="Duplicate purchase order line in receipt.")
            seen.add(line_id)

            order_line = db.query(InventoryPurchaseOrderLine).filter(
                InventoryPurchaseOrderLine.id == line_id,
                InventoryPurchaseOrderLine.purchase_order_id == order.id,
                InventoryPurchaseOrderLine.owner_id == owner_id,
            ).with_for_update().first()
            if order_line is None:
                raise HTTPException(status_code=404, detail="Purchase order line not found.")

            try:
                quantity = Decimal(str(item.get("quantity")))
            except (InvalidOperation, TypeError):
                raise HTTPException(status_code=422, detail="Invalid receipt quantity.")
            if not quantity.is_finite() or quantity <= 0:
                raise HTTPException(status_code=422, detail="Receipt quantity must be greater than zero.")

            product = db.query(InventoryProduct).filter(
                InventoryProduct.id == order_line.product_id,
                InventoryProduct.owner_id == owner_id,
            ).first()
            if product is None:
                raise HTTPException(status_code=404, detail="Product not found.")

            if (product.unit or "").strip().lower() in {"pcs", "piece", "pieces", "unit"} and quantity != quantity.to_integral_value():
                raise HTTPException(status_code=422, detail=f"Unit '{product.unit}' accepts whole-number quantities only.")

            remaining = Decimal(str(order_line.quantity)) - Decimal(str(order_line.received_quantity or 0))
            if quantity > remaining:
                raise HTTPException(
                    status_code=409,
                    detail=f"Receipt quantity exceeds remaining quantity for {product.sku}. Remaining: {remaining}.",
                )

            bin_id = item.get("bin_id")
            if bin_id:
                bin_item = db.query(InventoryWarehouseBin).filter(
                    InventoryWarehouseBin.id == int(bin_id),
                    InventoryWarehouseBin.owner_id == owner_id,
                    InventoryWarehouseBin.warehouse_id == order.warehouse_id,
                    InventoryWarehouseBin.is_active.is_(True),
                ).first()
                if bin_item is None:
                    raise HTTPException(status_code=404, detail="Selected bin is not active in the purchase order warehouse.")
                zone = db.query(InventoryWarehouseZone).filter(
                    InventoryWarehouseZone.id == bin_item.zone_id,
                    InventoryWarehouseZone.owner_id == owner_id,
                    InventoryWarehouseZone.is_active.is_(True),
                ).first()
                if zone is None:
                    raise HTTPException(status_code=404, detail="Selected bin zone is inactive.")
            else:
                zone = db.query(InventoryWarehouseZone).filter(
                    InventoryWarehouseZone.owner_id == owner_id,
                    InventoryWarehouseZone.warehouse_id == order.warehouse_id,
                    InventoryWarehouseZone.code == "UNASSIGNED",
                ).first()
                if zone is None:
                    zone = InventoryWarehouseZone(
                        owner_id=owner_id, warehouse_id=order.warehouse_id,
                        code="UNASSIGNED", name="Unassigned", is_active=True,
                    )
                    db.add(zone)
                    db.flush()
                bin_item = db.query(InventoryWarehouseBin).filter(
                    InventoryWarehouseBin.owner_id == owner_id,
                    InventoryWarehouseBin.warehouse_id == order.warehouse_id,
                    InventoryWarehouseBin.zone_id == zone.id,
                    InventoryWarehouseBin.code == "UNASSIGNED",
                ).first()
                if bin_item is None:
                    bin_item = InventoryWarehouseBin(
                        owner_id=owner_id, warehouse_id=order.warehouse_id,
                        zone_id=zone.id, code="UNASSIGNED",
                        name="Unassigned", is_active=True,
                    )
                    db.add(bin_item)
                    db.flush()

            order_line.received_quantity = Decimal(str(order_line.received_quantity or 0)) + quantity

            warehouse_balance = db.query(InventoryStockBalance).filter(
                InventoryStockBalance.owner_id == owner_id,
                InventoryStockBalance.product_id == product.id,
                InventoryStockBalance.warehouse_id == order.warehouse_id,
            ).with_for_update().first()
            if warehouse_balance:
                warehouse_balance.quantity = Decimal(str(warehouse_balance.quantity or 0)) + quantity
            else:
                db.add(InventoryStockBalance(
                    owner_id=owner_id, product_id=product.id,
                    warehouse_id=order.warehouse_id, quantity=quantity,
                ))

            bin_balance = db.query(InventoryBinStockBalance).filter(
                InventoryBinStockBalance.owner_id == owner_id,
                InventoryBinStockBalance.product_id == product.id,
                InventoryBinStockBalance.bin_id == bin_item.id,
            ).with_for_update().first()
            if bin_balance:
                bin_balance.quantity = Decimal(str(bin_balance.quantity or 0)) + quantity
            else:
                db.add(InventoryBinStockBalance(
                    owner_id=owner_id, product_id=product.id,
                    bin_id=bin_item.id, quantity=quantity,
                ))

            db.add(InventoryGoodsReceiptLine(
                owner_id=owner_id,
                goods_receipt_id=receipt.id,
                purchase_order_line_id=order_line.id,
                product_id=product.id,
                bin_id=bin_item.id,
                quantity=quantity,
                notes=(item.get("notes") or "").strip() or None,
            ))
            db.add(InventoryStockMovement(
                owner_id=owner_id,
                product_id=product.id,
                movement_type="receipt",
                quantity=quantity,
                source_warehouse_id=None,
                destination_warehouse_id=order.warehouse_id,
                source_bin_id=None,
                destination_bin_id=bin_item.id,
                reference=receipt.receipt_number,
                notes=f"Goods receipt against {order.order_number}",
                actor_id=owner_id,
            ))

        db.flush()
        all_lines = db.query(InventoryPurchaseOrderLine).filter(
            InventoryPurchaseOrderLine.purchase_order_id == order.id,
            InventoryPurchaseOrderLine.owner_id == owner_id,
        ).all()
        order.status = (
            "received"
            if all(Decimal(str(line.received_quantity or 0)) >= Decimal(str(line.quantity)) for line in all_lines)
            else "partially_received"
        )

        db.commit()
        return {
            "id": receipt.id,
            "receipt_number": receipt.receipt_number,
            "purchase_order_id": order.id,
            "order_number": order.order_number,
            "status": order.status,
            "received_date": receipt.received_date.isoformat(),
        }

    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError, KeyError):
        db.rollback()
        raise HTTPException(status_code=422, detail="Invalid goods receipt data.")
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Goods receipt could not be saved due to a data conflict.")
    except Exception:
        db.rollback()
        raise


@router.get("/purchase-orders/{order_id}/receivable")
def get_receivable_purchase_order(
    order_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    from decimal import Decimal
    from app.models.purchase_order import InventoryPurchaseOrder, InventoryPurchaseOrderLine
    from app.models.inventory import InventoryProduct, InventoryWarehouseBin

    order = db.query(InventoryPurchaseOrder).filter(
        InventoryPurchaseOrder.id == order_id,
        InventoryPurchaseOrder.owner_id == user.id,
    ).first()
    if order is None:
        raise HTTPException(status_code=404, detail="Purchase order not found.")
    if order.status not in {"submitted", "partially_received"}:
        raise HTTPException(status_code=409, detail="Purchase order is not available for receiving.")

    lines = db.query(InventoryPurchaseOrderLine).filter(
        InventoryPurchaseOrderLine.purchase_order_id == order.id,
        InventoryPurchaseOrderLine.owner_id == user.id,
    ).all()
    return {
        "id": order.id,
        "order_number": order.order_number,
        "warehouse_id": order.warehouse_id,
        "status": order.status,
        "lines": [{
            "purchase_order_line_id": line.id,
            "product_id": line.product_id,
            "product_sku": (db.query(InventoryProduct.sku).filter(InventoryProduct.id == line.product_id).scalar() or ""),
            "product_name": (db.query(InventoryProduct.name).filter(InventoryProduct.id == line.product_id).scalar() or ""),
            "unit": (db.query(InventoryProduct.unit).filter(InventoryProduct.id == line.product_id).scalar() or ""),
            "ordered_quantity": float(line.quantity),
            "received_quantity": float(line.received_quantity or 0),
            "remaining_quantity": float(Decimal(str(line.quantity)) - Decimal(str(line.received_quantity or 0))),
        } for line in lines],
    }
