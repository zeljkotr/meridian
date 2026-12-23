import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.inventory import (
    InventoryProduct,
    InventoryWarehouse,
    InventoryStockBalance,
    InventoryStockReservation,
    InventoryWarehouseZone,
    InventoryWarehouseBin,
    InventoryBinStockBalance,
)
from app.models.supplier import InventorySupplier, InventoryProductSupplier
from app.models.purchase_order import (
    InventoryPurchaseOrder,
    InventoryPurchaseOrderLine,
)


@pytest.fixture
def reorder_env():
    assert engine.dialect.name == "postgresql"

    connection = engine.connect()
    outer_transaction = connection.begin()

    tables = [
        User.__table__,
        InventoryProduct.__table__,
        InventoryWarehouse.__table__,
        InventoryStockBalance.__table__,
        InventoryStockReservation.__table__,
        InventoryWarehouseZone.__table__,
        InventoryWarehouseBin.__table__,
        InventoryBinStockBalance.__table__,
        InventorySupplier.__table__,
        InventoryProductSupplier.__table__,
        InventoryPurchaseOrder.__table__,
        InventoryPurchaseOrderLine.__table__,
    ]
    Base.metadata.create_all(bind=connection, tables=tables, checkfirst=True)

    TestingSession = sessionmaker(
        bind=connection,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    db = TestingSession()
    original_overrides = app.dependency_overrides.copy()

    try:
        suffix = uuid.uuid4().hex[:10]
        admin = User(
            email=f"reorder-{suffix}@example.com",
            full_name="Reorder Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        db.add(admin)
        db.flush()

        warehouse = InventoryWarehouse(
            owner_id=admin.id,
            code=f"RO-WH-{suffix}",
            name="Reorder Test Warehouse",
            is_active=True,
        )
        db.add(warehouse)
        db.flush()

        product = InventoryProduct(
            owner_id=admin.id,
            sku=f"RO-P-{suffix}",
            name="Reorder Test Product",
            unit="pcs",
            unit_cost=Decimal("12"),
            reorder_level=Decimal("10"),
            is_active=True,
        )
        db.add(product)
        db.flush()

        supplier = InventorySupplier(
            owner_id=admin.id,
            name="Reorder Test Supplier",
            is_active=True,
        )
        db.add(supplier)
        db.flush()

        relation = InventoryProductSupplier(
            owner_id=admin.id,
            product_id=product.id,
            supplier_id=supplier.id,
            purchase_price=Decimal("15"),
            currency="EUR",
            minimum_order_quantity=Decimal("4"),
            lead_time_days=5,
            is_preferred=True,
        )
        db.add(relation)

        db.add(InventoryStockBalance(
            owner_id=admin.id,
            product_id=product.id,
            warehouse_id=warehouse.id,
            quantity=Decimal("10"),
        ))

        db.add(InventoryStockReservation(
            owner_id=admin.id,
            product_id=product.id,
            warehouse_id=warehouse.id,
            quantity=Decimal("3"),
            consumed_quantity=Decimal("0"),
            status="reserved",
            actor_id=admin.id,
        ))

        zone = InventoryWarehouseZone(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            code=f"RO-Z-{suffix}",
            name="Reorder Zone",
            is_active=True,
        )
        db.add(zone)
        db.flush()

        bin_item = InventoryWarehouseBin(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            zone_id=zone.id,
            code=f"RO-B-{suffix}",
            name="Reorder Bin",
            is_active=True,
        )
        db.add(bin_item)
        db.flush()

        db.add(InventoryBinStockBalance(
            owner_id=admin.id,
            product_id=product.id,
            bin_id=bin_item.id,
            quantity=Decimal("8"),
        ))

        order = InventoryPurchaseOrder(
            owner_id=admin.id,
            supplier_id=supplier.id,
            warehouse_id=warehouse.id,
            order_number=f"RO-PO-{suffix}",
            status="submitted",
            order_date=date.today(),
            currency="EUR",
            subtotal=Decimal("30"),
            total_amount=Decimal("30"),
            created_by=admin.id,
        )
        db.add(order)
        db.flush()

        db.add(InventoryPurchaseOrderLine(
            owner_id=admin.id,
            purchase_order_id=order.id,
            product_id=product.id,
            quantity=Decimal("2"),
            received_quantity=Decimal("1"),
            unit_price=Decimal("15"),
            line_total=Decimal("30"),
        ))
        db.commit()

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: admin

        yield {
            "client": TestClient(app),
            "warehouse": warehouse,
            "product": product,
            "supplier": supplier,
        }

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()
        if outer_transaction.is_active:
            outer_transaction.rollback()
        connection.close()


def test_reorder_suggestion_calculates_net_shortage_and_moq(reorder_env):
    response = reorder_env["client"].get(
        "/api/inventory/reorder/suggestions"
    )
    assert response.status_code == 200

    data = response.json()
    assert data["total"] == 1
    item = data["items"][0]

    assert item["physical_stock"] == 10
    assert item["bin_stock"] == 8
    assert item["stock_difference"] == 2
    assert item["reserved_quantity"] == 3
    assert item["available_quantity"] == 7
    assert item["reorder_level"] == 10
    assert item["shortage_quantity"] == 3
    assert item["open_po_quantity"] == 1
    assert item["net_shortage"] == 2
    assert item["suggested_quantity"] == 4
    assert item["supplier_id"] == reorder_env["supplier"].id
    assert item["supplier_is_preferred"] is True
    assert item["purchase_price"] == 15
    assert item["currency"] == "EUR"
    assert item["minimum_order_quantity"] == 4
    assert item["lead_time_days"] == 5


def test_reorder_warehouse_filter(reorder_env):
    response = reorder_env["client"].get(
        "/api/inventory/reorder/suggestions",
        params={"warehouse_id": reorder_env["warehouse"].id},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 1

    response = reorder_env["client"].get(
        "/api/inventory/reorder/suggestions",
        params={"warehouse_id": 999999},
    )
    assert response.status_code == 404
