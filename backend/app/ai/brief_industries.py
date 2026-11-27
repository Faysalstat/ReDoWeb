"""Industry list for the "Design a new website" wizard (PRD FR-P2-4).

The one place friendly industry labels are mapped to a design-template
category (`business` / `service` / `portfolio`). The category becomes the
blueprint's `meta.site_category`, so template selection
(`prompt_template_service.get_active_template_filenames`) works unchanged.
client-ng reads this list from `GET /api/v1/drafts/industries` instead of
hardcoding it. Keys are stable (stored in draft answers); labels may change.
"""

from dataclasses import dataclass

CATEGORIES = ("business", "service", "portfolio")


@dataclass(frozen=True)
class Industry:
    key: str
    label: str
    category: str


INDUSTRIES: tuple[Industry, ...] = (
    Industry("restaurant_cafe", "Restaurant / café", "business"),
    Industry("retail_shop", "Shop / retail", "business"),
    Industry("hotel_travel", "Hotel / travel", "business"),
    Industry("real_estate", "Real estate", "business"),
    Industry("professional_services", "Accounting / legal / consulting", "business"),
    Industry("tech_startup", "Tech / software", "business"),
    Industry("nonprofit_community", "Non-profit / community", "business"),
    Industry("clinic_health", "Clinic / health", "service"),
    Industry("salon_beauty", "Salon / beauty / spa", "service"),
    Industry("fitness", "Gym / fitness / coaching", "service"),
    Industry("trades_home", "Trades / home services", "service"),
    Industry("cleaning", "Cleaning", "service"),
    Industry("education_tutoring", "Education / tutoring", "service"),
    Industry("events", "Events / wedding services", "service"),
    Industry("photographer", "Photographer", "portfolio"),
    Industry("designer_artist", "Designer / artist", "portfolio"),
    Industry("freelancer", "Freelancer", "portfolio"),
    Industry("other", "Other", "business"),
)

_BY_KEY = {industry.key: industry for industry in INDUSTRIES}
DEFAULT_CATEGORY = "business"


def industry_keys() -> tuple[str, ...]:
    return tuple(_BY_KEY)


def is_known_industry(key: str) -> bool:
    return key in _BY_KEY


def category_for(key: str | None) -> str:
    """Template category for an industry key; unknown or empty -> business."""
    industry = _BY_KEY.get(key or "")
    return industry.category if industry else DEFAULT_CATEGORY


def label_for(key: str | None) -> str | None:
    industry = _BY_KEY.get(key or "")
    return industry.label if industry else None
