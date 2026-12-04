from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.database import get_db
from app.models.financial_settings import WorkspaceFinancialSettings
from app.models.user import User


router = APIRouter(
    prefix="/financial-settings",
    tags=["Financial Settings"],
)


class FinancialSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_vat_rate: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)
    financial_year: Literal["Calendar year", "Custom financial year"]
    accounting_method: Literal["Accrual", "Cash"]
    show_tax_breakdown: bool
    include_payment_details: bool
    enable_multi_currency_records: bool


FIELDS = tuple(FinancialSettingsUpdate.model_fields.keys())

DEFAULTS = {
    "default_vat_rate": Decimal("20.00"),
    "financial_year": "Calendar year",
    "accounting_method": "Accrual",
    "show_tax_breakdown": True,
    "include_payment_details": True,
    "enable_multi_currency_records": True,
}


def serialize_settings(item):
    return {
        "id": item.id,
        **{name: getattr(item, name) for name in FIELDS},
        "updated_at": item.updated_at,
    }


@router.get("")
def read_financial_settings(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    item = db.query(WorkspaceFinancialSettings).filter(
        WorkspaceFinancialSettings.id == 1
    ).first()

    if item is None:
        return {"id": 1, **DEFAULTS, "updated_at": None}

    return serialize_settings(item)


@router.put("")
def update_financial_settings(
    payload: FinancialSettingsUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    data = payload.model_dump()
    item = db.query(WorkspaceFinancialSettings).filter(
        WorkspaceFinancialSettings.id == 1
    ).first()

    if item is None:
        item = WorkspaceFinancialSettings(id=1, **data)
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
