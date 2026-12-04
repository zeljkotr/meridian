from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.database import get_db
from app.models.security_settings import WorkspaceSecuritySettings
from app.models.user import User


router = APIRouter(
    prefix="/security-settings",
    tags=["Security Settings"],
)


class SecuritySettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strong_password_policy: bool
    session_expiration: bool
    login_protection: bool
    two_factor_authentication: bool
    session_timeout: Literal[
        "15 minutes", "30 minutes", "1 hour", "4 hours", "8 hours"
    ]
    concurrent_sessions: Literal[
        "Allow multiple sessions", "Single session per user"
    ]
    audit_log: bool
    login_history: bool
    administrator_alerts: bool


DEFAULTS = {
    "strong_password_policy": True,
    "session_expiration": True,
    "login_protection": True,
    "two_factor_authentication": False,
    "session_timeout": "1 hour",
    "concurrent_sessions": "Allow multiple sessions",
    "audit_log": True,
    "login_history": True,
    "administrator_alerts": True,
}


def serialize_settings(item):
    return {
        "id": item.id,
        **{
            name: getattr(item, name)
            for name in DEFAULTS
        },
        "updated_at": item.updated_at,
    }


@router.get("")
def read_security_settings(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    item = db.query(WorkspaceSecuritySettings).filter(
        WorkspaceSecuritySettings.id == 1
    ).first()

    if item is None:
        return {"id": 1, **DEFAULTS, "updated_at": None}

    return serialize_settings(item)


@router.put("")
def update_security_settings(
    payload: SecuritySettingsUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    data = payload.model_dump()

    item = db.query(WorkspaceSecuritySettings).filter(
        WorkspaceSecuritySettings.id == 1
    ).first()

    if item is None:
        item = WorkspaceSecuritySettings(id=1, **data)
        db.add(item)
    else:
        for name, value in data.items():
            setattr(item, name, value)

    try:
        db.commit()
        db.refresh(item)
    except Exception:
        db.rollback()
        raise

    return serialize_settings(item)
