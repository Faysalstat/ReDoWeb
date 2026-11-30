"""Admin-managed "Trusted by leading companies" logos (client-ng footer).

Logos are re-encoded with brand_assets_service.process_image_bytes, so the
same rules apply as for user uploads: PNG / JPEG / WEBP only as detected by
Pillow, SVG rejected (the files are served from the API's own origin),
metadata stripped, downscaled.

Files live in {storage_root}/site_content/trusted_logos/ under a random,
server-built name ({32 hex}.{ext}). A new name on every upload means the
public route can cache forever; the old file is removed once the DB change
is committed. Storage cleanup only touches projects/ and drafts/, so this
folder is never swept.
"""

import re
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import TrustedCompany
from . import brand_assets_service
from .brand_assets_service import BrandAssetError, ProcessedImage

LOGOS_DIR = Path("site_content") / "trusted_logos"
MAX_NAME_LENGTH = 80
_FILENAME_RE = re.compile(r"^[0-9a-f]{32}\.(png|jpg|webp)$")


class TrustedCompanyNotFoundError(LookupError):
    pass




def clean_name(name: str) -> str:
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise ValueError("Company name is required.")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ValueError(f"Company name must be at most {MAX_NAME_LENGTH} characters.")
    return cleaned


# --- files -------------------------------------------------------------------


def process_logo(data: bytes, *, max_bytes: int, max_side: int) -> ProcessedImage:
    """Validates and re-encodes an uploaded logo. Raises BrandAssetError."""
    return brand_assets_service.process_image_bytes(data, "logo", max_bytes=max_bytes, max_side=max_side)


def logo_path(storage_root: Path, filename: str) -> Path | None:
    """Absolute path for a stored logo, or None if the name isn't one this
    service could have written (blocks traversal and anything unexpected)."""
    if not _FILENAME_RE.fullmatch(filename or ""):
        return None
    return Path(storage_root) / LOGOS_DIR / filename


def write_logo(storage_root: Path, image: ProcessedImage) -> str:
    """Writes the processed logo under a fresh random name and returns it."""
    target_dir = Path(storage_root) / LOGOS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{image.ext}"
    (target_dir / filename).write_bytes(image.data)
    return filename


def delete_logo_file(storage_root: Path, filename: str | None) -> None:
    """Best-effort removal; a missing file is not an error."""
    path = logo_path(storage_root, filename or "")
    if path is not None:
        path.unlink(missing_ok=True)


# --- rows --------------------------------------------------------------------


def list_all(db: Session) -> list[TrustedCompany]:
    return list(
        db.scalars(select(TrustedCompany).order_by(TrustedCompany.sort_order, TrustedCompany.created_at)).all()
    )


def _get(db: Session, company_id: uuid.UUID) -> TrustedCompany:
    company = db.get(TrustedCompany, company_id)
    if company is None:
        raise TrustedCompanyNotFoundError(f"no trusted company {company_id}")
    return company


def create(
    db: Session, *, name: str, logo_filename: str, sort_order: int, admin_id: uuid.UUID
) -> TrustedCompany:
    company = TrustedCompany(
        name=clean_name(name),
        logo_filename=logo_filename,
        sort_order=sort_order,
        updated_by_admin_id=admin_id,
    )
    db.add(company)
    db.flush()
    return company


def update(
    db: Session,
    company_id: uuid.UUID,
    *,
    name: str,
    sort_order: int,
    admin_id: uuid.UUID,
    logo_filename: str | None = None,
) -> tuple[TrustedCompany, str | None]:
    """Returns (company, replaced_logo_filename). The caller deletes the
    replaced file only after committing."""
    company = _get(db, company_id)
    company.name = clean_name(name)
    company.sort_order = sort_order
    company.updated_by_admin_id = admin_id
    replaced = None
    if logo_filename is not None and logo_filename != company.logo_filename:
        replaced = company.logo_filename
        company.logo_filename = logo_filename
    db.flush()
    return company, replaced


def delete(db: Session, company_id: uuid.UUID) -> str:
    """Deletes the row and returns its logo filename for the caller to
    remove after committing."""
    company = _get(db, company_id)
    filename = company.logo_filename
    db.delete(company)
    db.flush()
    return filename
