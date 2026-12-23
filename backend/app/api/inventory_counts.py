from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.api.deps import get_current_user
from app.models.inventory import (
    InventoryProduct,
    InventoryWarehouse,
    InventoryWarehouseZone,
    InventoryWarehouseBin,
    InventoryStockBalance,
    InventoryBinStockBalance,
    InventoryStockMovement,
    InventoryStockReservation,
)
from app.models.stock_count import (
    InventoryStockCount,
    InventoryStockCountLine,
)

router = APIRouter(
    prefix="/inventory/stock-counts",
    tags=["Inventory Stock Counts"],
)


class StockCountCreate(BaseModel):
    warehouse_id: int = Field(gt=0)
    zone_id: int | None = Field(default=None, gt=0)
    bin_id: int | None = Field(default=None, gt=0)
    count_date: date = Field(default_factory=date.today)
    notes: str | None = None


class StockCountLineUpdate(BaseModel):
    counted_quantity: Decimal = Field(ge=0)
    notes: str | None = None


def _get_count(db, owner_id, count_id, lock=False):
    query = db.query(InventoryStockCount).filter(
        InventoryStockCount.id == count_id,
        InventoryStockCount.owner_id == owner_id,
    )
    if lock:
        query = query.with_for_update()

    item = query.first()
    if item is None:
        raise HTTPException(status_code=404, detail="Stock count not found.")
    return item


def _get_line(db, owner_id, count_id, line_id, lock=False):
    query = db.query(InventoryStockCountLine).filter(
        InventoryStockCountLine.id == line_id,
        InventoryStockCountLine.stock_count_id == count_id,
        InventoryStockCountLine.owner_id == owner_id,
    )
    if lock:
        query = query.with_for_update()

    item = query.first()
    if item is None:
        raise HTTPException(status_code=404, detail="Stock count line not found.")
    return item


def _active_reserved_quantity(db, owner_id, product_id, warehouse_id):
    now = datetime.now(timezone.utc)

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

    return Decimal(str(total or 0))


def _validate_quantity(product, quantity):
    if (
        (product.unit or "").strip().lower()
        in {"pcs", "piece", "pieces", "unit"}
        and quantity != quantity.to_integral_value()
    ):
        raise HTTPException(
            status_code=422,
            detail=f"Unit '{product.unit}' accepts whole-number quantities only.",
        )


def _line_dict(db, line):
    product = db.query(InventoryProduct).filter(
        InventoryProduct.id == line.product_id,
        InventoryProduct.owner_id == line.owner_id,
    ).first()

    bin_item = db.query(InventoryWarehouseBin).filter(
        InventoryWarehouseBin.id == line.bin_id,
        InventoryWarehouseBin.owner_id == line.owner_id,
    ).first()

    zone = None
    if bin_item:
        zone = db.query(InventoryWarehouseZone).filter(
            InventoryWarehouseZone.id == bin_item.zone_id,
            InventoryWarehouseZone.owner_id == line.owner_id,
        ).first()

    return {
        "id": line.id,
        "product_id": line.product_id,
        "product_sku": product.sku if product else None,
        "product_name": product.name if product else None,
        "unit": product.unit if product else None,
        "bin_id": line.bin_id,
        "bin_code": bin_item.code if bin_item else None,
        "bin_name": bin_item.name if bin_item else None,
        "zone_id": zone.id if zone else None,
        "zone_code": zone.code if zone else None,
        "system_quantity": float(line.system_quantity),
        "counted_quantity": (
            float(line.counted_quantity)
            if line.counted_quantity is not None else None
        ),
        "variance": (
            float(line.variance) if line.variance is not None else None
        ),
        "notes": line.notes,
        "counted_at": line.counted_at,
    }


