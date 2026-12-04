import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User


@pytest.fixture
def users_test_env():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[User.__table__],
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
    current_user = {}

    try:
        admin = User(
            email="users-admin@example.com",
            full_name="Users Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        member = User(
            email="users-member@example.com",
            full_name="Users Test Member",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="employee",
        )

        db.add_all([admin, member])
        db.commit()
        db.refresh(admin)
        db.refresh(member)

        current_user["value"] = admin

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = (
            lambda: current_user["value"]
        )

        client = TestClient(app, raise_server_exceptions=True)
        yield client, admin, member, current_user, TestingSession

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def user_payload(**overrides):
    payload = {
        "full_name": "New Test User",
        "email": "new-user@example.com",
        "password": "SecurePassword123",
        "role": "employee",
    }
    payload.update(overrides)
    return payload


def test_admin_can_list_users(users_test_env):
    client, admin, member, _, _ = users_test_env

    response = client.get("/api/users")

    assert response.status_code == 200
    ids = {item["id"] for item in response.json()}
    assert admin.id in ids
    assert member.id in ids


def test_admin_can_create_user(users_test_env):
    client, _, _, _, TestingSession = users_test_env

    response = client.post("/api/users", json=user_payload())

    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "new-user@example.com"
    assert data["role"] == "employee"
    assert data["is_active"] is True
    assert data["is_superuser"] is False

    db = TestingSession()
    try:
        created = db.query(User).filter(
            User.email == "new-user@example.com"
        ).first()
        assert created is not None
        assert created.hashed_password != "SecurePassword123"
    finally:
        db.close()


def test_duplicate_email_is_rejected(users_test_env):
    client, _, _, _, _ = users_test_env

    first = client.post("/api/users", json=user_payload())
    duplicate = client.post(
        "/api/users",
        json=user_payload(full_name="Another User"),
    )

    assert first.status_code == 201
    assert duplicate.status_code == 409


def test_admin_can_update_user(users_test_env):
    client, _, member, _, _ = users_test_env

    response = client.patch(
        f"/api/users/{member.id}",
        json={
            "full_name": "  Updated Member  ",
            "role": "finance",
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["full_name"] == "Updated Member"
    assert data["role"] == "finance"
    assert data["is_superuser"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {"full_name": None},
        {"email": None},
        {"role": None},
        {"is_active": None},
        {"full_name": "   "},
    ],
)
def test_invalid_patch_values_are_rejected(users_test_env, payload):
    client, _, member, _, _ = users_test_env

    response = client.patch(
        f"/api/users/{member.id}",
        json=payload,
    )

    assert response.status_code == 422


def test_last_admin_cannot_be_demoted_or_deactivated(users_test_env):
    client, admin, _, _, _ = users_test_env

    demote = client.patch(
        f"/api/users/{admin.id}",
        json={"role": "manager"},
    )
    deactivate = client.post(
        f"/api/users/{admin.id}/deactivate"
    )

    assert demote.status_code == 409
    assert deactivate.status_code == 409


def test_admin_cannot_deactivate_own_account(users_test_env):
    client, admin, _, _, _ = users_test_env

    response = client.post(
        f"/api/users/{admin.id}/deactivate"
    )

    assert response.status_code == 409


def test_member_can_be_deactivated_and_reactivated(users_test_env):
    client, _, member, _, _ = users_test_env

    deactivated = client.post(
        f"/api/users/{member.id}/deactivate"
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False

    activated = client.post(
        f"/api/users/{member.id}/activate"
    )
    assert activated.status_code == 200
    assert activated.json()["is_active"] is True


def test_non_admin_cannot_manage_users(users_test_env):
    client, _, member, current_user, _ = users_test_env
    current_user["value"] = member

    requests = [
        client.get("/api/users"),
        client.post("/api/users", json=user_payload()),
        client.patch(
            f"/api/users/{member.id}",
            json={"full_name": "Unauthorized Change"},
        ),
        client.post(f"/api/users/{member.id}/activate"),
        client.post(f"/api/users/{member.id}/deactivate"),
    ]

    assert all(response.status_code == 403 for response in requests)


def test_admin_can_demote_another_admin_when_one_remains(users_test_env):
    client, admin, _, _, TestingSession = users_test_env

    db = TestingSession()
    try:
        second_admin = User(
            email="users-second-admin@example.com",
            full_name="Second Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        db.add(second_admin)
        db.commit()
        db.refresh(second_admin)
        second_admin_id = second_admin.id
    finally:
        db.close()

    response = client.patch(
        f"/api/users/{second_admin_id}",
        json={"role": "manager"},
    )

    assert response.status_code == 200
    assert response.json()["role"] == "manager"
    assert response.json()["is_superuser"] is False
