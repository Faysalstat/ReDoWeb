"""Shared Pydantic contract for both scraped.json (deterministic extraction
output) and blueprint.json (post-review output) -- same shape for both, see
docs/blueprint-json-pipeline-plan.md.

Every field has a safe empty default so a freshly constructed model always
serializes all of its keys via model_dump(), satisfying the "section key is
always present, empty if not found" rule -- callers should never need to
special-case a missing key, only an empty value.

Image-reference fields (logo, favicon, background_image, image, icon_image,
photo, badge_image) hold only the project-root-relative storage_path string
already produced by crawler/assets.py -- never a full asset object, never
fabricated by the AI review step.
"""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, field_validator, model_serializer, model_validator


class _OmitsDefaultPlaceholderFields(BaseModel):
    """Phase 2 (new-site) placeholder fields are additive and optional. So
    that a redesign document -- which never has any placeholder -- dumps to
    exactly the same JSON as before they existed (scraped.json/blueprint.json
    on disk, the blueprint.json copied into generated/{tier}/full/, API
    responses, _dedupe_items' keys), each listed field is left out of the
    dump while it still holds its default value. Loading is unaffected: a
    missing key simply takes the default."""

    _omit_when_default: ClassVar[dict[str, object]] = {}

    @model_serializer(mode="wrap")
    def _drop_default_placeholder_fields(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            for name, default in self._omit_when_default.items():
                if name in data and data[name] == default:
                    del data[name]
        return data


class ColorPalette(BaseModel):
    primary: str
    secondary: str
    accent: str


class Fonts(BaseModel):
    heading: str
    body: str


class NavLink(BaseModel):
    label: str
    href: str


class SocialLink(BaseModel):
    platform: str
    url: str


class MetaBlock(BaseModel):
    site_name: str
    tagline: str = ""
    logo: str | None = None
    colors: ColorPalette
    fonts: Fonts
    tone: str = ""
    favicon: str | None = None
    # AI-classified (blueprint_review.py's meta call), constrained to
    # whichever prompt-template categories currently have an active
    # template -- used only to narrow site_generator's random template
    # choice to a matching category. Blank on failure/no-match, same
    # degrade-on-failure pattern as tone/tagline; never blocks generation.
    site_category: str = ""


class HeroSection(BaseModel):
    headline: str = ""
    subheadline: str = ""
    cta_text: str = ""
    cta_href: str = ""
    background_image: str | None = None


class AboutSection(BaseModel):
    heading: str = ""
    body: str = ""
    image: str | None = None


class ServiceItem(BaseModel):
    title: str
    description: str = ""
    icon_image: str | None = None


class FaqItem(BaseModel):
    question: str
    answer: str = ""


class CtaSection(BaseModel):
    heading: str = ""
    body: str = ""
    cta_text: str = ""
    cta_href: str = ""


class FooterSection(BaseModel):
    links: list[NavLink] = []
    social_links: list[SocialLink] = []
    copyright_text: str = ""


def _require_empty_placeholder(item: BaseModel, content_fields: tuple[str, ...]) -> None:
    """A placeholder item is an empty "add your own" box (PRD FR-P2-16): it
    may carry a `label` but never content. Enforced here so no caller can
    attach an invented quote/name/price to something flagged placeholder.
    Non-placeholder items keep exactly their old validation."""
    if not getattr(item, "placeholder", False):
        return
    filled = [name for name in content_fields if getattr(item, name)]
    if filled:
        raise ValueError(f"placeholder item must not carry content: {', '.join(filled)}")


_PLACEHOLDER_ITEM_DEFAULTS: dict[str, object] = {"placeholder": False, "label": ""}


class TestimonialItem(_OmitsDefaultPlaceholderFields):
    _omit_when_default: ClassVar[dict[str, object]] = _PLACEHOLDER_ITEM_DEFAULTS

    quote: str
    author: str = ""
    role: str = ""
    # Phase 2 new sites only: an empty "add your own" box, with `label` as
    # its prompt text (e.g. "Add your first testimonial here").
    placeholder: bool = False
    label: str = ""

    @model_validator(mode="after")
    def _placeholder_is_empty(self):
        _require_empty_placeholder(self, ("quote", "author", "role"))
        return self


class GalleryItem(BaseModel):
    image: str
    caption: str = ""


class TeamMember(_OmitsDefaultPlaceholderFields):
    _omit_when_default: ClassVar[dict[str, object]] = _PLACEHOLDER_ITEM_DEFAULTS

    name: str
    role: str = ""
    bio: str = ""
    photo: str | None = None
    placeholder: bool = False
    label: str = ""

    @model_validator(mode="after")
    def _placeholder_is_empty(self):
        _require_empty_placeholder(self, ("name", "role", "bio", "photo"))
        return self


class PricingPlan(_OmitsDefaultPlaceholderFields):
    _omit_when_default: ClassVar[dict[str, object]] = _PLACEHOLDER_ITEM_DEFAULTS

    plan: str
    price: str = ""
    features: list[str] = []
    placeholder: bool = False
    label: str = ""

    @model_validator(mode="after")
    def _placeholder_is_empty(self):
        _require_empty_placeholder(self, ("plan", "price", "features"))
        return self


class StatItem(BaseModel):
    number: str
    label: str = ""


class CredentialItem(BaseModel):
    name: str = ""
    badge_image: str | None = None


CONTACT_FIELD_NAMES = ("address", "email", "phone", "hours", "map")


class ContactSection(_OmitsDefaultPlaceholderFields):
    _omit_when_default: ClassVar[dict[str, object]] = {"placeholder_fields": []}

    address: str = ""
    email: str = ""
    phone: str = ""
    hours: str = ""
    map: str | None = None
    # Phase 2 new sites only: which of the fields above hold an obviously
    # fake placeholder value (PRD FR-P2-15), e.g. ["phone", "email"].
    placeholder_fields: list[str] = []

    @field_validator("placeholder_fields")
    @classmethod
    def _known_unique_fields(cls, value: list[str]) -> list[str]:
        unknown = [name for name in value if name not in CONTACT_FIELD_NAMES]
        if unknown:
            raise ValueError(f"unknown contact field(s) in placeholder_fields: {', '.join(unknown)}")
        return list(dict.fromkeys(value))


class BlogItem(BaseModel):
    title: str
    excerpt: str = ""
    date: str = ""


class AdditionalSection(BaseModel):
    """Real content found on the page that doesn't match any of the 14
    named section types above -- the schema's 16 keys are a template of
    common sections, not an exhaustive/closed contract. Preserves such
    content under its own site-derived heading (key/title) instead of
    dropping it or force-fitting it into the wrong bucket (e.g. into
    `about`)."""

    key: str
    title: str
    body: str = ""
    items: list[str] = []
    images: list[str] = []


class PageSections(BaseModel):
    hero: HeroSection = HeroSection()
    about: AboutSection = AboutSection()
    services_features: list[ServiceItem] = []
    faq: list[FaqItem] = []
    cta_section: CtaSection = CtaSection()
    footer: FooterSection = FooterSection()
    testimonials: list[TestimonialItem] = []
    gallery_portfolio: list[GalleryItem] = []
    team: list[TeamMember] = []
    pricing: list[PricingPlan] = []
    stats_social_proof: list[StatItem] = []
    credentials_awards: list[CredentialItem] = []
    contact: ContactSection = ContactSection()
    blog_news: list[BlogItem] = []
    additional_sections: list[AdditionalSection] = []


# Section keys the AI review step is allowed to rewrite (Mandatory,
# text-bearing). Kept here (not in blueprint_review.py) since it's a
# property of the schema itself -- the one place both the extraction and
# review modules can import it from without a circular import.
MANDATORY_TEXT_SECTIONS = ("hero", "about", "services_features", "faq", "cta_section")

# All Optional/no-fabrication section keys -- the review step must never
# populate these when empty, and never receive them in an LLM request.
OPTIONAL_SECTIONS = (
    "testimonials",
    "gallery_portfolio",
    "team",
    "pricing",
    "stats_social_proof",
    "credentials_awards",
    "contact",
    "blog_news",
)


class PageImage(BaseModel):
    """One image found on the page, regardless of whether it was also
    assigned to a specific section field -- exists so that every downloaded
    image is visible somewhere in the JSON (not just the handful picked out
    for logo/hero/icon/etc. roles), so a reviewing LLM always has the full
    set of real images to choose from."""

    path: str
    alt: str = ""


class PageBlueprint(BaseModel):
    page_url: str
    sections: PageSections = PageSections()
    all_images: list[PageImage] = []


class BlueprintDocument(BaseModel):
    model_config = ConfigDict(extra="ignore")

    meta: MetaBlock
    navigation: list[NavLink] = []
    pages: list[PageBlueprint]
