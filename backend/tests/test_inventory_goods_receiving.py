import uuid
from datetime import date, timedelta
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
    InventoryWarehouseZone,
    InventoryWarehouseBin,
    InventoryStockBalance,
    InventoryStockMovement,
    InventoryBinStockBalance,
)
from app.models.supplier import InventorySupplier, InventoryProductSupplier
from app.models.purchase_order import (
    InventoryPurchaseOrder,
    InventoryPurchaseOrderLine,
)
from app.models.goods_receipt import (
    InventoryGoodsReceipt,
    InventoryGoodsReceiptLine,
)


@pytest.fixture
def receiving_env():
    assert engine.dialect.name == "postgresql"

    connection = engine.connect()
    transaction = connection.begin()

    tables = [
        User.__table__,
        InventoryProduct.__table__,
        InventoryWarehouse.__table__,
        InventorySupplier.__table__,
        InventoryProductSupplier.__table__,
        InventoryWarehouseZone.__table__,
        InventoryWarehouseBin.__table__,
        InventoryPurchaseOrder.__table__,
        InventoryPurchaseOrderLine.__table__,
        InventoryStockBalance.__table__,
        InventoryStockMovement.__table__,
        InventoryBinStockBalance.__table__,
        InventoryGoodsReceipt.__table__,
        InventoryGoodsReceiptLine.__table__,
    ]
    Base.metadata.create_all(
        bind=connection,
        tables=tables,
        checkfirst=True,
    )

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
        suffix = uuid.uuid4().hex

        admin = User(
            email=f"gr-admin-{suffix}@example.com",
            full_name="Goods Receiving Test Admin",
            hashed_password="test",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        db.add(admin)
        db.flush()

        warehouse = InventoryWarehouse(
            owner_id=admin.id,
            code=f"GR-WH-{suffix[:10]}",
            name="Goods Receiving Warehouse",
            is_active=True,
        )
        supplier = InventorySupplier(
            owner_id=admin.id,
            name=f"Goods Receiving Supplier {suffix[:8]}",
            is_active=True,
        )
        product = InventoryProduct(
            owner_id=admin.id,
            sku=f"GR-{suffix[:12]}",
            name="Goods Receiving Test Product",
            unit="pcs",
            unit_cost=Decimal("12.5000"),
            reorder_level=0,
            is_active=True,
        )
        db.add_all([warehouse, supplier, product])
        db.flush()

        zone = InventoryWarehouseZone(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            code=f"GR-Z-{suffix[:8]}",
            name="Receiving Zone",
            is_active=True,
        )
        db.add(zone)
        db.flush()

        bin_item = InventoryWarehouseBin(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            zone_id=zone.id,
            code=f"GR-B-{suffix[:8]}",
            name="Receiving Bin",
            is_active=True,
        )
        db.add(bin_item)

        db.add(
            InventoryProductSupplier(
                owner_id=admin.id,
                product_id=product.id,
                supplier_id=supplier.id,
                purchase_price=Decimal("11.2500"),
                currency="RSD",
                is_preferred=True,
            )
        )
        db.commit()

        active_user = {"user": admin}

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = (
            lambda: active_user["user"]
        )

        client = TestClient(app, raise_server_exceptions=True)

        yield {
            "client": client,
            "admin": admin,
            "warehouse": warehouse,
            "supplier": supplier,
            "product": product,
            "zone": zone,
            "bin": bin_item,
            "session_factory": TestingSession,
        }

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


def create_submitted_order(env, quantity=4):
    response = env["client"].post(
        "/api/inventory/purchase-orders",
        json={
            "supplier_id": env["supplier"].id,
            "warehouse_id": env["warehouse"].id,
            "order_date": date.today().isoformat(),
            "expected_date": (
                date.today() + timedelta(days=10)
            ).isoformat(),
            "currency": "RSD",
            "lines": [
                {
                    "product_id": env["product"].id,
                    "quantity": quantity,
                }
            ],
        },
    )
    assert response.status_code == 201, response.text

    order_id = response.json()["id"]

    status_response = env["client"].patch(
        f"/api/inventory/purchase-orders/{order_id}/status",
        json={"status": "submitted"},
    )
    assert status_response.status_code == 200, status_response.text

    db = env["session_factory"]()
    try:
        line = db.query(InventoryPurchaseOrderLine).filter(
            InventoryPurchaseOrderLine.purchase_order_id == order_id
        ).one()
        return order_id, line.id
    finally:
        db.close()


def post_receipt(env, order_id, line_id, quantity, bin_id=None):
    return env["client"].post(
        "/api/inventory/goods-receipts",
        json={
            "purchase_order_id": order_id,
            "received_date": date.today().isoformat(),
            "supplier_reference": "SUP-DELIVERY-001",
            "notes": "Automated receiving test",
            "lines": [
                {
                    "purchase_order_line_id": line_id,
                    "quantity": quantity,
                    "bin_id": bin_id,
                }
            ],
        },
    )


def test_partial_receipt_updates_all_stock_records(receiving_env):
    env = receiving_env
    order_id, line_id = create_submitted_order(env)

    response = post_receipt(
        env, order_id, line_id, 2, env["bin"].id
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "partially_received"

    db = env["session_factory"]()
    try:
        line = db.query(InventoryPurchaseOrderLine).filter_by(
            id=line_id
        ).one()
        assert Decimal(str(line.received_quantity)) == Decimal("2")

        warehouse_balance = db.query(InventoryStockBalance).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            warehouse_id=env["warehouse"].id,
        ).one()
        assert Decimal(str(warehouse_balance.quantity)) == Decimal("2")

        bin_balance = db.query(InventoryBinStockBalance).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            bin_id=env["bin"].id,
        ).one()
        assert Decimal(str(bin_balance.quantity)) == Decimal("2")

        movement = db.query(InventoryStockMovement).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            movement_type="receipt",
        ).one()
        assert Decimal(str(movement.quantity)) == Decimal("2")

        receipt = db.query(InventoryGoodsReceipt).filter_by(
            purchase_order_id=order_id
        ).one()
        receipt_line = db.query(InventoryGoodsReceiptLine).filter_by(
            goods_receipt_id=receipt.id
        ).one()
        assert Decimal(str(receipt_line.quantity)) == Decimal("2")
        assert receipt_line.bin_id == env["bin"].id
    finally:
        db.close()

    history = env["client"].get("/api/inventory/goods-receipts")
    assert history.status_code == 200
    assert len([
        item for item in history.json()
        if item["purchase_order_id"] == order_id
    ]) == 1


