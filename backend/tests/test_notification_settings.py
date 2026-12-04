from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.notification_settings import WorkspaceNotificationSettings


def test_notification_settings_workspace_access_and_validation():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()
    Base.metadata.create_all(
        bind=connection,
        tables=[WorkspaceNotificationSettings.__table__],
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
            email="notification-settings-admin@example.invalid",
            full_name="Notification Settings Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        regular_user = User(
            email="notification-settings-user@example.invalid",
            full_name="Notification Settings User",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add_all([admin, regular_user])
        db.commit()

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

        response = client.get("/api/notification-settings")
        assert response.status_code == 200, response.text
        defaults = response.json()
        assert defaults["email_new_incoming"] is True
        assert defaults["desktop_sound_alerts"] is False
        assert defaults["delivery_preference"] == "Immediately"
        assert defaults["quiet_hours_start"] == "22:00"
        assert defaults["quiet_hours_end"] == "07:00"

        payload = {
            "email_new_incoming": False,
            "email_task_assignments": True,
            "email_invoice_activity": False,
            "email_system_alerts": True,
            "desktop_notifications": True,
            "desktop_new_email": False,
            "desktop_task_reminders": True,
            "desktop_sound_alerts": True,
            "delivery_preference": "Daily summary",
            "quiet_hours_start": "23:30",
            "quiet_hours_end": "06:30",
        }

        response = client.put("/api/notification-settings", json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["delivery_preference"] == "Daily summary"
        assert response.json()["quiet_hours_start"] == "23:30"

        response = client.get("/api/notification-settings")
        assert response.status_code == 200, response.text
        saved = response.json()
        for field, value in payload.items():
            assert saved[field] == value

        current_user["value"] = regular_user

        response = client.get("/api/notification-settings")
        assert response.status_code == 200, response.text
        saved_regular = response.json()
        for field, value in payload.items():
            assert saved_regular[field] == value

        response = client.put("/api/notification-settings", json=payload)
        assert response.status_code == 403, response.text

        current_user["value"] = admin

        invalid_time = {**payload, "quiet_hours_start": "25:00"}
        response = client.put("/api/notification-settings", json=invalid_time)
        assert response.status_code == 422, response.text

        invalid_delivery = {**payload, "delivery_preference": "Hourly"}
        response = client.put("/api/notification-settings", json=invalid_delivery)
        assert response.status_code == 422, response.text

        invalid_extra = {**payload, "unexpected": True}
        response = client.put("/api/notification-settings", json=invalid_extra)
        assert response.status_code == 422, response.text

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()
        if outer_transaction.is_active:
            outer_transaction.rollback()
        connection.close()
