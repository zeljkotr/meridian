from decimal import Decimal
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.api.deps import get_current_user
from app.models.inventory import (
    InventoryProduct,
    InventoryWarehouse,
    InventoryStockBalance,
    InventoryStockMovement,
    InventoryWarehouseZone,
    InventoryWarehouseBin,
    InventoryStockReservation,
    InventoryBinStockBalance,
)

router = APIRouter(prefix="/inventory", tags=["Inventory"])


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=120)
    description: str | None = None
    unit: str = Field(default="pcs", min_length=1, max_length=30)
    unit_cost: Decimal = Field(default=Decimal("0"), ge=0)
    reorder_level: Decimal = Field(default=Decimal("0"), ge=0)
    warehouse_id: int | None = Field(default=None, gt=0)


class ProductUpdate(BaseModel):
    sku: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=120)
    description: str | None = None
    unit: str = Field(min_length=1, max_length=30)
    unit_cost: Decimal = Field(ge=0)
    reorder_level: Decimal = Field(ge=0)
    is_active: bool = True
    warehouse_id: int | None = Field(default=None, gt=0)


class WarehouseCreate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=160)
    location: str | None = Field(default=None, max_length=255)


class WarehouseUpdate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=160)
    location: str | None = Field(default=None, max_length=255)


class ZoneCreate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None


class ZoneUpdate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None


class BinCreate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None


class BinUpdate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None


class ReservationCreate(BaseModel):
    product_id: int = Field(gt=0)
    warehouse_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0)
    reference: str | None = Field(default=None, max_length=120)
    notes: str | None = None
    expires_at: datetime | None = None


class ReservationConsume(BaseModel):
    quantity: Decimal | None = Field(default=None, gt=0)


class MovementCreate(BaseModel):
    product_id: int = Field(gt=0)
    movement_type: Literal["receipt", "issue", "transfer"]
    quantity: Decimal = Field(gt=0)
    source_warehouse_id: int | None = Field(default=None, gt=0)
    destination_warehouse_id: int | None = Field(default=None, gt=0)
    source_bin_id: int | None = Field(default=None, gt=0)
    destination_bin_id: int | None = Field(default=None, gt=0)
    reference: str | None = Field(default=None, max_length=120)
    notes: str | None = None


def _product_dict(item, db):
    selected_balance = (
        db.query(InventoryStockBalance.warehouse_id)
        .join(InventoryWarehouse, InventoryWarehouse.id == InventoryStockBalance.warehouse_id)
        .filter(
            InventoryStockBalance.owner_id == item.owner_id,
            InventoryStockBalance.product_id == item.id,
            InventoryWarehouse.is_active.is_(True),
        )
        .order_by(
            InventoryStockBalance.updated_at.desc(),
            InventoryStockBalance.id.desc(),
        )
        .first()
    )

    return {
        "id": item.id,
        "sku": item.sku,
        "name": item.name,
        "category": item.category,
        "description": item.description,
        "unit": item.unit,
        "unit_cost": float(item.unit_cost or 0),
        "reorder_level": float(item.reorder_level or 0),
        "is_active": item.is_active,
        "warehouse_id": selected_balance[0] if selected_balance else None,
    }


def _warehouse_dict(item):
    return {
        "id": item.id,
        "code": item.code,
        "name": item.name,
        "location": item.location,
        "is_active": item.is_active,
    }


