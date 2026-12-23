import uuid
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
    InventoryStockMovement,
    InventoryWarehouseZone,
    InventoryWarehouseBin,
    InventoryBinStockBalance,
    InventoryStockReservation,
)
from app.models.stock_count import (
    InventoryStockCount,
    InventoryStockCountLine,
)


@pytest.fixture
def stock_count_env():
    assert engine.dialect.name == "postgresql"

    connection = engine.connect()
    outer_transaction = connection.begin()

    tables = [
        User.__table__,
        InventoryProduct.__table__,
        InventoryWarehouse.__table__,
        InventoryStockBalance.__table__,
        InventoryStockMovement.__table__,
        InventoryWarehouseZone.__table__,
        InventoryWarehouseBin.__table__,
        InventoryBinStockBalance.__table__,
        InventoryStockReservation.__table__,
        InventoryStockCount.__table__,
        InventoryStockCountLine.__table__,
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
        suffix = uuid.uuid4().hex[:10]

        admin = User(
            email=f"stock-count-{suffix}@example.com",
            full_name="Stock Count Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        db.add(admin)
        db.flush()

        warehouse = InventoryWarehouse(
            owner_id=admin.id,
            code=f"SC-WH-{suffix}",
            name="Stock Count Test Warehouse",
            location="Test Location",
            is_active=True,
        )
        db.add(warehouse)
        db.flush()

        zone = InventoryWarehouseZone(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            code=f"SC-Z-{suffix}",
            name="Stock Count Test Zone",
            is_active=True,
        )
        db.add(zone)
        db.flush()

        bin_item = InventoryWarehouseBin(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            zone_id=zone.id,
            code=f"SC-BIN-{suffix}",
            name="Stock Count Test Bin",
            is_active=True,
        )
        db.add(bin_item)
        db.flush()

        product = InventoryProduct(
            owner_id=admin.id,
            sku=f"SC-PROD-{suffix}",
            name="Stock Count Test Product",
            category="Stock Count Test",
            description="Temporary test product",
            unit="pcs",
            unit_cost=Decimal("10.00"),
            reorder_level=Decimal("2"),
            is_active=True,
        )
        db.add(product)
        db.flush()

        db.add(InventoryStockBalance(
            owner_id=admin.id,
            product_id=product.id,
            warehouse_id=warehouse.id,
            quantity=Decimal("10"),
        ))
        db.add(InventoryBinStockBalance(
            owner_id=admin.id,
            product_id=product.id,
            bin_id=bin_item.id,
            quantity=Decimal("10"),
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

        client = TestClient(app, raise_server_exceptions=True)

        yield {
            "client": client,
            "admin": admin,
            "db": db,
            "warehouse": warehouse,
            "zone": zone,
            "bin": bin_item,
            "product": product,
        }

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def create_count(env):
    response = env["client"].post(
        "/api/inventory/stock-counts",
        json={
            "warehouse_id": env["warehouse"].id,
            "zone_id": env["zone"].id,
            "notes": "Automated stock count test",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def count_line(env, count):
    response = env["client"].get(
        f"/api/inventory/stock-counts/{count['id']}"
    )
    assert response.status_code == 200, response.text

    lines = response.json()["lines"]
    assert len(lines) == 1
    return lines[0]


def complete_count(env, count, quantity):
    line = count_line(env, count)

    response = env["client"].patch(
        f"/api/inventory/stock-counts/{count['id']}/lines/{line['id']}",
        json={"counted_quantity": str(quantity)},
    )
    assert response.status_code == 200, response.text

    return line


def test_stock_count_create_captures_bin_snapshot(stock_count_env):
    env = stock_count_env
    count = create_count(env)

    assert count["status"] == "draft"
    assert count["warehouse_id"] == env["warehouse"].id

    line = count_line(env, count)

    assert line["product_id"] == env["product"].id
    assert line["bin_id"] == env["bin"].id
    assert Decimal(str(line["system_quantity"])) == Decimal("10")
    assert line["counted_quantity"] is None


def test_stock_count_requires_all_lines_before_submit(stock_count_env):
    env = stock_count_env
    count = create_count(env)

    response = env["client"].post(
        f"/api/inventory/stock-counts/{count['id']}/submit"
    )

    assert response.status_code == 409, response.text


def test_stock_count_rejects_fractional_piece_quantity(stock_count_env):
    env = stock_count_env
    count = create_count(env)
    line = count_line(env, count)

    response = env["client"].patch(
        f"/api/inventory/stock-counts/{count['id']}/lines/{line['id']}",
        json={"counted_quantity": "8.5"},
    )

    assert response.status_code == 422, response.text


def test_stock_count_negative_adjustment_e2e(stock_count_env):
    env = stock_count_env
    db = env["db"]
    count = create_count(env)

    line = complete_count(env, count, 8)

    assert Decimal(str(line["system_quantity"])) == Decimal("10")

    submitted = env["client"].post(
        f"/api/inventory/stock-counts/{count['id']}/submit"
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "review"

    approved = env["client"].post(
        f"/api/inventory/stock-counts/{count['id']}/approve"
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    posted = env["client"].post(
        f"/api/inventory/stock-counts/{count['id']}/post"
    )
    assert posted.status_code == 200, posted.text
    assert posted.json()["status"] == "posted"

    db.expire_all()

    bin_balance = db.query(InventoryBinStockBalance).filter(
        InventoryBinStockBalance.owner_id == env["admin"].id,
        InventoryBinStockBalance.product_id == env["product"].id,
        InventoryBinStockBalance.bin_id == env["bin"].id,
    ).one()

    warehouse_balance = db.query(InventoryStockBalance).filter(
        InventoryStockBalance.owner_id == env["admin"].id,
        InventoryStockBalance.product_id == env["product"].id,
        InventoryStockBalance.warehouse_id == env["warehouse"].id,
    ).one()

    assert Decimal(str(bin_balance.quantity)) == Decimal("8")
    assert Decimal(str(warehouse_balance.quantity)) == Decimal("8")

    movement = db.query(InventoryStockMovement).filter(
        InventoryStockMovement.owner_id == env["admin"].id,
        InventoryStockMovement.reference == count["count_number"],
    ).one()

    assert movement.movement_type == "adjustment"
    assert Decimal(str(movement.quantity)) == Decimal("2")
    assert movement.source_bin_id == env["bin"].id
    assert movement.destination_bin_id is None


def test_stock_count_rejects_stale_bin_snapshot(stock_count_env):
    env = stock_count_env
    db = env["db"]
    count = create_count(env)

    line = complete_count(env, count, 8)

    submitted = env["client"].post(
        f"/api/inventory/stock-counts/{count['id']}/submit"
    )
    assert submitted.status_code == 200, submitted.text

    approved = env["client"].post(
        f"/api/inventory/stock-counts/{count['id']}/approve"
    )
    assert approved.status_code == 200, approved.text

    balance = db.query(InventoryBinStockBalance).filter(
        InventoryBinStockBalance.owner_id == env["admin"].id,
        InventoryBinStockBalance.product_id == env["product"].id,
        InventoryBinStockBalance.bin_id == env["bin"].id,
    ).one()

    balance.quantity = Decimal("9")
    db.commit()

    posted = env["client"].post(
        f"/api/inventory/stock-counts/{count['id']}/post"
    )

    assert posted.status_code == 409, posted.text

    refreshed = env["client"].get(
        f"/api/inventory/stock-counts/{count['id']}"
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["status"] == "approved"

    assert Decimal(str(line["system_quantity"])) == Decimal("10")
