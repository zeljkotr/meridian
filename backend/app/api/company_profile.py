import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from pathlib import Path
from PIL import Image
import io
import uuid

from app.api.deps import get_current_admin, get_current_user
from app.database import get_db
from app.models.company_profile import CompanyProfile
from app.models.user import User


router = APIRouter(prefix="/company-profile", tags=["Company Profile"])


class CompanyProfileUpdate(BaseModel):
    legal_company_name: str = Field(default="", max_length=255)
    display_name: str = Field(default="", max_length=255)
    registration_tax_id: str = Field(default="", max_length=100)
    vat_number: str = Field(default="", max_length=100)
    business_email: str = Field(default="", max_length=255)
    phone_number: str = Field(default="", max_length=50)
    website: str = Field(default="", max_length=500)
    industry: str = Field(default="", max_length=150)
    street_address: str = Field(default="", max_length=255)
    city: str = Field(default="", max_length=120)
    postal_code: str = Field(default="", max_length=30)
    country: str = Field(default="", max_length=120)
    logo_url: str = Field(default="", max_length=500)
    brand_name: str = Field(default="", max_length=255)
    document_footer_text: str = Field(default="", max_length=5000)


PROFILE_FIELDS = tuple(CompanyProfileUpdate.model_fields.keys())


def serialize_profile(profile):
    return {
        "id": profile.id,
        **{name: getattr(profile, name) or "" for name in PROFILE_FIELDS},
        "updated_at": profile.updated_at,
    }


@router.get("")
def read_company_profile(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    profile = db.query(CompanyProfile).filter(CompanyProfile.id == 1).first()
    if profile is None:
        return {"id": 1, **{name: "" for name in PROFILE_FIELDS}, "updated_at": None}
    return serialize_profile(profile)


@router.put("")
def update_company_profile(
    payload: CompanyProfileUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    data = {name: (value or "").strip() for name, value in payload.model_dump().items()}

    if not data["legal_company_name"]:
        raise HTTPException(status_code=422, detail="Legal company name is required.")

    email = data["business_email"]
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(status_code=422, detail="Business email address is invalid.")

    for field in ("website", "logo_url"):
        value = data[field]
        if not value:
            continue

        if field == "logo_url" and re.fullmatch(
            r"/static/company-logos/[a-f0-9]{32}\.(png|jpg|webp)", value
        ):
            continue

        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(
                status_code=422,
                detail=f"{field.replace('_', ' ').capitalize()} must be a valid HTTP or HTTPS URL.",
            )

    profile = db.query(CompanyProfile).filter(CompanyProfile.id == 1).first()
    if profile is None:
        profile = CompanyProfile(id=1, **data)
        db.add(profile)
    else:
        for name, value in data.items():
            setattr(profile, name, value)

    try:
        db.commit()
        db.refresh(profile)
    except Exception:
        db.rollback()
        raise

    return serialize_profile(profile)


@router.post("/logo")
async def upload_company_logo(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """Upload and store a validated company logo."""
    contents = await file.read(5 * 1024 * 1024 + 1)
    if not contents or len(contents) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Logo must be smaller than 5 MB.")

    try:
        image = Image.open(io.BytesIO(contents))
        image_format = (image.format or "").upper()

        formats = {
            "PNG": ("png", "PNG"),
            "JPEG": ("jpg", "JPEG"),
            "WEBP": ("webp", "WEBP"),
        }
        if image_format not in formats:
            raise HTTPException(
                status_code=415,
                detail="Unsupported logo format. Use PNG, JPG or WEBP.",
            )

        if image.width < 1 or image.height < 1 or image.width * image.height > 20_000_000:
            raise HTTPException(status_code=422, detail="Logo dimensions are too large.")

        image.load()
        extension, save_format = formats[image_format]

        if save_format == "JPEG" and image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        elif save_format == "PNG" and image.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            image = image.convert("RGBA")

        filename = f"{uuid.uuid4().hex}.{extension}"
        logo_dir = Path(__file__).resolve().parents[1] / "static" / "company-logos"
        logo_dir.mkdir(parents=True, exist_ok=True)
        destination = logo_dir / filename
        temp_destination = logo_dir / (filename + ".tmp")

        save_options = {"optimize": True}
        if save_format == "WEBP":
            save_options["quality"] = 90

        image.save(temp_destination, format=save_format, **save_options)
        temp_destination.replace(destination)

    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="The uploaded file is not a valid image.")

    logo_url = f"/static/company-logos/{filename}"

    profile = db.query(CompanyProfile).filter(CompanyProfile.id == 1).first()
    if profile is None:
        profile = CompanyProfile(id=1, logo_url=logo_url)
        db.add(profile)
    else:
        profile.logo_url = logo_url

    try:
        db.commit()
        db.refresh(profile)
    except Exception:
        db.rollback()
        destination.unlink(missing_ok=True)
        raise

    return {"logo_url": logo_url}
