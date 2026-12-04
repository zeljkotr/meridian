import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db
from app.database import engine
from app.main import app
from app.models import Base, User
from app.models.user_mfa import UserMFA
from app.models.security_settings import WorkspaceSecuritySettings
from app.services.security import hash_password, create_access_token
from app.services.totp import (
    generate_secret,
    encrypt_secret,
    hash_recovery_code,
    _totp_at,
)


@pytest.fixture
def mfa_test_env():
    assert engine.dialect.name == "postgresql"

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[
            User.__table__,
            UserMFA.__table__,
            WorkspaceSecuritySettings.__table__,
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
        user = User(
            email=f"mfa-{uuid4().hex}@example.invalid",
            full_name="MFA Test User",
            hashed_password=hash_password("SecureTestPassword123!"),
            is_active=True,
            is_superuser=False,
            role="employee",
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db

        client = TestClient(app, raise_server_exceptions=True)
        yield client, user, TestingSession

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def login(client, email, password="SecureTestPassword123!"):
    return client.post(
        "/api/auth/login",
        data={"username": email, "password": password},
    )


def test_login_without_mfa_returns_access_token(mfa_test_env):
    client, user, _ = mfa_test_env

    response = login(client, user.email)

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert response.json()["token_type"] == "bearer"


def test_workspace_policy_requires_mfa_enrollment(mfa_test_env):
    client, user, TestingSession = mfa_test_env

    db = TestingSession()
    db.add(
        WorkspaceSecuritySettings(
            id=1,
            two_factor_authentication=True,
        )
    )
    db.commit()
    db.close()

    response = login(client, user.email)

    assert response.status_code == 200
    data = response.json()
    assert data["mfa_setup_required"] is True
    assert data["setup_token"]
    assert "access_token" not in data

    setup = client.post(
        "/api/auth/2fa/setup",
        headers={"Authorization": f"Bearer {data['setup_token']}"},
    )
    assert setup.status_code == 200
    assert setup.json()["qr_code"].startswith("data:image/png;base64,")
    assert setup.json()["manual_secret"]


def test_mfa_enrollment_and_recovery_code_login(mfa_test_env):
    client, user, TestingSession = mfa_test_env

    setup = client.post(
        "/api/auth/2fa/setup",
        headers={"Authorization": f"Bearer {create_access_token(str(user.id))}"},
    )
    assert setup.status_code == 200

    secret = setup.json()["manual_secret"]
    code = _totp_at(secret, int(time.time()) // 30)

    confirmation = client.post(
        "/api/auth/2fa/confirm",
        headers={"Authorization": f"Bearer {create_access_token(str(user.id))}"},
        json={"code": code},
    )

    assert confirmation.status_code == 200
    result = confirmation.json()
    assert result["enabled"] is True
    assert len(result["recovery_codes"]) == 10
    assert "access_token" not in result

    recovery_code = result["recovery_codes"][0]

    login_response = login(client, user.email)
    assert login_response.status_code == 200
    challenge = login_response.json()
    assert challenge["mfa_required"] is True
    assert "access_token" not in challenge

    verified = client.post(
        "/api/auth/2fa/verify-login",
        json={
            "challenge_token": challenge["challenge_token"],
            "code": recovery_code,
        },
    )
    assert verified.status_code == 200
    assert verified.json()["access_token"]

    replay = client.post(
        "/api/auth/2fa/verify-login",
        json={
            "challenge_token": challenge["challenge_token"],
            "code": recovery_code,
        },
    )
    assert replay.status_code == 401

    db = TestingSession()
    record = db.query(UserMFA).filter_by(user_id=user.id).one()
    assert len(record.recovery_code_hashes) == 9
    db.close()


def test_totp_code_cannot_be_reused(mfa_test_env):
    client, user, _ = mfa_test_env

    setup = client.post(
        "/api/auth/2fa/setup",
        headers={"Authorization": f"Bearer {create_access_token(str(user.id))}"},
    )
    secret = setup.json()["manual_secret"]
    code = _totp_at(secret, int(time.time()) // 30)

    confirmation = client.post(
        "/api/auth/2fa/confirm",
        headers={"Authorization": f"Bearer {create_access_token(str(user.id))}"},
        json={"code": code},
    )
    assert confirmation.status_code == 200

    challenge = login(client, user.email).json()["challenge_token"]

    replay = client.post(
        "/api/auth/2fa/verify-login",
        json={"challenge_token": challenge, "code": code},
    )
    assert replay.status_code == 401


def test_workspace_policy_prevents_mfa_disable(mfa_test_env):
    client, user, TestingSession = mfa_test_env

    secret = generate_secret()
    db = TestingSession()
    db.add(
        WorkspaceSecuritySettings(
            id=1,
            two_factor_authentication=True,
        )
    )
    db.add(
        UserMFA(
            user_id=user.id,
            encrypted_secret=encrypt_secret(secret),
            enabled=True,
            recovery_code_hashes=[],
        )
    )
    db.commit()
    db.close()

    response = client.post(
        "/api/auth/2fa/disable",
        headers={"Authorization": f"Bearer {create_access_token(str(user.id))}"},
        json={
            "password": "SecureTestPassword123!",
            "code": "000000",
        },
    )

    assert response.status_code == 403
    assert "requires two-factor" in response.json()["detail"]


def test_invalid_mfa_attempts_trigger_lockout(mfa_test_env):
    client, user, TestingSession = mfa_test_env

    secret = generate_secret()
    db = TestingSession()
    db.add(
        UserMFA(
            user_id=user.id,
            encrypted_secret=encrypt_secret(secret),
            enabled=True,
            recovery_code_hashes=[],
        )
    )
    db.commit()
    db.close()

    challenge = login(client, user.email).json()["challenge_token"]

    for _ in range(5):
        response = client.post(
            "/api/auth/2fa/verify-login",
            json={
                "challenge_token": challenge,
                "code": "000000",
            },
        )
        assert response.status_code == 401

    locked = client.post(
        "/api/auth/2fa/verify-login",
        json={
            "challenge_token": challenge,
            "code": "000000",
        },
    )
    assert locked.status_code == 429
