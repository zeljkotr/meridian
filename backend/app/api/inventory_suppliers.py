from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.api.deps import get_current_user
from app.models.inventory import InventoryProduct
from app.models.supplier import InventorySupplier, InventoryProductSupplier


router = APIRouter(prefix="/inventory", tags=["Inventory Suppliers"])


class SupplierCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str | None = Field(default=None, max_length=50)
    contact_person: str | None = Field(default=None, max_length=160)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=60)
    website: str | None = Field(default=None, max_length=255)
    tax_id: str | None = Field(default=None, max_length=80)
    address: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, max_length=120)
    payment_terms_days: int = Field(default=0, ge=0)
    notes: str | None = None


class SupplierUpdate(SupplierCreate):
    is_active: bool = True


class ProductSupplierCreate(BaseModel):
    supplier_id: int = Field(gt=0)
    supplier_sku: str | None = Field(default=None, max_length=100)
    purchase_price: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    minimum_order_quantity: Decimal = Field(default=Decimal("0"), ge=0)
    lead_time_days: int | None = Field(default=None, ge=0)
    is_preferred: bool = False
    notes: str | None = None


class ProductSupplierUpdate(BaseModel):
    supplier_sku: str | None = Field(default=None, max_length=100)
    purchase_price: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    minimum_order_quantity: Decimal = Field(ge=0)
    lead_time_days: int | None = Field(default=None, ge=0)
    is_preferred: bool = False
    notes: str | None = None


def _supplier_or_404(db: Session, owner_id: int, supplier_id: int):
    supplier = db.query(InventorySupplier).filter(
        InventorySupplier.id == supplier_id,
        InventorySupplier.owner_id == owner_id,
    ).first()
    if supplier is None:
        raise HTTPException(status_code=404, detail="Supplier not found.")
    return supplier


def _product_or_404(db: Session, owner_id: int, product_id: int):
    product = db.query(InventoryProduct).filter(
        InventoryProduct.id == product_id,
        InventoryProduct.owner_id == owner_id,
        InventoryProduct.is_active.is_(True),
    ).first()
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found.")
    return product


def _relation_or_404(
    db: Session,
    owner_id: int,
    product_id: int,
    relation_id: int,
):
    relation = db.query(InventoryProductSupplier).filter(
        InventoryProductSupplier.id == relation_id,
        InventoryProductSupplier.owner_id == owner_id,
        InventoryProductSupplier.product_id == product_id,
    ).first()
    if relation is None:
        raise HTTPException(
            status_code=404,
            detail="Product supplier relation not found.",
        )
    return relation


