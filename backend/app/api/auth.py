from datetime import datetime, timedelta, timezone
import jwt

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm, OAuth2PasswordBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.config import settings
from app.database import get_db
from app.models.user import User
from app.models.user_mfa import UserMFA
from app.models.security_settings import WorkspaceSecuritySettings
from app.schemas.auth import TokenResponse, UserResponse
from app.services.security import (
    create_access_token,
    hash_password,
    verify_password,
    decode_access_token,
)
from app.services.totp import (
    decrypt_secret,
    encrypt_secret,
    generate_secret,
    generate_recovery_codes,
    hash_recovery_code,
    normalize_recovery_code,
    provisioning_uri,
    qr_data_uri,
    verify_totp,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])
mfa_bearer = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


class FirstRunSetupRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    password: str = Field(min_length=12, max_length=200)


class MFACodeRequest(BaseModel):
    challenge_token: str
    code: str = Field(min_length=6, max_length=32)


class SetupCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class DisableMFARequest(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=6, max_length=32)


def _workspace_requires_mfa(db: Session) -> bool:
    row = db.get(WorkspaceSecuritySettings, 1)
    return bool(row and row.two_factor_authentication)


def _limited_token(user_id: int, token_type: str, minutes: int = 5) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(user_id),
            "typ": token_type,
            "iat": now,
            "exp": now + timedelta(minutes=minutes),
        },
        settings.secret_key,
        algorithm="HS256",
    )


def _get_mfa_record(db: Session, user_id: int) -> UserMFA:
    record = db.scalar(select(UserMFA).where(UserMFA.user_id == user_id))
    if record is None:
        record = UserMFA(user_id=user_id, enabled=False, recovery_code_hashes=[])
        db.add(record)
        db.flush()
    return record


def _check_lock(record: UserMFA) -> None:
    now = datetime.now(timezone.utc)
    locked_until = record.locked_until
    if locked_until is not None:
        if locked_until.tzinfo is None:
            locked_until = locked_until.replace(tzinfo=timezone.utc)
        if locked_until > now:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many verification attempts. Try again later.",
            )


def _failed_attempt(db: Session, record: UserMFA) -> None:
    record.failed_attempts += 1
    if record.failed_attempts >= 5:
        record.failed_attempts = 0
        record.locked_until = datetime.now(timezone.utc) + timedelta(minutes=15)
    db.commit()


def _verify_user_code(
    db: Session,
    record: UserMFA,
    code: str,
    allow_recovery: bool = True,
) -> bool:
    _check_lock(record)

    if record.encrypted_secret:
        secret = decrypt_secret(record.encrypted_secret)
        counter = verify_totp(secret, code)
        if counter is not None:
            if record.last_totp_counter is not None and counter <= record.last_totp_counter:
                _failed_attempt(db, record)
                return False
            record.last_totp_counter = counter
            record.failed_attempts = 0
            record.locked_until = None
            db.commit()
            return True

    if allow_recovery:
        candidate = hash_recovery_code(code)
        hashes = list(record.recovery_code_hashes or [])
        if candidate in hashes:
            hashes.remove(candidate)
            record.recovery_code_hashes = hashes
            record.failed_attempts = 0
            record.locked_until = None
            db.commit()
            return True

    _failed_attempt(db, record)
    return False


def _limited_user(token: str, db: Session, allowed_types: set[str]) -> tuple[User, str | None]:
    try:
        payload = decode_access_token(token)
        token_type = payload.get("typ")
        if token_type not in allowed_types:
            raise ValueError("Invalid token type")
        user_id = int(payload["sub"])
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication credentials.",
        )

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication credentials.")
    return user, token_type


@router.get("/setup/status")
def setup_status(db: Session = Depends(get_db)):
    exists = db.scalar(
        select(User.id).where(User.is_superuser.is_(True)).limit(1)
    ) is not None
    return {"setup_required": not exists}


