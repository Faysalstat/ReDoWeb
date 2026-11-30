"""Public (no login) content for client-ng's marketing pages."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db.session import get_db
from ..models import TrustedCompany
from ..schemas.site_content import PublicTrustedCompany, PublicTrustedCompanyListResponse
from ..services import trusted_company_service

router = APIRouter(prefix="/api/v1", tags=["site-content"])

LOGO_ROUTE_PREFIX = "/api/v1/trusted-companies/logos/"


def logo_url(company: TrustedCompany) -> str:
    return f"{LOGO_ROUTE_PREFIX}{company.logo_filename}"


@router.get("/trusted-companies", response_model=PublicTrustedCompanyListResponse)
def list_trusted_companies(db: Session = Depends(get_db)) -> PublicTrustedCompanyListResponse:
    """The footer's "Trusted by leading companies" strip, in display order."""
    return PublicTrustedCompanyListResponse(
        items=[
            PublicTrustedCompany(id=str(c.id), name=c.name, logo_url=logo_url(c))
            for c in trusted_company_service.list_all(db)
        ]
    )


@router.get("/trusted-companies/logos/{filename}", include_in_schema=False)
def get_trusted_logo(filename: str) -> FileResponse:
    path = trusted_company_service.logo_path(Path(get_settings().storage_root), filename)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    # Every upload gets a new random name, so a file never changes in place.
    return FileResponse(
        path,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )
