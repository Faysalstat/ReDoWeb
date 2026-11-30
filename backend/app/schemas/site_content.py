from pydantic import BaseModel


class PublicTrustedCompany(BaseModel):
    id: str
    name: str
    # Path on the API origin, e.g. /api/v1/trusted-companies/logos/<file>.
    logo_url: str


class PublicTrustedCompanyListResponse(BaseModel):
    items: list[PublicTrustedCompany]
