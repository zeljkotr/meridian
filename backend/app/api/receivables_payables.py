from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.database import get_db
from app.models.user import User
from app.services.receivables_payables import build_receivables_payables

router = APIRouter(
    prefix="/api/receivables-payables",
    tags=["Receivables & Payables"],
)


@router.get("")
def receivables_payables(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    direction: Optional[str] = Query(None, pattern="^(incoming|outgoing)$"),
    status: Optional[str] = Query(None, pattern="^(open|overdue|paid)$"),
    aging: Optional[str] = Query(
        None,
        pattern="^(current|1_30|31_60|61_90|over_90|undated)$",
    ),
    search: Optional[str] = Query(None, max_length=200),
    as_of: Optional[date] = Query(None),
):
    owner_id = None if current_user.is_superuser else current_user.id

    return build_receivables_payables(
        db,
        owner_id=owner_id,
        direction=direction,
        status=status,
        aging=aging,
        search=search,
        as_of=as_of,
    )