def _get_product(db, owner_id, product_id):
    item = db.query(InventoryProduct).filter(
        InventoryProduct.id == product_id,
        InventoryProduct.owner_id == owner_id,
        InventoryProduct.is_active.is_(True),
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Product not found.")
    return item


def _get_warehouse(db, owner_id, warehouse_id):
    item = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.id == warehouse_id,
        InventoryWarehouse.owner_id == owner_id,
        InventoryWarehouse.is_active.is_(True),
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Warehouse not found.")
    return item


def _active_reserved_quantity(db, owner_id, product_id, warehouse_id, now=None):
    now = now or datetime.now(timezone.utc)
    total = db.query(func.coalesce(
        func.sum(
            InventoryStockReservation.quantity
            - InventoryStockReservation.consumed_quantity
        ),
        0,
    )).filter(
        InventoryStockReservation.owner_id == owner_id,
        InventoryStockReservation.product_id == product_id,
        InventoryStockReservation.warehouse_id == warehouse_id,
        InventoryStockReservation.status == "reserved",
        or_(
            InventoryStockReservation.expires_at.is_(None),
            InventoryStockReservation.expires_at > now,
        ),
    ).scalar()
    return Decimal(total or 0)


def _reservation_dict(item, now=None):
    now = now or datetime.now(timezone.utc)
    status = item.status
    if status == "reserved" and item.expires_at is not None:
        expires_at = item.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            status = "expired"

    return {
        "id": item.id,
        "product_id": item.product_id,
        "warehouse_id": item.warehouse_id,
        "quantity": float(item.quantity),
        "consumed_quantity": float(item.consumed_quantity or 0),
        "remaining_quantity": float(
            max(
                Decimal(item.quantity) - Decimal(item.consumed_quantity or 0),
                Decimal("0"),
            )
        ),
        "status": status,
        "reference": item.reference,
        "notes": item.notes,
        "expires_at": item.expires_at,
        "consumed_at": item.consumed_at,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def _get_reservation(db, owner_id, reservation_id, lock=False):
    query = db.query(InventoryStockReservation).filter(
        InventoryStockReservation.id == reservation_id,
        InventoryStockReservation.owner_id == owner_id,
    )
    if lock:
        query = query.with_for_update()
    item = query.first()
    if not item:
        raise HTTPException(status_code=404, detail="Stock reservation not found.")
    return item


@router.get("/dashboard")
def inventory_dashboard(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    owner_id = user.id

    products = db.query(func.count(InventoryProduct.id)).filter(
        InventoryProduct.owner_id == owner_id,
        InventoryProduct.is_active.is_(True),
    ).scalar() or 0

    warehouses = db.query(func.count(InventoryWarehouse.id)).filter(
        InventoryWarehouse.owner_id == owner_id,
        InventoryWarehouse.is_active.is_(True),
    ).scalar() or 0

    stock_rows = db.query(
        InventoryStockBalance.product_id,
        InventoryStockBalance.quantity,
        InventoryProduct.reorder_level,
        InventoryProduct.unit_cost,
    ).join(
        InventoryProduct,
        InventoryProduct.id == InventoryStockBalance.product_id,
    ).filter(
        InventoryStockBalance.owner_id == owner_id,
        InventoryProduct.owner_id == owner_id,
        InventoryProduct.is_active.is_(True),
    ).all()

    stock_value = Decimal("0")
    total_units = Decimal("0")
    low_stock_products = set()

    for product_id, quantity, reorder_level, unit_cost in stock_rows:
        quantity = Decimal(quantity or 0)
        reorder_level = Decimal(reorder_level or 0)
        unit_cost = Decimal(unit_cost or 0)
        total_units += quantity
        stock_value += quantity * unit_cost
        if reorder_level > 0 and quantity <= reorder_level:
            low_stock_products.add(product_id)

    return {
        "total_products": products,
        "stock_value": float(stock_value),
        "low_stock": len(low_stock_products),
        "warehouses": warehouses,
        "total_units": float(total_units),
    }


@router.get("/products")
def list_products(
    search: str | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    query = db.query(InventoryProduct).filter(
        InventoryProduct.owner_id == user.id,
        InventoryProduct.is_active.is_(True),
    )
    if search:
        term = f"%{search.strip()}%"
        query = query.filter(or_(
            InventoryProduct.sku.ilike(term),
            InventoryProduct.name.ilike(term),
            InventoryProduct.category.ilike(term),
        ))
    return [_product_dict(item, db) for item in query.order_by(InventoryProduct.name).all()]


@router.post("/products", status_code=201)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    warehouse = _get_warehouse(db, user.id, payload.warehouse_id) if payload.warehouse_id else None
    item = InventoryProduct(
        owner_id=user.id,
        sku=payload.sku.strip(),
        name=payload.name.strip(),
        category=payload.category,
        description=payload.description,
        unit=payload.unit.strip(),
        unit_cost=payload.unit_cost,
        reorder_level=payload.reorder_level,
    )
    db.add(item)
    try:
        db.flush()
        if warehouse:
            db.add(InventoryStockBalance(
                owner_id=user.id,
                product_id=item.id,
                warehouse_id=warehouse.id,
                quantity=Decimal("0"),
            ))
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A product with this SKU already exists.")
    return _product_dict(item, db)


@router.put("/products/{product_id}")
def update_product(
    product_id: int,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_product(db, user.id, product_id)

    whole_units = {"pcs", "piece", "pieces", "unit"}
    target_unit = payload.unit.strip().lower()
    current_unit = (item.unit or "").strip().lower()

    if target_unit in whole_units and current_unit not in whole_units:
        quantity_records = [
            (balance.quantity,)
            for balance in db.query(InventoryStockBalance).filter(
                InventoryStockBalance.owner_id == user.id,
                InventoryStockBalance.product_id == item.id,
            ).all()
        ]
        quantity_records += [
            (balance.quantity,)
            for balance in db.query(InventoryBinStockBalance).filter(
                InventoryBinStockBalance.owner_id == user.id,
                InventoryBinStockBalance.product_id == item.id,
            ).all()
        ]
        quantity_records += [
            (movement.quantity,)
            for movement in db.query(InventoryStockMovement).filter(
                InventoryStockMovement.owner_id == user.id,
                InventoryStockMovement.product_id == item.id,
            ).all()
        ]
        quantity_records += [
            (reservation.quantity, reservation.consumed_quantity)
            for reservation in db.query(InventoryStockReservation).filter(
                InventoryStockReservation.owner_id == user.id,
                InventoryStockReservation.product_id == item.id,
            ).all()
        ]

        has_fractional_quantity = any(
            Decimal(str(value or 0)) != Decimal(str(value or 0)).to_integral_value()
            for record in quantity_records
            for value in record
        )
        if has_fractional_quantity:
            raise HTTPException(
                status_code=409,
                detail="Cannot change this product to a whole-number unit while fractional stock history exists. Resolve the quantities first.",
            )

    item.sku = payload.sku.strip()
    item.name = payload.name.strip()
    item.category = payload.category.strip() if payload.category else None
    item.description = payload.description.strip() if payload.description else None
    item.unit = payload.unit.strip()
    item.unit_cost = payload.unit_cost
    item.reorder_level = payload.reorder_level
    item.is_active = payload.is_active

    try:
        if payload.warehouse_id is not None:
            warehouse = _get_warehouse(db, user.id, payload.warehouse_id)

            balances = db.query(InventoryStockBalance).filter(
                InventoryStockBalance.owner_id == user.id,
                InventoryStockBalance.product_id == item.id,
            ).all()

            selected = next(
                (balance for balance in balances if balance.warehouse_id == warehouse.id),
                None,
            )

            if selected is None:
                selected = InventoryStockBalance(
                    owner_id=user.id,
                    product_id=item.id,
                    warehouse_id=warehouse.id,
                    quantity=Decimal("0"),
                )
                db.add(selected)

            from sqlalchemy import func, text

            db.flush()

            db.query(InventoryStockBalance).filter(
                InventoryStockBalance.owner_id == user.id,
                InventoryStockBalance.product_id == item.id,
                InventoryStockBalance.id != selected.id,
            ).update(
                {InventoryStockBalance.updated_at: text("CURRENT_TIMESTAMP - INTERVAL '1 second'")},
                synchronize_session=False,
            )

            selected.updated_at = func.now()

        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A product with this SKU already exists.")

    return _product_dict(item, db)


@router.delete("/products/{product_id}", status_code=200)
def deactivate_product(
    product_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_product(db, user.id, product_id)
    item.is_active = False
    db.commit()
    return {"success": True, "id": item.id, "message": "Product deactivated."}


@router.get("/warehouses")
def list_warehouses(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    items = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.owner_id == user.id,
        InventoryWarehouse.is_active.is_(True),
    ).order_by(InventoryWarehouse.name).all()
    return [_warehouse_dict(item) for item in items]


@router.post("/warehouses", status_code=201)
def create_warehouse(
    payload: WarehouseCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = InventoryWarehouse(
        owner_id=user.id,
        code=payload.code.strip(),
        name=payload.name.strip(),
        location=payload.location,
    )
    db.add(item)
    try:
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A warehouse with this code already exists.")
    return _warehouse_dict(item)


@router.put("/warehouses/{warehouse_id}")
def update_warehouse(
    warehouse_id: int,
    payload: WarehouseUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_warehouse(db, user.id, warehouse_id)
    item.code = payload.code.strip()
    item.name = payload.name.strip()
    item.location = payload.location.strip() if payload.location else None

    try:
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A warehouse with this code already exists.")

    return _warehouse_dict(item)


@router.delete("/warehouses/{warehouse_id}", status_code=200)
def deactivate_warehouse(
    warehouse_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_warehouse(db, user.id, warehouse_id)
    item.is_active = False
    db.commit()
    return {"success": True, "id": item.id, "message": "Warehouse deactivated."}


@router.get("/stock")
def list_stock(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    rows = db.query(
        InventoryStockBalance,
        InventoryProduct,
        InventoryWarehouse,
    ).join(
        InventoryProduct,
        InventoryProduct.id == InventoryStockBalance.product_id,
    ).join(
        InventoryWarehouse,
        InventoryWarehouse.id == InventoryStockBalance.warehouse_id,
    ).filter(
        InventoryStockBalance.owner_id == user.id,
        InventoryProduct.owner_id == user.id,
        InventoryWarehouse.owner_id == user.id,
        InventoryProduct.is_active.is_(True),
        InventoryWarehouse.is_active.is_(True),
    ).order_by(InventoryProduct.name, InventoryWarehouse.name).all()

    return [{
        "product_id": product.id,
        "sku": product.sku,
        "product_name": product.name,
        "unit": product.unit,
        "unit_cost": float(product.unit_cost or 0),
        "reorder_level": float(product.reorder_level or 0),
        "warehouse_id": warehouse.id,
        "warehouse_code": warehouse.code,
        "warehouse_name": warehouse.name,
        "quantity": float(balance.quantity or 0),
    } for balance, product, warehouse in rows]


@router.get("/stock/availability")
def list_stock_availability(
    product_id: int | None = Query(default=None, gt=0),
    warehouse_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    now = datetime.now(timezone.utc)
    query = db.query(
        InventoryStockBalance,
        InventoryProduct,
        InventoryWarehouse,
    ).join(
        InventoryProduct,
        InventoryProduct.id == InventoryStockBalance.product_id,
    ).join(
        InventoryWarehouse,
        InventoryWarehouse.id == InventoryStockBalance.warehouse_id,
    ).filter(
        InventoryStockBalance.owner_id == user.id,
        InventoryProduct.owner_id == user.id,
        InventoryWarehouse.owner_id == user.id,
        InventoryProduct.is_active.is_(True),
        InventoryWarehouse.is_active.is_(True),
    )

    if product_id is not None:
        query = query.filter(InventoryStockBalance.product_id == product_id)
    if warehouse_id is not None:
        query = query.filter(InventoryStockBalance.warehouse_id == warehouse_id)

    rows = query.order_by(InventoryProduct.name, InventoryWarehouse.name).all()
    reserved_rows = db.query(
        InventoryStockReservation.product_id,
        InventoryStockReservation.warehouse_id,
        func.sum(
            InventoryStockReservation.quantity
            - InventoryStockReservation.consumed_quantity
        ),
    ).filter(
        InventoryStockReservation.owner_id == user.id,
        InventoryStockReservation.status == "reserved",
        or_(
            InventoryStockReservation.expires_at.is_(None),
            InventoryStockReservation.expires_at > now,
        ),
    ).group_by(
        InventoryStockReservation.product_id,
        InventoryStockReservation.warehouse_id,
    ).all()
    reserved_map = {
        (pid, wid): Decimal(total or 0)
        for pid, wid, total in reserved_rows
    }

    result = []
    for balance, product, warehouse in rows:
        on_hand = Decimal(balance.quantity or 0)
        reserved = reserved_map.get((product.id, warehouse.id), Decimal("0"))
        result.append({
            "product_id": product.id,
            "sku": product.sku,
            "product_name": product.name,
            "unit": product.unit,
            "warehouse_id": warehouse.id,
            "warehouse_code": warehouse.code,
            "warehouse_name": warehouse.name,
            "on_hand": float(on_hand),
            "reserved": float(reserved),
            "available": float(max(on_hand - reserved, Decimal("0"))),
        })
    return result


@router.get("/reservations")
def list_reservations(
    product_id: int | None = Query(default=None, gt=0),
    warehouse_id: int | None = Query(default=None, gt=0),
    status: Literal["reserved", "released", "consumed", "cancelled", "expired"] | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    query = db.query(InventoryStockReservation).filter(
        InventoryStockReservation.owner_id == user.id,
    )
    if product_id is not None:
        query = query.filter(InventoryStockReservation.product_id == product_id)
    if warehouse_id is not None:
        query = query.filter(InventoryStockReservation.warehouse_id == warehouse_id)
    if status is not None and status != "expired":
        query = query.filter(InventoryStockReservation.status == status)

    items = query.order_by(
        InventoryStockReservation.created_at.desc(),
        InventoryStockReservation.id.desc(),
    ).limit(limit).all()

    now = datetime.now(timezone.utc)
    result = [_reservation_dict(item, now) for item in items]
    if status == "expired":
        result = [item for item in result if item["status"] == "expired"]
    return result


@router.post("/reservations", status_code=201)
def create_reservation(
    payload: ReservationCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _whole_unit_product = db.query(InventoryProduct).filter(
        InventoryProduct.id == payload.product_id,
        InventoryProduct.owner_id == user.id,
    ).first()
    if (
        _whole_unit_product
        and (_whole_unit_product.unit or "").strip().lower() in {"pcs", "piece", "pieces", "unit"}
        and Decimal(str(payload.quantity)) != Decimal(str(payload.quantity)).to_integral_value()
    ):
        raise HTTPException(
            status_code=422,
            detail=f"Unit '{_whole_unit_product.unit}' accepts whole-number quantities only."
        )
    owner_id = user.id
    product = _get_product(db, owner_id, payload.product_id)
    warehouse = _get_warehouse(db, owner_id, payload.warehouse_id)
    now = datetime.now(timezone.utc)
    expires_at = payload.expires_at

    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            raise HTTPException(status_code=422, detail="Reservation expiry must be in the future.")

    try:
        balance = db.query(InventoryStockBalance).filter(
            InventoryStockBalance.owner_id == owner_id,
            InventoryStockBalance.product_id == product.id,
            InventoryStockBalance.warehouse_id == warehouse.id,
        ).with_for_update().first()

        if balance is None:
            raise HTTPException(status_code=409, detail="No stock is available in this warehouse.")

        on_hand = Decimal(balance.quantity or 0)
        reserved = _active_reserved_quantity(
            db, owner_id, product.id, warehouse.id, now
        )
        available = on_hand - reserved

        if payload.quantity > available:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Insufficient available stock.",
                    "on_hand": float(on_hand),
                    "reserved": float(reserved),
                    "available": float(max(available, Decimal("0"))),
                },
            )

        item = InventoryStockReservation(
            owner_id=owner_id,
            product_id=product.id,
            warehouse_id=warehouse.id,
            quantity=payload.quantity,
            status="reserved",
            reference=payload.reference,
            notes=payload.notes,
            expires_at=expires_at,
            actor_id=owner_id,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return _reservation_dict(item, now)

    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Reservation conflict. Please retry.")
    except Exception:
        db.rollback()
        raise


def _finish_reservation(db, user, reservation_id, target_status):
    item = _get_reservation(db, user.id, reservation_id, lock=True)
    now = datetime.now(timezone.utc)

    if item.status != "reserved":
        raise HTTPException(
            status_code=409,
            detail=f"Reservation cannot be {target_status}; current status is {item.status}.",
        )

    if item.expires_at is not None:
        expires_at = item.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            item.status = "expired"
            db.commit()
            raise HTTPException(status_code=409, detail="Reservation has expired.")

    item.status = target_status
    db.commit()
    db.refresh(item)
    return _reservation_dict(item, now)


@router.post("/reservations/{reservation_id}/release")
def release_reservation(
    reservation_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    try:
        return _finish_reservation(db, user, reservation_id, "released")
    except HTTPException:
        if db.is_active:
            db.rollback()
        raise


@router.post("/reservations/{reservation_id}/cancel")
def cancel_reservation(
    reservation_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    try:
        return _finish_reservation(db, user, reservation_id, "cancelled")
    except HTTPException:
        if db.is_active:
            db.rollback()
        raise


@router.post("/reservations/{reservation_id}/consume")
def consume_reservation(
    reservation_id: int,
    payload: ReservationConsume | None = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    try:
        # Read reservation identifiers first, then lock stock before reservation.
        probe = _get_reservation(db, user.id, reservation_id)
        balance = db.query(InventoryStockBalance).filter(
            InventoryStockBalance.owner_id == user.id,
            InventoryStockBalance.product_id == probe.product_id,
            InventoryStockBalance.warehouse_id == probe.warehouse_id,
        ).with_for_update().first()

        item = _get_reservation(db, user.id, reservation_id, lock=True)
        now = datetime.now(timezone.utc)

        if item.status != "reserved":
            raise HTTPException(
                status_code=409,
                detail=f"Reservation cannot be consumed; current status is {item.status}.",
            )

        if item.expires_at is not None:
            expires_at = item.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                item.status = "expired"
                db.commit()
                raise HTTPException(status_code=409, detail="Reservation has expired.")

        product = db.query(InventoryProduct).filter(
            InventoryProduct.id == item.product_id,
            InventoryProduct.owner_id == user.id,
        ).first()
        if product is None:
            raise HTTPException(status_code=404, detail="Product not found.")

        remaining = (
            Decimal(item.quantity)
            - Decimal(item.consumed_quantity or 0)
        )
        amount = payload.quantity if payload and payload.quantity is not None else remaining

        if amount > remaining:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Consumption quantity exceeds the remaining reservation.",
                    "remaining_quantity": float(remaining),
                },
            )

        if (
            (product.unit or "").strip().lower() in {"pcs", "piece", "pieces", "unit"}
            and amount != amount.to_integral_value()
        ):
            raise HTTPException(
                status_code=422,
                detail=f"Unit '{product.unit}' accepts whole-number quantities only.",
            )

        if amount <= 0:
            raise HTTPException(status_code=409, detail="No reserved quantity remains.")

        if balance is None or Decimal(balance.quantity or 0) < amount:
            raise HTTPException(status_code=409, detail="Reserved stock is no longer available.")

        balance.quantity = Decimal(balance.quantity) - amount
        item.consumed_quantity = Decimal(item.consumed_quantity or 0) + amount

        if item.consumed_quantity >= item.quantity:
            item.consumed_quantity = item.quantity
            item.status = "consumed"
            item.consumed_at = now

        movement = InventoryStockMovement(
            owner_id=user.id,
            product_id=item.product_id,
            movement_type="issue",
            quantity=amount,
            source_warehouse_id=item.warehouse_id,
            destination_warehouse_id=None,
            reference=item.reference or f"RES-{item.id}",
            notes=item.notes or "Stock issued from reservation.",
            actor_id=user.id,
        )
        db.add(movement)
        db.commit()
        db.refresh(item)
        db.refresh(movement)

    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Reservation consumption conflict. Please retry.")
    except Exception:
        db.rollback()
        raise

    return {
        "reservation": _reservation_dict(item, now),
        "movement_id": movement.id,
        "movement_type": movement.movement_type,
        "quantity": float(movement.quantity),
        "remaining_quantity": float(
            max(
                Decimal(item.quantity) - Decimal(item.consumed_quantity or 0),
                Decimal("0"),
            )
        ),
    }


@router.post("/movements", status_code=201)
def create_movement(
    payload: MovementCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    owner_id = user.id
    product = _get_product(db, owner_id, payload.product_id)
    quantity = Decimal(str(payload.quantity))

    if (
        (product.unit or "").strip().lower() in {"pcs", "piece", "pieces", "unit"}
        and quantity != quantity.to_integral_value()
    ):
        raise HTTPException(
            status_code=422,
            detail=f"Unit '{product.unit}' accepts whole-number quantities only.",
        )

    source = None
    destination = None

    if payload.movement_type == "receipt":
        if (
            payload.source_warehouse_id is not None
            or payload.destination_warehouse_id is None
            or payload.source_bin_id is not None
        ):
            raise HTTPException(
                status_code=422,
                detail="Receipt requires only a destination warehouse.",
            )
        destination = _get_warehouse(db, owner_id, payload.destination_warehouse_id)

    elif payload.movement_type == "issue":
        if (
            payload.destination_warehouse_id is not None
            or payload.source_warehouse_id is None
            or payload.destination_bin_id is not None
        ):
            raise HTTPException(
                status_code=422,
                detail="Issue requires only a source warehouse.",
            )
        source = _get_warehouse(db, owner_id, payload.source_warehouse_id)

    else:
        if not payload.source_warehouse_id or not payload.destination_warehouse_id:
            raise HTTPException(
                status_code=422,
                detail="Transfer requires source and destination warehouses.",
            )
        if (
            payload.source_warehouse_id == payload.destination_warehouse_id
            and payload.source_bin_id is None
            and payload.destination_bin_id is None
        ):
            raise HTTPException(
                status_code=422,
                detail="Source and destination warehouses must differ.",
            )
        source = _get_warehouse(db, owner_id, payload.source_warehouse_id)
        destination = _get_warehouse(db, owner_id, payload.destination_warehouse_id)

    try:
        source_bin = None
        destination_bin = None

        if source:
            source_bin = _resolve_movement_bin(
                db, owner_id, source.id, payload.source_bin_id
            )

        if destination:
            destination_bin = _resolve_movement_bin(
                db, owner_id, destination.id, payload.destination_bin_id
            )

        same_warehouse = bool(
            source and destination and source.id == destination.id
        )

        if same_warehouse and source_bin.id == destination_bin.id:
            raise HTTPException(
                status_code=422,
                detail="Source and destination bins must differ.",
            )

        source_balance = None
        if source:
            source_balance = db.query(InventoryStockBalance).filter(
                InventoryStockBalance.owner_id == owner_id,
                InventoryStockBalance.product_id == product.id,
                InventoryStockBalance.warehouse_id == source.id,
            ).with_for_update().first()

            if not source_balance:
                raise HTTPException(
                    status_code=409,
                    detail="Insufficient stock in the source warehouse.",
                )

            on_hand = Decimal(str(source_balance.quantity or 0))
            reserved = _active_reserved_quantity(
                db, owner_id, product.id, source.id
            )
            available = on_hand - reserved

            if quantity > available:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "Insufficient available stock.",
                        "on_hand": float(on_hand),
                        "reserved": float(reserved),
                        "available": float(max(available, Decimal("0"))),
                    },
                )

            source_bin_balance = db.query(InventoryBinStockBalance).filter(
                InventoryBinStockBalance.owner_id == owner_id,
                InventoryBinStockBalance.product_id == product.id,
                InventoryBinStockBalance.bin_id == source_bin.id,
            ).with_for_update().first()

            if (
                source_bin_balance is None
                or Decimal(str(source_bin_balance.quantity or 0)) < quantity
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Insufficient stock in the selected bin.",
                )

            source_bin_balance.quantity = (
                Decimal(str(source_bin_balance.quantity)) - quantity
            )

            if not same_warehouse:
                source_balance.quantity = on_hand - quantity

        if destination:
            destination_bin_balance = db.query(InventoryBinStockBalance).filter(
                InventoryBinStockBalance.owner_id == owner_id,
                InventoryBinStockBalance.product_id == product.id,
                InventoryBinStockBalance.bin_id == destination_bin.id,
            ).with_for_update().first()

            if destination_bin_balance:
                destination_bin_balance.quantity = (
                    Decimal(str(destination_bin_balance.quantity)) + quantity
                )
            else:
                db.add(InventoryBinStockBalance(
                    owner_id=owner_id,
                    product_id=product.id,
                    bin_id=destination_bin.id,
                    quantity=quantity,
                ))

            if not same_warehouse:
                destination_balance = db.query(InventoryStockBalance).filter(
                    InventoryStockBalance.owner_id == owner_id,
                    InventoryStockBalance.product_id == product.id,
                    InventoryStockBalance.warehouse_id == destination.id,
                ).with_for_update().first()

                if destination_balance:
                    destination_balance.quantity = (
                        Decimal(str(destination_balance.quantity)) + quantity
                    )
                else:
                    db.add(InventoryStockBalance(
                        owner_id=owner_id,
                        product_id=product.id,
                        warehouse_id=destination.id,
                        quantity=quantity,
                    ))

        movement = InventoryStockMovement(
            owner_id=owner_id,
            product_id=product.id,
            movement_type=payload.movement_type,
            quantity=quantity,
            source_warehouse_id=source.id if source else None,
            destination_warehouse_id=destination.id if destination else None,
            source_bin_id=source_bin.id if source_bin else None,
            destination_bin_id=destination_bin.id if destination_bin else None,
            reference=payload.reference,
            notes=payload.notes,
            actor_id=owner_id,
        )
        db.add(movement)
        db.commit()
        db.refresh(movement)

    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Stock update conflict. Please retry.",
        )
    except Exception:
        db.rollback()
        raise

    return {
        "id": movement.id,
        "product_id": movement.product_id,
        "movement_type": movement.movement_type,
        "quantity": float(movement.quantity),
        "source_warehouse_id": movement.source_warehouse_id,
        "destination_warehouse_id": movement.destination_warehouse_id,
        "source_bin_id": movement.source_bin_id,
        "destination_bin_id": movement.destination_bin_id,
        "reference": movement.reference,
        "notes": movement.notes,
        "created_at": movement.created_at,
    }


def _get_or_create_unassigned_bin(db, owner_id, warehouse_id):
    zone = db.query(InventoryWarehouseZone).filter(
        InventoryWarehouseZone.owner_id == owner_id,
        InventoryWarehouseZone.warehouse_id == warehouse_id,
        InventoryWarehouseZone.code == "UNASSIGNED",
    ).first()

    if zone is None:
        zone = InventoryWarehouseZone(
            owner_id=owner_id,
            warehouse_id=warehouse_id,
            code="UNASSIGNED",
            name="Unassigned",
            description="Default location for legacy and unassigned stock",
            is_active=True,
        )
        db.add(zone)
        db.flush()
    elif not zone.is_active:
        zone.is_active = True

    bin_item = db.query(InventoryWarehouseBin).filter(
        InventoryWarehouseBin.owner_id == owner_id,
        InventoryWarehouseBin.warehouse_id == warehouse_id,
        InventoryWarehouseBin.zone_id == zone.id,
        InventoryWarehouseBin.code == "UNASSIGNED",
    ).first()

    if bin_item is None:
        bin_item = InventoryWarehouseBin(
            owner_id=owner_id,
            warehouse_id=warehouse_id,
            zone_id=zone.id,
            code="UNASSIGNED",
            name="Unassigned",
            description="Default bin for legacy and unassigned stock",
            is_active=True,
        )
        db.add(bin_item)
        db.flush()
    elif not bin_item.is_active:
        bin_item.is_active = True

    return bin_item


def _resolve_movement_bin(db, owner_id, warehouse_id, bin_id):
    if bin_id is None:
        return _get_or_create_unassigned_bin(db, owner_id, warehouse_id)

    item = db.query(InventoryWarehouseBin).filter(
        InventoryWarehouseBin.id == bin_id,
        InventoryWarehouseBin.owner_id == owner_id,
        InventoryWarehouseBin.warehouse_id == warehouse_id,
        InventoryWarehouseBin.is_active.is_(True),
    ).first()

    if item is None:
        raise HTTPException(status_code=404, detail="Bin not found.")

    zone = db.query(InventoryWarehouseZone).filter(
        InventoryWarehouseZone.id == item.zone_id,
        InventoryWarehouseZone.owner_id == owner_id,
        InventoryWarehouseZone.warehouse_id == warehouse_id,
        InventoryWarehouseZone.is_active.is_(True),
    ).first()

    if zone is None:
        raise HTTPException(status_code=404, detail="Bin zone not found or inactive.")

    return item


@router.get("/warehouses/{warehouse_id}/bin-stock")
def list_warehouse_bin_stock(
    warehouse_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _get_warehouse(db, user.id, warehouse_id)

    rows = db.query(
        InventoryBinStockBalance,
        InventoryProduct,
        InventoryWarehouseBin,
        InventoryWarehouseZone,
    ).join(
        InventoryProduct,
        InventoryProduct.id == InventoryBinStockBalance.product_id,
    ).join(
        InventoryWarehouseBin,
        InventoryWarehouseBin.id == InventoryBinStockBalance.bin_id,
    ).join(
        InventoryWarehouseZone,
        InventoryWarehouseZone.id == InventoryWarehouseBin.zone_id,
    ).filter(
        InventoryBinStockBalance.owner_id == user.id,
        InventoryBinStockBalance.quantity > 0,
        InventoryWarehouseBin.warehouse_id == warehouse_id,
    ).order_by(
        InventoryWarehouseZone.code,
        InventoryWarehouseBin.code,
        InventoryProduct.name,
    ).all()

    return [{
        "product_id": balance.product_id,
        "product_name": product.name,
        "sku": product.sku,
        "warehouse_id": warehouse_id,
        "zone_id": zone.id,
        "zone_code": zone.code,
        "zone_name": zone.name,
        "bin_id": bin_item.id,
        "bin_code": bin_item.code,
        "bin_name": bin_item.name,
        "quantity": float(balance.quantity or 0),
    } for balance, product, bin_item, zone in rows]


@router.get("/movements")
def list_movements(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    rows = db.query(
        InventoryStockMovement,
        InventoryProduct.name.label("product_name"),
        InventoryProduct.sku.label("product_sku"),
    ).join(
        InventoryProduct,
        InventoryProduct.id == InventoryStockMovement.product_id,
    ).filter(
        InventoryStockMovement.owner_id == user.id,
    ).order_by(
        InventoryStockMovement.created_at.desc(),
        InventoryStockMovement.id.desc(),
    ).limit(limit).all()

    return [{
        "id": movement.id,
        "product_id": movement.product_id,
        "product_name": product_name,
        "product_sku": product_sku,
        "movement_type": movement.movement_type,
        "quantity": float(movement.quantity),
        "source_warehouse_id": movement.source_warehouse_id,
        "destination_warehouse_id": movement.destination_warehouse_id,
        "source_bin_id": movement.source_bin_id,
        "destination_bin_id": movement.destination_bin_id,
        "reference": movement.reference,
        "notes": movement.notes,
        "created_at": movement.created_at,
    } for movement, product_name, product_sku in rows]


# Warehouse zones and bin locations.
def _get_zone(db, owner_id, warehouse_id, zone_id):
    item = db.query(InventoryWarehouseZone).filter(
        InventoryWarehouseZone.id == zone_id,
        InventoryWarehouseZone.owner_id == owner_id,
        InventoryWarehouseZone.warehouse_id == warehouse_id,
        InventoryWarehouseZone.is_active.is_(True),
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Warehouse zone not found.")
    return item


def _get_bin(db, owner_id, warehouse_id, zone_id, bin_id):
    item = db.query(InventoryWarehouseBin).filter(
        InventoryWarehouseBin.id == bin_id,
        InventoryWarehouseBin.owner_id == owner_id,
        InventoryWarehouseBin.warehouse_id == warehouse_id,
        InventoryWarehouseBin.zone_id == zone_id,
        InventoryWarehouseBin.is_active.is_(True),
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Warehouse bin not found.")
    return item


def _zone_dict(item):
    return {
        "id": item.id,
        "warehouse_id": item.warehouse_id,
        "code": item.code,
        "name": item.name,
        "description": item.description,
        "is_active": item.is_active,
    }


def _bin_dict(item):
    return {
        "id": item.id,
        "warehouse_id": item.warehouse_id,
        "zone_id": item.zone_id,
        "code": item.code,
        "name": item.name,
        "description": item.description,
        "is_active": item.is_active,
    }


@router.get("/warehouses/{warehouse_id}/zones")
def list_warehouse_zones(
    warehouse_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _get_warehouse(db, user.id, warehouse_id)
    items = db.query(InventoryWarehouseZone).filter(
        InventoryWarehouseZone.owner_id == user.id,
        InventoryWarehouseZone.warehouse_id == warehouse_id,
        InventoryWarehouseZone.is_active.is_(True),
    ).order_by(InventoryWarehouseZone.code).all()
    return [_zone_dict(item) for item in items]


@router.post("/warehouses/{warehouse_id}/zones", status_code=201)
def create_warehouse_zone(
    warehouse_id: int,
    payload: ZoneCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _get_warehouse(db, user.id, warehouse_id)
    item = InventoryWarehouseZone(
        owner_id=user.id,
        warehouse_id=warehouse_id,
        code=payload.code.strip(),
        name=payload.name.strip(),
        description=payload.description.strip() if payload.description else None,
    )
    db.add(item)
    try:
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A zone with this code already exists in this warehouse.")
    return _zone_dict(item)


@router.put("/warehouses/{warehouse_id}/zones/{zone_id}")
def update_warehouse_zone(
    warehouse_id: int,
    zone_id: int,
    payload: ZoneUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_zone(db, user.id, warehouse_id, zone_id)
    item.code = payload.code.strip()
    item.name = payload.name.strip()
    item.description = payload.description.strip() if payload.description else None
    try:
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A zone with this code already exists in this warehouse.")
    return _zone_dict(item)


@router.delete("/warehouses/{warehouse_id}/zones/{zone_id}")
def deactivate_warehouse_zone(
    warehouse_id: int,
    zone_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_zone(db, user.id, warehouse_id, zone_id)
    occupied = db.query(InventoryBinStockBalance.id).join(
        InventoryWarehouseBin,
        InventoryWarehouseBin.id == InventoryBinStockBalance.bin_id,
    ).filter(
        InventoryBinStockBalance.owner_id == user.id,
        InventoryWarehouseBin.warehouse_id == warehouse_id,
        InventoryWarehouseBin.zone_id == zone_id,
        InventoryBinStockBalance.quantity > 0,
    ).first()
    if occupied:
        raise HTTPException(
            status_code=409,
            detail="Cannot deactivate a zone containing stock.",
        )
    item.is_active = False
    db.query(InventoryWarehouseBin).filter(
        InventoryWarehouseBin.owner_id == user.id,
        InventoryWarehouseBin.warehouse_id == warehouse_id,
        InventoryWarehouseBin.zone_id == zone_id,
    ).update({InventoryWarehouseBin.is_active: False}, synchronize_session=False)
    db.commit()
    return {"success": True, "id": item.id, "message": "Zone and its bins deactivated."}


@router.get("/warehouses/{warehouse_id}/bins")
def list_warehouse_bins(
    warehouse_id: int,
    zone_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _get_warehouse(db, user.id, warehouse_id)
    query = db.query(InventoryWarehouseBin).filter(
        InventoryWarehouseBin.owner_id == user.id,
        InventoryWarehouseBin.warehouse_id == warehouse_id,
        InventoryWarehouseBin.is_active.is_(True),
    )
    if zone_id is not None:
        _get_zone(db, user.id, warehouse_id, zone_id)
        query = query.filter(InventoryWarehouseBin.zone_id == zone_id)
    return [_bin_dict(item) for item in query.order_by(
        InventoryWarehouseBin.zone_id, InventoryWarehouseBin.code
    ).all()]


@router.post("/warehouses/{warehouse_id}/zones/{zone_id}/bins", status_code=201)
def create_warehouse_bin(
    warehouse_id: int,
    zone_id: int,
    payload: BinCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _get_zone(db, user.id, warehouse_id, zone_id)
    item = InventoryWarehouseBin(
        owner_id=user.id,
        warehouse_id=warehouse_id,
        zone_id=zone_id,
        code=payload.code.strip(),
        name=payload.name.strip(),
        description=payload.description.strip() if payload.description else None,
    )
    db.add(item)
    try:
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A bin with this code already exists in this zone.")
    return _bin_dict(item)


@router.put("/warehouses/{warehouse_id}/zones/{zone_id}/bins/{bin_id}")
def update_warehouse_bin(
    warehouse_id: int,
    zone_id: int,
    bin_id: int,
    payload: BinUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_bin(db, user.id, warehouse_id, zone_id, bin_id)
    item.code = payload.code.strip()
    item.name = payload.name.strip()
    item.description = payload.description.strip() if payload.description else None
    try:
        db.commit()
        db.refresh(item)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A bin with this code already exists in this zone.")
    return _bin_dict(item)


@router.delete("/warehouses/{warehouse_id}/zones/{zone_id}/bins/{bin_id}")
def deactivate_warehouse_bin(
    warehouse_id: int,
    zone_id: int,
    bin_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_bin(db, user.id, warehouse_id, zone_id, bin_id)
    occupied = db.query(InventoryBinStockBalance.id).filter(
        InventoryBinStockBalance.owner_id == user.id,
        InventoryBinStockBalance.bin_id == bin_id,
        InventoryBinStockBalance.quantity > 0,
    ).first()
    if occupied:
        raise HTTPException(
            status_code=409,
            detail="Cannot deactivate a bin containing stock.",
        )
    item.is_active = False
    db.commit()
    return {"success": True, "id": item.id, "message": "Bin deactivated."}