@router.post("/setup")
def first_run_setup(payload: FirstRunSetupRequest, db: Session = Depends(get_db)):
    existing_admin = db.scalar(
        select(User.id).where(User.is_superuser.is_(True)).limit(1)
    )
    if existing_admin is not None:
        raise HTTPException(status_code=409, detail="Initial administrator has already been created.")

    existing_email = db.scalar(
        select(User.id).where(User.email == payload.email).limit(1)
    )
    if existing_email is not None:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    admin = User(
        email=payload.email,
        full_name=payload.full_name,
        hashed_password=hash_password(payload.password),
        is_active=True,
        is_superuser=True,
        role="admin",
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    return {"created": True}


@router.post("/login")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = (
        db.query(User)
        .filter(User.email == form_data.username.lower())
        .first()
    )

    if user is None or not user.is_active or not verify_password(
        form_data.password, user.hashed_password
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    mfa = db.scalar(select(UserMFA).where(UserMFA.user_id == user.id))
    if mfa is not None and mfa.enabled:
        return {
            "mfa_required": True,
            "challenge_token": _limited_token(user.id, "mfa_pending"),
        }

    if _workspace_requires_mfa(db):
        return {
            "mfa_setup_required": True,
            "setup_token": _limited_token(user.id, "mfa_setup", 10),
        }

    return {"access_token": create_access_token(subject=str(user.id)), "token_type": "bearer"}


@router.post("/2fa/verify-login", response_model=TokenResponse)
def verify_login_mfa(payload: MFACodeRequest, db: Session = Depends(get_db)):
    user, _ = _limited_user(payload.challenge_token, db, {"mfa_pending"})
    record = db.scalar(select(UserMFA).where(UserMFA.user_id == user.id))
    if record is None or not record.enabled:
        raise HTTPException(status_code=401, detail="MFA is not enabled for this account.")

    if not _verify_user_code(db, record, payload.code):
        raise HTTPException(status_code=401, detail="Invalid verification code.")

    return {"access_token": create_access_token(subject=str(user.id)), "token_type": "bearer"}


@router.post("/2fa/setup")
def setup_mfa(
    token: str = Depends(mfa_bearer),
    db: Session = Depends(get_db),
):
    user, _ = _limited_user(token, db, {None, "mfa_setup"})
    record = _get_mfa_record(db, user.id)
    if record.enabled:
        raise HTTPException(status_code=409, detail="Two-factor authentication is already enabled.")

    secret = generate_secret()
    record.pending_secret = encrypt_secret(secret)
    db.commit()

    uri = provisioning_uri(secret, user.email)
    return {
        "qr_code": qr_data_uri(uri),
        "manual_secret": secret,
        "issuer": "MERIDIAN",
        "account": user.email,
    }


@router.post("/2fa/confirm")
def confirm_mfa_setup(
    payload: SetupCodeRequest,
    token: str = Depends(mfa_bearer),
    db: Session = Depends(get_db),
):
    user, token_type = _limited_user(token, db, {None, "mfa_setup"})
    record = _get_mfa_record(db, user.id)
    if record.enabled or not record.pending_secret:
        raise HTTPException(status_code=409, detail="Start a new MFA setup before confirming.")

    _check_lock(record)
    secret = decrypt_secret(record.pending_secret)
    counter = verify_totp(secret, payload.code)
    if counter is None:
        _failed_attempt(db, record)
        raise HTTPException(status_code=401, detail="Invalid verification code.")

    codes = generate_recovery_codes()
    record.encrypted_secret = record.pending_secret
    record.pending_secret = None
    record.enabled = True
    record.last_totp_counter = counter
    record.recovery_code_hashes = [hash_recovery_code(code) for code in codes]
    record.failed_attempts = 0
    record.locked_until = None
    db.commit()

    result = {"enabled": True, "recovery_codes": codes}
    if token_type == "mfa_setup":
        result["access_token"] = create_access_token(subject=str(user.id))
        result["token_type"] = "bearer"
    return result


@router.get("/2fa/status")
def mfa_status(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    record = db.scalar(select(UserMFA).where(UserMFA.user_id == current_user.id))
    return {
        "enabled": bool(record and record.enabled),
        "recovery_codes_remaining": len(record.recovery_code_hashes or []) if record and record.enabled else 0,
        "workspace_requires_mfa": _workspace_requires_mfa(db),
    }


@router.post("/2fa/disable")
def disable_mfa(
    payload: DisableMFARequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.password, current_user.hashed_password):
        raise HTTPException(status_code=401, detail="Password verification failed.")

    if _workspace_requires_mfa(db):
        raise HTTPException(status_code=403, detail="Workspace policy requires two-factor authentication.")

    record = db.scalar(select(UserMFA).where(UserMFA.user_id == current_user.id))
    if record is None or not record.enabled:
        return {"enabled": False}

    if not _verify_user_code(db, record, payload.code):
        raise HTTPException(status_code=401, detail="Invalid verification code.")

    db.delete(record)
    db.commit()
    return {"enabled": False}


@router.post("/2fa/users/{user_id}/reset")
def admin_reset_mfa(
    user_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    record = db.scalar(select(UserMFA).where(UserMFA.user_id == user_id))
    if record is not None:
        db.delete(record)
        db.commit()
    return {"reset": True, "user_id": user_id}


@router.get("/me", response_model=UserResponse)
def get_profile(current_user: User = Depends(get_current_user)):
    return current_user