def _count_dict(db, item, include_lines=True):
    warehouse = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.id == item.warehouse_id,
        InventoryWarehouse.owner_id == item.owner_id,
    ).first()

    result = {
        "id": item.id,
        "count_number": item.count_number,
        "warehouse_id": item.warehouse_id,
        "warehouse_name": warehouse.name if warehouse else None,
        "zone_id": item.zone_id,
        "bin_id": item.bin_id,
        "count_date": item.count_date,
        "status": item.status,
        "notes": item.notes,
        "created_by": item.created_by,
        "approved_by": item.approved_by,
        "approved_at": item.approved_at,
        "posted_by": item.posted_by,
        "posted_at": item.posted_at,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }

    if include_lines:
        lines = db.query(InventoryStockCountLine).filter(
            InventoryStockCountLine.owner_id == item.owner_id,
            InventoryStockCountLine.stock_count_id == item.id,
        ).order_by(InventoryStockCountLine.id).all()

        result["lines"] = [_line_dict(db, line) for line in lines]
        result["total_lines"] = len(lines)
        result["counted_lines"] = sum(
            1 for line in lines if line.counted_quantity is not None
        )
        result["total_variance"] = float(sum(
            (
                Decimal(str(line.variance or 0))
                for line in lines
            ),
            Decimal("0"),
        ))

    return result


@router.get("")
def list_stock_counts(
    status: str | None = Query(default=None, max_length=24),
    warehouse_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    query = db.query(InventoryStockCount).filter(
        InventoryStockCount.owner_id == user.id
    )

    if status:
        query = query.filter(InventoryStockCount.status == status)
    if warehouse_id:
        query = query.filter(
            InventoryStockCount.warehouse_id == warehouse_id
        )

    items = query.order_by(
        InventoryStockCount.count_date.desc(),
        InventoryStockCount.id.desc(),
    ).all()

    return [
        _count_dict(db, item, include_lines=False)
        for item in items
    ]


@router.post("", status_code=201)
def create_stock_count(
    payload: StockCountCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    owner_id = user.id

    warehouse = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.id == payload.warehouse_id,
        InventoryWarehouse.owner_id == owner_id,
        InventoryWarehouse.is_active.is_(True),
    ).first()

    if warehouse is None:
        raise HTTPException(status_code=404, detail="Active warehouse not found.")

    selected_zone_id = payload.zone_id

    if payload.zone_id:
        zone = db.query(InventoryWarehouseZone).filter(
            InventoryWarehouseZone.id == payload.zone_id,
            InventoryWarehouseZone.owner_id == owner_id,
            InventoryWarehouseZone.warehouse_id == warehouse.id,
            InventoryWarehouseZone.is_active.is_(True),
        ).first()

        if zone is None:
            raise HTTPException(status_code=404, detail="Active warehouse zone not found.")

    if payload.bin_id:
        bin_item = db.query(InventoryWarehouseBin).filter(
            InventoryWarehouseBin.id == payload.bin_id,
            InventoryWarehouseBin.owner_id == owner_id,
            InventoryWarehouseBin.warehouse_id == warehouse.id,
            InventoryWarehouseBin.is_active.is_(True),
        ).first()

        if bin_item is None:
            raise HTTPException(status_code=404, detail="Active warehouse bin not found.")

        if payload.zone_id and bin_item.zone_id != payload.zone_id:
            raise HTTPException(
                status_code=422,
                detail="Selected bin does not belong to the selected zone.",
            )

        selected_zone_id = bin_item.zone_id

    bins_query = db.query(InventoryWarehouseBin).filter(
        InventoryWarehouseBin.owner_id == owner_id,
        InventoryWarehouseBin.warehouse_id == warehouse.id,
        InventoryWarehouseBin.is_active.is_(True),
    )

    if payload.bin_id:
        bins_query = bins_query.filter(
            InventoryWarehouseBin.id == payload.bin_id
        )
    elif selected_zone_id:
        bins_query = bins_query.filter(
            InventoryWarehouseBin.zone_id == selected_zone_id
        )

    bins = bins_query.order_by(InventoryWarehouseBin.id).all()

    if not bins:
        raise HTTPException(
            status_code=409,
            detail="No active bins found in the selected scope.",
        )

    products = db.query(InventoryProduct).filter(
        InventoryProduct.owner_id == owner_id,
        InventoryProduct.is_active.is_(True),
    ).order_by(InventoryProduct.sku).all()

    if not products:
        raise HTTPException(status_code=409, detail="No active products found.")

    item = InventoryStockCount(
        owner_id=owner_id,
        warehouse_id=warehouse.id,
        zone_id=selected_zone_id,
        bin_id=payload.bin_id,
        count_number=f"SC-{date.today():%Y%m%d}-{uuid4().hex[:6].upper()}",
        count_date=payload.count_date,
        status="draft",
        notes=payload.notes,
        created_by=owner_id,
    )

    try:
        db.add(item)
        db.flush()

        bin_ids = [entry.id for entry in bins]
        product_ids = [entry.id for entry in products]

        balances = db.query(InventoryBinStockBalance).filter(
            InventoryBinStockBalance.owner_id == owner_id,
            InventoryBinStockBalance.bin_id.in_(bin_ids),
            InventoryBinStockBalance.product_id.in_(product_ids),
        ).all()

        balance_map = {
            (balance.product_id, balance.bin_id): Decimal(
                str(balance.quantity or 0)
            )
            for balance in balances
        }

        for product in products:
            for bin_item in bins:
                db.add(InventoryStockCountLine(
                    owner_id=owner_id,
                    stock_count_id=item.id,
                    product_id=product.id,
                    bin_id=bin_item.id,
                    system_quantity=balance_map.get(
                        (product.id, bin_item.id),
                        Decimal("0"),
                    ),
                ))

        db.commit()
        db.refresh(item)

    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Could not create stock count. Please retry.",
        )

    return _count_dict(db, item)


