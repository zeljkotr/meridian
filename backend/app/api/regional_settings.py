from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.database import get_db
from app.models.regional_settings import WorkspaceRegionalSettings
from app.models.user import User


router = APIRouter(prefix="/regional-settings", tags=["Regional & Localization"])

LANGUAGES = ("English", "Serbian", "German", "French")
COUNTRIES = ("Serbia", "United States", "United Kingdom", "Germany", "Other")
TIMEZONES = (
    "Europe/Belgrade", "UTC", "Europe/London",
    "Europe/Berlin", "America/New_York",
)
DATE_FORMATS = ("DD.MM.YYYY", "YYYY-MM-DD", "MM/DD/YYYY")
TIME_FORMATS = ("24-hour", "12-hour")
WEEK_DAYS = ("Monday", "Sunday")
DECIMAL_FORMATS = ("Comma (1.234,56)", "Dot (1,234.56)")
THOUSANDS_FORMATS = ("Dot", "Comma", "Space")


class RegionalSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Literal["English", "Serbian", "German", "French"]
    country: Literal["Serbia", "United States", "United Kingdom", "Germany", "Other"]
    timezone: Literal[
        "Europe/Belgrade", "UTC", "Europe/London",
        "Europe/Berlin", "America/New_York"
    ]
    date_format: Literal["DD.MM.YYYY", "YYYY-MM-DD", "MM/DD/YYYY"]
    time_format: Literal["24-hour", "12-hour"]
    first_day_of_week: Literal["Monday", "Sunday"]
    decimal_separator: Literal["Comma (1.234,56)", "Dot (1,234.56)"]
    thousands_separator: Literal["Dot", "Comma", "Space"]

    @model_validator(mode="after")
    def validate_separators(self):
        decimal_symbol = "," if self.decimal_separator.startswith("Comma") else "."
        thousands_symbol = {
            "Dot": ".", "Comma": ",", "Space": " "
        }[self.thousands_separator]
        if decimal_symbol == thousands_symbol:
            raise ValueError("Decimal and thousands separators must differ.")
        return self


FIELDS = tuple(RegionalSettingsUpdate.model_fields.keys())

DEFAULTS = {
    "language": "English",
    "country": "Serbia",
    "timezone": "Europe/Belgrade",
    "date_format": "DD.MM.YYYY",
    "time_format": "24-hour",
    "first_day_of_week": "Monday",
    "decimal_separator": "Comma (1.234,56)",
    "thousands_separator": "Dot",
}


def serialize_settings(item):
    return {
        "id": item.id,
        **{name: getattr(item, name) for name in FIELDS},
        "updated_at": item.updated_at,
    }


@router.get("")
def read_regional_settings(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    item = db.query(WorkspaceRegionalSettings).filter(
        WorkspaceRegionalSettings.id == 1
    ).first()

    if item is None:
        return {"id": 1, **DEFAULTS, "updated_at": None}

    return serialize_settings(item)


@router.put("")
def update_regional_settings(
    payload: RegionalSettingsUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    data = payload.model_dump()
    item = db.query(WorkspaceRegionalSettings).filter(
        WorkspaceRegionalSettings.id == 1
    ).first()

    if item is None:
        item = WorkspaceRegionalSettings(id=1, **data)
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