def test_multiple_receipts_complete_purchase_order(receiving_env):
    env = receiving_env
    order_id, line_id = create_submitted_order(env)

    first = post_receipt(env, order_id, line_id, 2, env["bin"].id)
    assert first.status_code == 201, first.text
    assert first.json()["status"] == "partially_received"

    second = post_receipt(env, order_id, line_id, 2, env["bin"].id)
    assert second.status_code == 201, second.text
    assert second.json()["status"] == "received"

    db = env["session_factory"]()
    try:
        line = db.query(InventoryPurchaseOrderLine).filter_by(
            id=line_id
        ).one()
        assert Decimal(str(line.received_quantity)) == Decimal("4")

        warehouse_balance = db.query(InventoryStockBalance).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            warehouse_id=env["warehouse"].id,
        ).one()
        assert Decimal(str(warehouse_balance.quantity)) == Decimal("4")

        bin_balance = db.query(InventoryBinStockBalance).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            bin_id=env["bin"].id,
        ).one()
        assert Decimal(str(bin_balance.quantity)) == Decimal("4")

        assert db.query(InventoryGoodsReceipt).filter_by(
            purchase_order_id=order_id
        ).count() == 2

        assert db.query(InventoryStockMovement).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            movement_type="receipt",
        ).count() == 2
    finally:
        db.close()


def test_overreceipt_is_rejected_without_database_changes(receiving_env):
    env = receiving_env
    order_id, line_id = create_submitted_order(env)

    response = post_receipt(env, order_id, line_id, 5, env["bin"].id)
    assert response.status_code == 409

    db = env["session_factory"]()
    try:
        line = db.query(InventoryPurchaseOrderLine).filter_by(
            id=line_id
        ).one()
        assert Decimal(str(line.received_quantity or 0)) == Decimal("0")

        assert db.query(InventoryGoodsReceipt).filter_by(
            purchase_order_id=order_id
        ).count() == 0

        assert db.query(InventoryStockBalance).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            warehouse_id=env["warehouse"].id,
        ).count() == 0

        assert db.query(InventoryStockMovement).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            movement_type="receipt",
        ).count() == 0
    finally:
        db.close()


def test_fractional_piece_quantity_is_rejected_atomically(receiving_env):
    env = receiving_env
    order_id, line_id = create_submitted_order(env)

    response = post_receipt(env, order_id, line_id, 1.5, env["bin"].id)
    assert response.status_code == 422
    assert "whole-number" in response.json()["detail"]

    db = env["session_factory"]()
    try:
        line = db.query(InventoryPurchaseOrderLine).filter_by(
            id=line_id
        ).one()
        assert Decimal(str(line.received_quantity or 0)) == Decimal("0")

        assert db.query(InventoryGoodsReceipt).filter_by(
            purchase_order_id=order_id
        ).count() == 0

        assert db.query(InventoryStockBalance).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            warehouse_id=env["warehouse"].id,
        ).count() == 0

        assert db.query(InventoryStockMovement).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            movement_type="receipt",
        ).count() == 0
    finally:
        db.close()
