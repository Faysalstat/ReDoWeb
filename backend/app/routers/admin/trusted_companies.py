"""Admin CRUD for the "Trusted by leading companies" footer strip.

Create/update are multipart (name, sort_order, logo). The logo file is
written before the DB commit and removed again if the commit fails; a
replaced or deleted logo is removed only after the commit succeeds, so a
failure never leaves a row pointing at a missing file."""

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ...auth.dependencies import require_admin
from ...config import get_settings
from ...db.session import get_db
from ...models import TrustedCompany, User
from ...schemas.admin.trusted_companies import AdminTrustedCompanyListResponse, AdminTrustedCompanyRow
from ...services import trusted_company_service
from ...services.trusted_company_service import BrandAssetError, TrustedCompanyNotFoundError
from ..site_content import logo_url

router = APIRouter()


def _row(company: TrustedCompany) -> AdminTrustedCompanyRow:
    return AdminTrustedCompanyRow(
        id=str(company.id),
        name=company.name,
        logo_url=logo_url(company),
        sort_order=company.sort_order,
        updated_at=company.updated_at,
        updated_by_admin_id=str(company.updated_by_admin_id) if company.updated_by_admin_id else None,
    )


def _storage_root() -> Path:
    return Path(get_settings().storage_root)


async def _store_logo(upload: UploadFile) -> str:
    """Reads, re-encodes and writes an uploaded logo; returns its filename."""
    settings = get_settings()
    max_bytes = settings.trusted_logo_max_bytes
    data = await upload.read(max_bytes + 1)

    def _process_and_write() -> str:
        image = trusted_company_service.process_logo(
            data, max_bytes=max_bytes, max_side=settings.trusted_logo_max_side_px
        )
        return trusted_company_service.write_logo(_storage_root(), image)

    try:
        return await run_in_threadpool(_process_and_write)
    except BrandAssetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validated_name(name: str) -> str:
    try:
        return trusted_company_service.clean_name(name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/trusted-companies", response_model=AdminTrustedCompanyListResponse)
def list_trusted_companies(db: Session = Depends(get_db)) -> AdminTrustedCompanyListResponse:
    return AdminTrustedCompanyListResponse(items=[_row(c) for c in trusted_company_service.list_all(db)])


@router.post("/trusted-companies", response_model=AdminTrustedCompanyRow, status_code=201)
async def create_trusted_company(
    name: str = Form(...),
    sort_order: int = Form(0),
    logo: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminTrustedCompanyRow:
    clean = _validated_name(name)  # before writing any file
    filename = await _store_logo(logo)
    try:
        company = trusted_company_service.create(
            db, name=clean, logo_filename=filename, sort_order=sort_order, admin_id=current_admin.id
        )
        db.commit()
    except Exception:
        db.rollback()
        trusted_company_service.delete_logo_file(_storage_root(), filename)
        raise
    db.refresh(company)
    return _row(company)


@router.put("/trusted-companies/{company_id}", response_model=AdminTrustedCompanyRow)
async def update_trusted_company(
    company_id: uuid.UUID,
    name: str = Form(...),
    sort_order: int = Form(0),
    logo: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminTrustedCompanyRow:
    clean = _validated_name(name)
    if db.get(TrustedCompany, company_id) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    new_filename = await _store_logo(logo) if logo is not None and logo.filename else None
    try:
        company, replaced = trusted_company_service.update(
            db,
            company_id,
            name=clean,
            sort_order=sort_order,
            admin_id=current_admin.id,
            logo_filename=new_filename,
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        trusted_company_service.delete_logo_file(_storage_root(), new_filename)
        if isinstance(exc, TrustedCompanyNotFoundError):
            raise HTTPException(status_code=404, detail="Company not found") from exc
        raise
    trusted_company_service.delete_logo_file(_storage_root(), replaced)
    db.refresh(company)
    return _row(company)


@router.delete("/trusted-companies/{company_id}", status_code=204)
def delete_trusted_company(company_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    try:
        filename = trusted_company_service.delete(db, company_id)
    except TrustedCompanyNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Company not found") from exc
    db.commit()
    trusted_company_service.delete_logo_file(_storage_root(), filename)
    return Response(status_code=204)