@router.get("/{count_id}")
def get_stock_count(
    count_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    return _count_dict(db, _get_count(db, user.id, count_id))


@router.patch("/{count_id}/lines/{line_id}")
def update_stock_count_line(
    count_id: int,
    line_id: int,
    payload: StockCountLineUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    try:
        item = _get_count(db, user.id, count_id, lock=True)

        if item.status not in {"draft", "in_progress"}:
            raise HTTPException(
                status_code=409,
                detail="Only draft or in-progress counts can be edited.",
            )

        line = _get_line(db, user.id, count_id, line_id, lock=True)

        product = db.query(InventoryProduct).filter(
            InventoryProduct.id == line.product_id,
            InventoryProduct.owner_id == user.id,
        ).first()

        if product is None:
            raise HTTPException(status_code=404, detail="Product not found.")

        quantity = Decimal(str(payload.counted_quantity))
        _validate_quantity(product, quantity)

        line.counted_quantity = quantity
        line.variance = quantity - Decimal(str(line.system_quantity))
        line.notes = payload.notes
        line.counted_by = user.id
        line.counted_at = datetime.now(timezone.utc)
        item.status = "in_progress"

        db.commit()
        db.refresh(line)

    except HTTPException:
        db.rollback()
        raise

    return _line_dict(db, line)


@router.post("/{count_id}/submit")
def submit_stock_count(
    count_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_count(db, user.id, count_id, lock=True)

    if item.status not in {"draft", "in_progress"}:
        raise HTTPException(status_code=409, detail="Count cannot be submitted in its current status.")

    total_lines = db.query(func.count(InventoryStockCountLine.id)).filter(
        InventoryStockCountLine.owner_id == user.id,
        InventoryStockCountLine.stock_count_id == item.id,
    ).scalar() or 0

    uncounted = db.query(func.count(InventoryStockCountLine.id)).filter(
        InventoryStockCountLine.owner_id == user.id,
        InventoryStockCountLine.stock_count_id == item.id,
        InventoryStockCountLine.counted_quantity.is_(None),
    ).scalar() or 0

    if total_lines == 0 or uncounted:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Every count line must have a physical quantity.",
                "total_lines": total_lines,
                "uncounted_lines": uncounted,
            },
        )

    item.status = "review"
    db.commit()
    db.refresh(item)

    return _count_dict(db, item)


@router.post("/{count_id}/approve")
def approve_stock_count(
    count_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_count(db, user.id, count_id, lock=True)

    if item.status != "review":
        raise HTTPException(status_code=409, detail="Only counts in review can be approved.")

    item.status = "approved"
    item.approved_by = user.id
    item.approved_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(item)

    return _count_dict(db, item)


@router.post("/{count_id}/post")
def post_stock_count(
    count_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_count(db, user.id, count_id, lock=True)

    if item.status != "approved":
        raise HTTPException(status_code=409, detail="Only approved counts can be posted.")

    lines = db.query(InventoryStockCountLine).filter(
        InventoryStockCountLine.owner_id == user.id,
        InventoryStockCountLine.stock_count_id == item.id,
    ).order_by(
        InventoryStockCountLine.product_id,
        InventoryStockCountLine.bin_id,
    ).with_for_update().all()

    if not lines or any(line.counted_quantity is None for line in lines):
        raise HTTPException(status_code=409, detail="Count is incomplete.")

    try:
        product_deltas = {}
        prepared = []

        # Verify the bin-level snapshot before applying any adjustment.
        for line in lines:
            product = db.query(InventoryProduct).filter(
                InventoryProduct.id == line.product_id,
                InventoryProduct.owner_id == user.id,
            ).first()

            if product is None:
                raise HTTPException(status_code=404, detail="Counted product no longer exists.")

            counted = Decimal(str(line.counted_quantity))
            _validate_quantity(product, counted)

            bin_balance = db.query(InventoryBinStockBalance).filter(
                InventoryBinStockBalance.owner_id == user.id,
                InventoryBinStockBalance.product_id == line.product_id,
                InventoryBinStockBalance.bin_id == line.bin_id,
            ).with_for_update().first()

            current = (
                Decimal(str(bin_balance.quantity or 0))
                if bin_balance else Decimal("0")
            )
            snapshot = Decimal(str(line.system_quantity))

            if current != snapshot:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "Stock changed after the count snapshot. A new count is required.",
                        "product_id": line.product_id,
                        "bin_id": line.bin_id,
                        "snapshot_quantity": float(snapshot),
                        "current_quantity": float(current),
                    },
                )

            delta = counted - current
            product_deltas[line.product_id] = (
                product_deltas.get(line.product_id, Decimal("0")) + delta
            )
            prepared.append((line, product, bin_balance, counted, delta))

        # Lock and validate warehouse totals and active reservations.
        for product_id, delta in sorted(product_deltas.items()):
            warehouse_balance = db.query(InventoryStockBalance).filter(
                InventoryStockBalance.owner_id == user.id,
                InventoryStockBalance.product_id == product_id,
                InventoryStockBalance.warehouse_id == item.warehouse_id,
            ).with_for_update().first()

            warehouse_current = (
                Decimal(str(warehouse_balance.quantity or 0))
                if warehouse_balance else Decimal("0")
            )
            warehouse_new = warehouse_current + delta

            if warehouse_new < 0:
                raise HTTPException(
                    status_code=409,
                    detail="Stock count would produce a negative warehouse balance.",
                )

            reserved = _active_reserved_quantity(
                db, user.id, product_id, item.warehouse_id
            )

            if warehouse_new < reserved:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "Counted stock would fall below active reservations.",
                        "product_id": product_id,
                        "warehouse_quantity": float(warehouse_new),
                        "reserved_quantity": float(reserved),
                    },
                )

            if warehouse_balance:
                warehouse_balance.quantity = warehouse_new
            else:
                db.add(InventoryStockBalance(
                    owner_id=user.id,
                    product_id=product_id,
                    warehouse_id=item.warehouse_id,
                    quantity=warehouse_new,
                ))

        # Apply bin balances and record auditable adjustment movements.
        for line, product, bin_balance, counted, delta in prepared:
            if bin_balance:
                bin_balance.quantity = counted
            else:
                db.add(InventoryBinStockBalance(
                    owner_id=user.id,
                    product_id=line.product_id,
                    bin_id=line.bin_id,
                    quantity=counted,
                ))

            if delta == 0:
                continue

            increase = delta > 0

            db.add(InventoryStockMovement(
                owner_id=user.id,
                product_id=line.product_id,
                movement_type="adjustment",
                quantity=abs(delta),
                source_warehouse_id=(
                    None if increase else item.warehouse_id
                ),
                destination_warehouse_id=(
                    item.warehouse_id if increase else None
                ),
                source_bin_id=None if increase else line.bin_id,
                destination_bin_id=line.bin_id if increase else None,
                reference=item.count_number,
                notes=line.notes or item.notes or "Stock count adjustment",
                actor_id=user.id,
            ))

        item.status = "posted"
        item.posted_by = user.id
        item.posted_at = datetime.now(timezone.utc)

        db.commit()
        db.refresh(item)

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

    return _count_dict(db, item)


@router.post("/{count_id}/cancel")
def cancel_stock_count(
    count_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _get_count(db, user.id, count_id, lock=True)

    if item.status in {"posted", "cancelled"}:
        raise HTTPException(
            status_code=409,
            detail="Posted or cancelled counts cannot be cancelled.",
        )

    item.status = "cancelled"
    db.commit()
    db.refresh(item)

    return _count_dict(db, item)
