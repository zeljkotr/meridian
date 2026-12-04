from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.database import get_db
from app.models.system_preferences import WorkspaceSystemPreferences
from app.models.user import User


router = APIRouter(prefix="/system-preferences", tags=["System Preferences"])

DEFAULTS = {
    "dashboard_summaries": True,
    "activity_indicators": True,
    "helpful_hints": True,
}


class SystemPreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dashboard_summaries: bool
    activity_indicators: bool
    helpful_hints: bool


def serialize(item):
    return {
        "id": item.id,
        "dashboard_summaries": item.dashboard_summaries,
        "activity_indicators": item.activity_indicators,
        "helpful_hints": item.helpful_hints,
        "updated_at": item.updated_at,
    }


@router.get("")
def read_system_preferences(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    item = db.query(WorkspaceSystemPreferences).filter(
        WorkspaceSystemPreferences.id == 1
    ).first()
    if item is None:
        return {"id": 1, **DEFAULTS, "updated_at": None}
    return serialize(item)


@router.put("")
def update_system_preferences(
    payload: SystemPreferencesUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    data = payload.model_dump()
    item = db.query(WorkspaceSystemPreferences).filter(
        WorkspaceSystemPreferences.id == 1
    ).first()

    if item is None:
        item = WorkspaceSystemPreferences(id=1)
        db.add(item)

    for name, value in data.items():
        setattr(item, name, value)

    db.commit()
    db.refresh(item)
    return serialize(item)
