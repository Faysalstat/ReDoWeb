"""Request/response schemas for the Phase 2 drafts API (routers/drafts.py).

`NewSiteAnswers` is the "Design a new website" wizard brief (PRD §4.1).
Every field is optional while drafting; PATCH validates only the keys it
receives (a partial), and `missing_fields()` is the strict check the submit
route (T4.7) runs. `RedesignAssetsAnswers` is the much smaller brief for the
redesign pop-up's "Generate with AI" (kind="redesign_assets").

Unknown keys are rejected (extra="forbid") so the stored JSON never collects
junk a later stage might trust.
"""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..ai import brief_industries

DraftKind = Literal["new", "redesign_assets"]
DraftRole = Literal["logo", "hero"]
StyleCard = Literal["modern", "minimal", "bold", "elegant", "playful"]
Goal = Literal["book", "call", "buy", "visit", "contact"]
# Home is always on; it may be sent but is never required.
PageKey = Literal["home", "about", "services", "contact", "faq", "gallery", "pricing", "team", "testimonials"]

MAX_SERVICES = 8
MAX_COLORS = 3
MAX_SOCIAL_LINKS = 8

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HOST_LABEL_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ServiceItem(_Strict):
    title: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)


class ContactInfo(_Strict):
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=254)
    address: str | None = Field(default=None, max_length=300)
    hours: str | None = Field(default=None, max_length=200)
    social_links: list[str] | None = Field(default=None, max_length=MAX_SOCIAL_LINKS)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        if value and not _EMAIL_RE.match(value):
            raise ValueError("Please enter a valid email address")
        return value or None

    @field_validator("social_links")
    @classmethod
    def _links(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [link.strip() for link in value if link and link.strip()]
        for link in cleaned:
            if len(link) > 300 or not _URL_RE.match(link):
                raise ValueError("Social links must be http(s) URLs of at most 300 characters")
        return cleaned


def normalize_domain(value: str) -> str:
    """A bare hostname like `example.com`: no scheme, path, port or spaces.
    Raises ValueError otherwise."""
    host = value.strip().lower().rstrip(".")
    if not host or len(host) > 253 or "." not in host:
        raise ValueError("Please enter a domain like example.com (no http:// or path)")
    if not all(_HOST_LABEL_RE.match(label) for label in host.split(".")):
        raise ValueError("Please enter a domain like example.com (no http:// or path)")
    if host.rsplit(".", 1)[1].isdigit():
        raise ValueError("Please enter a domain name, not an IP address")
    return host


class NewSiteAnswers(_Strict):
    # Step 1: business basics
    business_name: str | None = Field(default=None, max_length=120)
    industry: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    audience: str | None = Field(default=None, max_length=300)
    goal: Goal | None = None
    cta_text: str | None = Field(default=None, max_length=60)
    # Step 2: services / offerings
    services: list[ServiceItem] | None = Field(default=None, max_length=MAX_SERVICES)
    # Step 3: pages
    pages: list[PageKey] | None = None
    custom_page: str | None = Field(default=None, max_length=60)
    # Step 4: style
    style_card: StyleCard | None = None
    colors: list[str] | None = Field(default=None, max_length=MAX_COLORS)
    style_notes: str | None = Field(default=None, max_length=500)
    # Step 5: contact
    contact: ContactInfo | None = None
    contact_later: bool | None = None
    # Step 8: domain
    domain: str | None = Field(default=None, max_length=253)

    @field_validator("industry")
    @classmethod
    def _industry(cls, value: str | None) -> str | None:
        if value and not brief_industries.is_known_industry(value):
            raise ValueError("Unknown industry")
        return value or None

    @field_validator("pages")
    @classmethod
    def _pages(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return list(dict.fromkeys(value))  # de-duplicate, keep order

    @field_validator("colors")
    @classmethod
    def _colors(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        for color in value:
            if not _HEX_RE.match(color):
                raise ValueError("Colors must be hex values like #1A2B3C")
        return [color.upper() for color in value]

    @field_validator("domain")
    @classmethod
    def _domain(cls, value: str | None) -> str | None:
        if not value:
            return None
        return normalize_domain(value)

    def missing_fields(self) -> list[str]:
        """Required answers still missing (PRD §4.1). The logo/hero
        selections live on the draft row, not in answers, so the submit
        route checks those separately."""
        missing = [
            name
            for name in ("business_name", "industry", "description")
            if not (getattr(self, name) or "").strip()
        ]
        if not self.services:
            missing.append("services")
        if not self.style_card:
            missing.append("style_card")
        return missing

    def is_complete(self) -> bool:
        return not self.missing_fields()


class RedesignAssetsAnswers(_Strict):
    url: str | None = Field(default=None, max_length=2048)
    business_name: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=500)


ANSWER_MODELS: dict[str, type[_Strict]] = {"new": NewSiteAnswers, "redesign_assets": RedesignAssetsAnswers}


class DraftCreateRequest(BaseModel):
    kind: DraftKind


class DraftPatchRequest(BaseModel):
    answers: dict


class DraftSelectRequest(BaseModel):
    role: DraftRole
    candidate_id: str = Field(min_length=1, max_length=64)


class DraftBatchSummary(BaseModel):
    batch_id: str
    role: str
    status: str
    is_free: bool
    charged_credits: int
    passed_count: int
    created_at: datetime | None = None


class DraftResponse(BaseModel):
    draft_id: str
    kind: str
    answers: dict
    selected_logo: str | None = None
    selected_hero: str | None = None
    # candidate_id of the selection, for GET /drafts/{id}/images/{candidate_id}.
    selected_logo_id: str | None = None
    selected_hero_id: str | None = None
    batches: list[DraftBatchSummary] = []
    free_batches_left_today: int
    expires_at: datetime
    submitted_project_id: str | None = None
    missing_fields: list[str] = []


class IndustryItem(BaseModel):
    key: str
    label: str
    category: str


class IndustriesResponse(BaseModel):
    industries: list[IndustryItem]
