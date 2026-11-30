from datetime import datetime

from pydantic import BaseModel


class AdminTrustedCompanyRow(BaseModel):
    id: str
    name: str
    logo_url: str
    sort_order: int
    updated_at: datetime | None = None
    updated_by_admin_id: str | None = None


class AdminTrustedCompanyListResponse(BaseModel):
    items: list[AdminTrustedCompanyRow]
