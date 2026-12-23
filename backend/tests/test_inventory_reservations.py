import uuid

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
    InventoryStockReservation,
    InventoryWarehouseZone,
    InventoryWarehouseBin,
    InventoryBinStockBalance,
)


@pytest.fixture
def reservation_env():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[
            User.__table__,
            InventoryProduct.__table__,
            InventoryWarehouse.__table__,
            InventoryStockBalance.__table__,
            InventoryStockMovement.__table__,
            InventoryStockReservation.__table__,
            InventoryWarehouseZone.__table__,
            InventoryWarehouseBin.__table__,
            InventoryBinStockBalance.__table__,
        ],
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
            email=f"reservation-admin-{suffix}@example.com",
            full_name="Reservation Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        other_user = User(
            email=f"reservation-other-{suffix}@example.com",
            full_name="Reservation Test Other",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add_all([admin, other_user])
        db.flush()

        warehouse = InventoryWarehouse(
            owner_id=admin.id,
            code=f"RWH-{suffix[:12]}",
            name="Reservation Warehouse",
            is_active=True,
        )
        second_warehouse = InventoryWarehouse(
            owner_id=admin.id,
            code=f"RWH2-{suffix[:11]}",
            name="Reservation Destination",
            is_active=True,
        )
        foreign_warehouse = InventoryWarehouse(
            owner_id=other_user.id,
            code=f"FRWH-{suffix[:11]}",
            name="Foreign Reservation Warehouse",
            is_active=True,
        )
        db.add_all([warehouse, second_warehouse, foreign_warehouse])
        db.flush()

        product = InventoryProduct(
            owner_id=admin.id,
            sku=f"RSV-{suffix[:12]}",
            name="Reservation Test Product",
            unit="pcs",
            unit_cost=10,
            reorder_level=0,
            is_active=True,
        )
        foreign_product = InventoryProduct(
            owner_id=other_user.id,
            sku=f"FRSV-{suffix[:11]}",
            name="Foreign Reservation Product",
            unit="pcs",
            unit_cost=10,
            reorder_level=0,
            is_active=True,
        )
        db.add_all([product, foreign_product])
        db.flush()

        unassigned_zone = InventoryWarehouseZone(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            code="UNASSIGNED",
            name="Unassigned",
            is_active=True,
        )
        db.add(unassigned_zone)
        db.flush()

        unassigned_bin = InventoryWarehouseBin(
            owner_id=admin.id,
            warehouse_id=warehouse.id,
            zone_id=unassigned_zone.id,
            code="UNASSIGNED",
            name="Unassigned",
            is_active=True,
        )
        db.add(unassigned_bin)
        db.flush()

        db.add_all([
            InventoryStockBalance(
                owner_id=admin.id,
                product_id=product.id,
                warehouse_id=warehouse.id,
                quantity=20,
            ),
            InventoryBinStockBalance(
                owner_id=admin.id,
                product_id=product.id,
                bin_id=unassigned_bin.id,
                quantity=20,
            ),
        ])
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
            "other_user": other_user,
            "warehouse": warehouse,
            "second_warehouse": second_warehouse,
            "foreign_warehouse": foreign_warehouse,
            "product": product,
            "foreign_product": foreign_product,
            "active_user": active_user,
            "session_factory": TestingSession,
        }

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def payload(env, quantity=5, **extra):
    data = {
        "product_id": env["product"].id,
        "warehouse_id": env["warehouse"].id,
        "quantity": quantity,
    }
    data.update(extra)
    return data


def create_reservation(env, quantity=5, **extra):
    response = env["client"].post(
        "/api/inventory/reservations",
        json=payload(env, quantity, **extra),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_reservation_reduces_available_stock_and_blocks_issue(reservation_env):
    env = reservation_env
    client = env["client"]

    reservation = create_reservation(env, 7)
    assert reservation["status"] == "reserved"

    response = client.get("/api/inventory/stock/availability")
    assert response.status_code == 200, response.text

    stock = next(
        row for row in response.json()
        if row["product_id"] == env["product"].id
        and row["warehouse_id"] == env["warehouse"].id
    )
    assert stock["on_hand"] == 20
    assert stock["reserved"] == 7
    assert stock["available"] == 13

    issue = client.post(
        "/api/inventory/movements",
        json={
            "product_id": env["product"].id,
            "movement_type": "issue",
            "quantity": 14,
            "source_warehouse_id": env["warehouse"].id,
        },
    )
    assert issue.status_code == 409, issue.text

    issue_allowed = client.post(
        "/api/inventory/movements",
        json={
            "product_id": env["product"].id,
            "movement_type": "issue",
            "quantity": 13,
            "source_warehouse_id": env["warehouse"].id,
        },
    )
    assert issue_allowed.status_code == 201, issue_allowed.text

    response = client.get("/api/inventory/stock/availability")
    stock = next(
        row for row in response.json()
        if row["product_id"] == env["product"].id
        and row["warehouse_id"] == env["warehouse"].id
    )
    assert stock["on_hand"] == 7
    assert stock["reserved"] == 7
    assert stock["available"] == 0


def test_cannot_overreserve_available_stock(reservation_env):
    env = reservation_env

    create_reservation(env, 15)

    response = env["client"].post(
        "/api/inventory/reservations",
        json=payload(env, 6),
    )
    assert response.status_code == 409, response.text
    assert "Insufficient available stock" in response.text


def test_release_restores_available_stock(reservation_env):
    env = reservation_env
    reservation = create_reservation(env, 8)

    response = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/release"
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "released"

    stock = env["client"].get(
        "/api/inventory/stock/availability"
    ).json()[0]
    assert stock["on_hand"] == 20
    assert stock["reserved"] == 0
    assert stock["available"] == 20


def test_cancel_reservation(reservation_env):
    env = reservation_env
    reservation = create_reservation(env, 4)

    response = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/cancel"
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"


def test_consume_reservation_creates_issue_movement(reservation_env):
    env = reservation_env
    reservation = create_reservation(env, 6, reference="ORDER-100")

    response = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume"
    )
    assert response.status_code == 200, response.text

    result = response.json()
    assert result["reservation"]["status"] == "consumed"
    assert result["movement_id"]

    db = env["session_factory"]()
    try:
        balance = db.query(InventoryStockBalance).filter_by(
            owner_id=env["admin"].id,
            product_id=env["product"].id,
            warehouse_id=env["warehouse"].id,
        ).one()
        assert float(balance.quantity) == 14

        movement = db.query(InventoryStockMovement).filter_by(
            id=result["movement_id"]
        ).one()
        assert movement.movement_type == "issue"
        assert float(movement.quantity) == 6
        assert movement.reference == "ORDER-100"
    finally:
        db.close()

    repeated = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume"
    )
    assert repeated.status_code == 409, repeated.text



def test_fractional_consumption_is_rejected_for_pcs(reservation_env):
    env = reservation_env
    reservation = create_reservation(env, 6)

    response = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume",
        json={"quantity": 1.5},
    )

    assert response.status_code == 422, response.text


def test_partial_reservation_consumption_preserves_remaining_quantity(reservation_env):
    env = reservation_env
    reservation = create_reservation(env, 6)

    first = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume",
        json={"quantity": 2},
    )
    assert first.status_code == 200, first.text

    result = first.json()["reservation"]
    assert result["status"] == "reserved"
    assert float(result["consumed_quantity"]) == 2
    assert float(result["remaining_quantity"]) == 4

    second = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume",
        json={"quantity": 4},
    )
    assert second.status_code == 200, second.text

    result = second.json()["reservation"]
    assert result["status"] == "consumed"
    assert float(result["consumed_quantity"]) == 6
    assert float(result["remaining_quantity"]) == 0


def test_consumption_cannot_exceed_remaining_reservation(reservation_env):
    env = reservation_env
    reservation = create_reservation(env, 6)

    first = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume",
        json={"quantity": 4},
    )
    assert first.status_code == 200, first.text

    excessive = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume",
        json={"quantity": 3},
    )
    assert excessive.status_code == 409, excessive.text

    current = env["client"].get("/api/inventory/reservations")
    assert current.status_code == 200, current.text

    item = next(x for x in current.json() if x["id"] == reservation["id"])
    assert item["status"] == "reserved"
    assert float(item["consumed_quantity"]) == 4
    assert float(item["remaining_quantity"]) == 2

def test_reservation_is_owner_scoped(reservation_env):
    env = reservation_env
    reservation = create_reservation(env, 3)

    env["active_user"]["user"] = env["other_user"]

    response = env["client"].get("/api/inventory/reservations")
    assert response.status_code == 200
    assert response.json() == []

    response = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/release"
    )
    assert response.status_code == 404, response.text

    response = env["client"].post(
        "/api/inventory/reservations",
        json={
            "product_id": env["foreign_product"].id,
            "warehouse_id": env["foreign_warehouse"].id,
            "quantity": 1,
        },
    )
    assert response.status_code == 409 or response.status_code == 404


def test_expired_reservation_is_not_available_and_cannot_be_consumed(
    reservation_env,
):
    from datetime import datetime, timedelta, timezone

    env = reservation_env
    reservation = create_reservation(env, 5)

    db = env["session_factory"]()
    try:
        item = db.query(InventoryStockReservation).filter_by(
            id=reservation["id"],
            owner_id=env["admin"].id,
        ).one()
        item.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    finally:
        db.close()

    response = env["client"].get("/api/inventory/stock/availability")
    stock = response.json()[0]
    assert stock["reserved"] == 0
    assert stock["available"] == 20

    response = env["client"].get(
        "/api/inventory/reservations",
        params={"status": "expired"},
    )
    assert response.status_code == 200, response.text
    assert any(item["id"] == reservation["id"] for item in response.json())

    response = env["client"].post(
        f"/api/inventory/reservations/{reservation['id']}/consume"
    )
    assert response.status_code == 409, response.text


def test_invalid_reservation_quantity_is_rejected(reservation_env):
    env = reservation_env

    response = env["client"].post(
        "/api/inventory/reservations",
        json=payload(env, 0),
    )
    assert response.status_code == 422, response.text