def _supplier_dict(item: InventorySupplier):
    return {
        "id": item.id,
        "code": item.code,
        "name": item.name,
        "contact_person": item.contact_person,
        "email": item.email,
        "phone": item.phone,
        "website": item.website,
        "tax_id": item.tax_id,
        "address": item.address,
        "city": item.city,
        "country": item.country,
        "payment_terms_days": item.payment_terms_days,
        "notes": item.notes,
        "is_active": item.is_active,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def _relation_dict(relation: InventoryProductSupplier, supplier: InventorySupplier):
    return {
        "id": relation.id,
        "product_id": relation.product_id,
        "supplier_id": supplier.id,
        "supplier_name": supplier.name,
        "supplier_is_active": supplier.is_active,
        "supplier_sku": relation.supplier_sku,
        "purchase_price": (
            float(relation.purchase_price)
            if relation.purchase_price is not None else None
        ),
        "currency": relation.currency,
        "minimum_order_quantity": float(relation.minimum_order_quantity or 0),
        "lead_time_days": relation.lead_time_days,
        "is_preferred": relation.is_preferred,
        "notes": relation.notes,
        "created_at": relation.created_at,
        "updated_at": relation.updated_at,
    }


@router.get("/suppliers")
def list_suppliers(
    search: str | None = Query(default=None, max_length=200),
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    query = db.query(InventorySupplier).filter(
        InventorySupplier.owner_id == user.id
    )

    if not include_inactive:
        query = query.filter(InventorySupplier.is_active.is_(True))

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(or_(
            InventorySupplier.name.ilike(term),
            InventorySupplier.code.ilike(term),
            InventorySupplier.contact_person.ilike(term),
            InventorySupplier.email.ilike(term),
            InventorySupplier.tax_id.ilike(term),
            InventorySupplier.city.ilike(term),
        ))

    return [
        _supplier_dict(item)
        for item in query.order_by(InventorySupplier.name).all()
    ]


@router.post("/suppliers", status_code=201)
def create_supplier(
    payload: SupplierCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    data = payload.model_dump()
    data["name"] = data["name"].strip()
    data["code"] = data["code"].strip().upper() if data["code"] and data["code"].strip() else None
    if not data["name"]:
        raise HTTPException(status_code=422, detail="Supplier name is required.")
    if data["code"] and db.query(InventorySupplier).filter(
        InventorySupplier.owner_id == user.id,
        InventorySupplier.code == data["code"],
    ).first():
        raise HTTPException(status_code=409, detail="Supplier code already exists.")

    item = InventorySupplier(owner_id=user.id, **data)
    db.add(item)
    db.commit()
    db.refresh(item)
    return _supplier_dict(item)


@router.get("/suppliers/{supplier_id}")
def get_supplier(
    supplier_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    return _supplier_dict(_supplier_or_404(db, user.id, supplier_id))


@router.put("/suppliers/{supplier_id}")
def update_supplier(
    supplier_id: int,
    payload: SupplierUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _supplier_or_404(db, user.id, supplier_id)
    data = payload.model_dump()
    data["name"] = data["name"].strip()
    data["code"] = data["code"].strip().upper() if data["code"] and data["code"].strip() else None
    if not data["name"]:
        raise HTTPException(status_code=422, detail="Supplier name is required.")
    if data["code"] and db.query(InventorySupplier).filter(
        InventorySupplier.owner_id == user.id,
        InventorySupplier.code == data["code"],
        InventorySupplier.id != supplier_id,
    ).first():
        raise HTTPException(status_code=409, detail="Supplier code already exists.")

    for key, value in data.items():
        setattr(item, key, value)

    db.commit()
    db.refresh(item)
    return _supplier_dict(item)


@router.delete("/suppliers/{supplier_id}")
def deactivate_supplier(
    supplier_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    item = _supplier_or_404(db, user.id, supplier_id)
    item.is_active = False
    db.commit()
    return {
        "success": True,
        "id": item.id,
        "is_active": False,
        "message": "Supplier deactivated. Existing product relations were preserved.",
    }


@router.get("/products/{product_id}/suppliers")
def list_product_suppliers(
    product_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _product_or_404(db, user.id, product_id)

    rows = db.query(
        InventoryProductSupplier,
        InventorySupplier,
    ).join(
        InventorySupplier,
        InventorySupplier.id == InventoryProductSupplier.supplier_id,
    ).filter(
        InventoryProductSupplier.owner_id == user.id,
        InventoryProductSupplier.product_id == product_id,
        InventorySupplier.owner_id == user.id,
    ).order_by(
        InventoryProductSupplier.is_preferred.desc(),
        InventorySupplier.name,
    ).all()

    return [_relation_dict(relation, supplier) for relation, supplier in rows]


@router.post("/products/{product_id}/suppliers", status_code=201)
def add_product_supplier(
    product_id: int,
    payload: ProductSupplierCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _product_or_404(db, user.id, product_id)
    supplier = _supplier_or_404(db, user.id, payload.supplier_id)

    if not supplier.is_active:
        raise HTTPException(status_code=409, detail="Inactive suppliers cannot be assigned.")

    existing = db.query(InventoryProductSupplier).filter(
        InventoryProductSupplier.owner_id == user.id,
        InventoryProductSupplier.product_id == product_id,
        InventoryProductSupplier.supplier_id == supplier.id,
    ).first()

    if existing:
        raise HTTPException(
            status_code=409,
            detail="This supplier is already assigned to the product.",
        )

    if payload.is_preferred:
        db.query(InventoryProductSupplier).filter(
            InventoryProductSupplier.owner_id == user.id,
            InventoryProductSupplier.product_id == product_id,
            InventoryProductSupplier.is_preferred.is_(True),
        ).update(
            {"is_preferred": False},
            synchronize_session=False,
        )

    data = payload.model_dump()
    data["currency"] = data["currency"].upper() if data["currency"] else None
    relation = InventoryProductSupplier(
        owner_id=user.id,
        product_id=product_id,
        **data,
    )
    db.add(relation)

    try:
        db.commit()
        db.refresh(relation)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="The supplier relation conflicts with an existing record.",
        )

    return _relation_dict(relation, supplier)


@router.put("/products/{product_id}/suppliers/{relation_id}")
def update_product_supplier(
    product_id: int,
    relation_id: int,
    payload: ProductSupplierUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _product_or_404(db, user.id, product_id)
    relation = _relation_or_404(db, user.id, product_id, relation_id)
    supplier = _supplier_or_404(db, user.id, relation.supplier_id)

    if not supplier.is_active:
        raise HTTPException(status_code=409, detail="Inactive supplier relation cannot be updated.")

    data = payload.model_dump()
    data["currency"] = data["currency"].upper() if data["currency"] else None

    if payload.is_preferred:
        db.query(InventoryProductSupplier).filter(
            InventoryProductSupplier.owner_id == user.id,
            InventoryProductSupplier.product_id == product_id,
            InventoryProductSupplier.id != relation_id,
            InventoryProductSupplier.is_preferred.is_(True),
        ).update(
            {"is_preferred": False},
            synchronize_session=False,
        )

    for key, value in data.items():
        setattr(relation, key, value)

    try:
        db.commit()
        db.refresh(relation)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Could not update the product supplier relation.",
        )

    return _relation_dict(relation, supplier)


@router.delete("/products/{product_id}/suppliers/{relation_id}")
def remove_product_supplier(
    product_id: int,
    relation_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _product_or_404(db, user.id, product_id)
    relation = _relation_or_404(db, user.id, product_id, relation_id)
    db.delete(relation)
    db.commit()
    return {"success": True, "id": relation_id}
