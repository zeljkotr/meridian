from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.database import get_db
from app.models.user import User
from app.services.security import hash_password


router = APIRouter(prefix="/users", tags=["User Management"])

UserRole = Literal["admin", "manager", "finance", "employee"]


class UserCreate(BaseModel):
    full_name: str = Field(min_length=1, max_length=150)
    email: EmailStr
    password: str = Field(min_length=12, max_length=200)
    role: UserRole = "employee"

    @field_validator("full_name", mode="before")
    @classmethod
    def normalize_full_name(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("Full name cannot be empty.")
        return value


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=150)
    email: EmailStr | None = None
    role: UserRole | None = None
    is_active: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_explicit_nulls(cls, values):
        if isinstance(values, dict):
            null_fields = [
                field for field, value in values.items()
                if field in {"full_name", "email", "role", "is_active"}
                and value is None
            ]
            if null_fields:
                raise ValueError(
                    "These fields cannot be null: " + ", ".join(null_fields)
                )
        return values

    @field_validator("full_name", mode="before")
    @classmethod
    def normalize_full_name(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("Full name cannot be empty.")
        return value


class UserItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    email: EmailStr
    role: str
    is_active: bool
    is_superuser: bool


def serialize_user(user: User) -> dict:
    role = "admin" if user.is_superuser else user.role
    if role not in {"manager", "finance", "employee"}:
        role = "employee"

    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "role": role,
        "is_active": user.is_active,
        "is_superuser": user.is_superuser,
    }


def ensure_admin_count(db: Session, target: User, new_role: str) -> None:
    removing_admin = target.is_superuser and new_role != "admin"
    deactivating_admin = target.is_superuser and not target.is_active

    if removing_admin or deactivating_admin:
        active_admins = (
            db.query(User)
            .filter(User.is_superuser.is_(True), User.is_active.is_(True))
            .count()
        )
        if active_admins <= 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The last active administrator cannot be removed or deactivated.",
            )


@router.get("", response_model=list[UserItem])
def list_users(
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    users = db.query(User).order_by(User.full_name.asc(), User.id.asc()).all()
    return [serialize_user(user) for user in users]


@router.post("", response_model=UserItem, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    email = str(payload.email).strip().lower()

    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    role = payload.role
    user = User(
        full_name=payload.full_name.strip(),
        email=email,
        hashed_password=hash_password(payload.password),
        is_active=True,
        is_superuser=(role == "admin"),
        role=role,
    )

    db.add(user)
    db.commit()
    db.refresh(user)
    return serialize_user(user)


@router.patch("/{user_id}", response_model=UserItem)
def update_user(
    user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")

    changes = payload.model_dump(exclude_unset=True)

    if "email" in changes and changes["email"] is not None:
        email = str(changes["email"]).strip().lower()
        duplicate = (
            db.query(User)
            .filter(User.email == email, User.id != user.id)
            .first()
        )
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            )
        changes["email"] = email

    new_role = changes.get("role", "admin" if user.is_superuser else user.role)
    new_active = changes.get("is_active", user.is_active)

    if user.id == admin.id and (
        new_role != "admin" or new_active is False
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot remove your own administrator access.",
        )

    if user.is_superuser and (
        new_role != "admin" or new_active is False
    ):
        active_admins = (
            db.query(User)
            .filter(User.is_superuser.is_(True), User.is_active.is_(True))
            .count()
        )
        if active_admins <= 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The last active administrator cannot be removed or deactivated.",
            )

    if "full_name" in changes and changes["full_name"] is not None:
        changes["full_name"] = changes["full_name"].strip()

    for field, value in changes.items():
        setattr(user, field, value)

    if "role" in changes:
        user.is_superuser = changes["role"] == "admin"
        user.role = changes["role"]

    db.commit()
    db.refresh(user)
    return serialize_user(user)


@router.post("/{user_id}/activate", response_model=UserItem)
def activate_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")

    user.is_active = True
    db.commit()
    db.refresh(user)
    return serialize_user(user)


@router.post("/{user_id}/deactivate", response_model=UserItem)
def deactivate_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")

    if user.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot deactivate your own account.",
        )

    if user.is_superuser:
        active_admins = (
            db.query(User)
            .filter(User.is_superuser.is_(True), User.is_active.is_(True))
            .count()
        )
        if active_admins <= 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The last active administrator cannot be deactivated.",
            )

    user.is_active = False
    db.commit()
    db.refresh(user)
    return serialize_user(user)
