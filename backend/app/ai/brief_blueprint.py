"""Deterministic (no-AI) mapping of a "Design a new website" wizard brief
into a schema-conformant BlueprintDocument -- the new-site equivalent of
blueprint_extraction.py (PRD-phase2 FR-P2-11). Its output is written as
`scraped.json` by the brief stage (T4.6) and then reviewed by the existing
blueprint_review.py exactly like a crawled site's.

Rules this module keeps in code, not in a prompt:
- **Colors are never chosen by AI** (FR-P2-14): the user's colors win, then
  the logo's pixel colors (`color_extraction.extract_colors_from_image`, the
  same fallback blueprint_extraction.py uses), then the style card palette.
- **Only facts from the brief** go into the document, plus two kinds of
  flagged placeholder (FR-P2-15/16/17), never anything realistic-looking:
  - contact phone/email/address/hours the user left blank (or skipped via
    "I'll change them later") get the obviously fake PLACEHOLDER_CONTACT
    values and are listed in `ContactSection.placeholder_fields`; `map` and
    social links are never invented;
  - a ticked Testimonials / Pricing / Team page gets exactly one empty
    `placeholder=True` item carrying only a PLACEHOLDER_LABELS label. These
    boxes go on that page only, never on home.
  FAQ, stats, credentials and blog stay at their empty defaults.
- **Every ticked page is present** (FR-P2-12), each with a synthetic
  `page_url` (`https://{domain or example.invalid}/{slug}`) so the full-site
  build's file naming (`site_generator._page_output_filename`) works
  unchanged: about -> about.html, "Our Story" -> our-story.html.
- Image fields only ever hold project-root-relative storage paths handed in
  by the caller (brand_assets/..., snapshot/image/...), never a URL.

`STYLE_CARDS` is the app's source of truth for the wizard's style cards
(the image agent imports it too); scripts/image_trial.py keeps its own copy
as a trial tool.
"""

import re
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from ..schemas.draft import NewSiteAnswers
from . import brief_industries
from .blueprint_extraction import SOCIAL_DOMAINS
from .blueprint_schema import (
    AboutSection,
    AdditionalSection,
    BlueprintDocument,
    ColorPalette,
    ContactSection,
    CtaSection,
    FooterSection,
    Fonts,
    GalleryItem,
    HeroSection,
    MetaBlock,
    NavLink,
    PageBlueprint,
    PageImage,
    PageSections,
    PricingPlan,
    ServiceItem,
    SocialLink,
    TeamMember,
    TestimonialItem,
)
from .color_extraction import extract_colors_from_image

PLACEHOLDER_DOMAIN = "example.invalid"

# PRD-phase2 FR-P2-15, exact strings: obviously fake, never realistic. The
# 555 prefix is reserved for fiction. Key order = ContactSection field order.
PLACEHOLDER_CONTACT: dict[str, str] = {
    "address": "123 Your Street, Your City",
    "email": "hello@yourbusiness.com",
    "phone": "+1 (555) 000-0000",
    "hours": "Mon–Fri 9:00–17:00",
}
# FR-P2-16: the prompt text of each empty "add your own" box, keyed by the
# PageSections field it goes into.
PLACEHOLDER_LABELS: dict[str, str] = {
    "testimonials": "Add your first testimonial here",
    "pricing": "Add your plans and prices here",
    "team": "Add a team member here",
}
DEFAULT_STYLE_CARD = "modern"

# palette: primary/secondary/accent; fonts must be names font_library
# accepts (pinned by a test); mood/photo match scripts/image_trial.py so the
# image agent's prompts read the same as in the trial.
STYLE_CARDS: dict[str, dict] = {
    "modern": {
        "palette": {"primary": "#2563EB", "secondary": "#0F172A", "accent": "#38BDF8"},
        "fonts": {"heading": "Inter Tight", "body": "Inter"},
        "tone": "modern, confident and clean",
        "mood": "modern, confident, clean",
        "photo": "contemporary editorial photography, crisp natural light, clean uncluttered backgrounds",
    },
    "minimal": {
        "palette": {"primary": "#111827", "secondary": "#E5E7EB", "accent": "#6B7280"},
        "fonts": {"heading": "Manrope", "body": "Inter"},
        "tone": "minimal, calm and quiet",
        "mood": "minimal, calm, quiet",
        "photo": "minimal photography, soft diffused daylight, lots of negative space, muted tones",
    },
    "bold": {
        "palette": {"primary": "#DC2626", "secondary": "#111827", "accent": "#FACC15"},
        "fonts": {"heading": "Archivo Black", "body": "Work Sans"},
        "tone": "bold, energetic and high-contrast",
        "mood": "bold, energetic, high-contrast",
        "photo": "punchy high-contrast photography, strong directional light, saturated colour accents",
    },
    "elegant": {
        "palette": {"primary": "#1F2937", "secondary": "#B08D57", "accent": "#F5F0E6"},
        "fonts": {"heading": "Cormorant Garamond", "body": "Manrope"},
        "tone": "elegant, refined and warm",
        "mood": "elegant, refined, warm",
        "photo": "refined warm photography, soft golden light, shallow depth of field, tasteful styling",
    },
    "playful": {
        "palette": {"primary": "#F97316", "secondary": "#22C55E", "accent": "#FACC15"},
        "fonts": {"heading": "Baloo 2", "body": "Nunito"},
        "tone": "playful, friendly and cheerful",
        "mood": "playful, friendly, cheerful",
        "photo": "bright cheerful photography, soft even light, colourful but tidy compositions",
    },
}

# Nav / page order. The custom page goes just before Contact.
PAGE_ORDER = ("home", "about", "services", "gallery", "pricing", "team", "testimonials", "faq", "contact")
PAGE_LABELS = {
    "home": "Home",
    "about": "About",
    "services": "Services",
    "gallery": "Gallery",
    "pricing": "Pricing",
    "team": "Team",
    "testimonials": "Testimonials",
    "faq": "FAQ",
    "contact": "Contact",
}
CUSTOM_PAGE_KEY = "custom"

GOAL_CTA_TEXT = {
    "book": "Book now",
    "call": "Call us",
    "buy": "Shop now",
    "visit": "Visit us",
    "contact": "Contact us",
}
GOAL_CTA_HEADING = {
    "book": "Ready to book?",
    "call": "Give us a call",
    "buy": "Ready to order?",
    "visit": "Come and visit us",
    "contact": "Get in touch",
}

_SLUG_UNSAFE_RE = re.compile(r"[^a-z0-9]+")
# Same set site_generator._page_output_filename refuses (it would fall back
# to page-N.html); kept local so this module doesn't import the generator.
_RESERVED_SLUGS = {"index", "sitemap", "robots", "llms", "style", "script"}


def style_card(key: str | None) -> dict:
    return STYLE_CARDS.get(key or "", STYLE_CARDS[DEFAULT_STYLE_CARD])


def slugify(text: str) -> str:
    return _SLUG_UNSAFE_RE.sub("-", text.lower()).strip("-")[:60].strip("-")


def _safe_rel_path(path: str | None) -> str | None:
    """A project-root-relative POSIX path, or ValueError. These paths are
    server-built by the caller; this is only a guard against a bug letting a
    URL, absolute path or `..` into an image field."""
    if not path:
        return None
    pure = PurePosixPath(path.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts or ":" in path:
        raise ValueError(f"Image path must be project-root-relative: {path!r}")
    return pure.as_posix()


def _site_pages(answers: NewSiteAnswers) -> list[tuple[str, str, str]]:
    """(key, label, slug) for every page, home first, in PAGE_ORDER. The
    custom page's slug is de-duplicated against the fixed ones."""
    ticked = set(answers.pages or [])
    pages = [(key, PAGE_LABELS[key], "" if key == "home" else key) for key in PAGE_ORDER if key == "home" or key in ticked]
    custom_title = (answers.custom_page or "").strip()
    if custom_title:
        used = {slug for _, _, slug in pages} | _RESERVED_SLUGS
        base = slugify(custom_title) or "page"
        slug, n = base, 2
        while slug in used:
            slug, n = f"{base}-{n}", n + 1
        insert_at = next((i for i, (key, _, _) in enumerate(pages) if key == "contact"), len(pages))
        pages.insert(insert_at, (CUSTOM_PAGE_KEY, custom_title, slug))
    return pages


def _resolve_colors(answers: NewSiteAnswers, logo_path: str | None, project_root: Path | None, card: dict) -> dict:
    if answers.colors:
        # User colors fill primary, secondary, accent in order; any role
        # they left open keeps the style card's color.
        roles = ("primary", "secondary", "accent")
        return {**card["palette"], **dict(zip(roles, answers.colors))}
    if logo_path and project_root is not None:
        colors = extract_colors_from_image(project_root / logo_path)
        if colors:
            return colors
    return dict(card["palette"])


def _social_links(urls: list[str] | None) -> list[SocialLink]:
    links = []
    for url in urls or []:
        lowered = url.lower()
        match = next((d for d in SOCIAL_DOMAINS if d in lowered), None)
        if match:
            platform = match.split(".")[0]
        else:
            host = (urlsplit(url).hostname or "").removeprefix("www.")
            platform = host.split(".")[0] if host else "website"
        links.append(SocialLink(platform=platform, url=url))
    return links


def _user_contact_value(answers: NewSiteAnswers, field: str) -> str:
    """What the user actually typed for a contact field ("" if blank). Only
    this feeds links (CTA tel:/mailto:) -- never a placeholder value."""
    contact = answers.contact
    return ((getattr(contact, field) if contact else None) or "").strip()


def _contact_section(answers: NewSiteAnswers) -> ContactSection:
    """User-typed values are kept as-is. Every one of phone/email/address/
    hours the user left blank -- whether or not they ticked "I'll change them
    later" (`contact_later`) -- gets its obvious-fake value from
    PLACEHOLDER_CONTACT and is listed in `placeholder_fields` (FR-P2-15).
    `map` is never placeholdered; it stays empty."""
    values: dict[str, str] = {}
    placeholder_fields: list[str] = []
    for field, fake in PLACEHOLDER_CONTACT.items():
        given = _user_contact_value(answers, field)
        if given:
            values[field] = given
        else:
            values[field] = fake
            placeholder_fields.append(field)
    return ContactSection(**values, placeholder_fields=placeholder_fields)


def _placeholder_items(key: str) -> dict[str, list]:
    """The single empty "add your own" box a ticked testimonials / pricing /
    team page gets (FR-P2-16). Built through the constructors so the schema's
    emptiness validator runs. Every other page gets nothing."""
    if key == "testimonials":
        return {"testimonials": [TestimonialItem(quote="", placeholder=True, label=PLACEHOLDER_LABELS["testimonials"])]}
    if key == "pricing":
        return {"pricing": [PricingPlan(plan="", placeholder=True, label=PLACEHOLDER_LABELS["pricing"])]}
    if key == "team":
        return {"team": [TeamMember(name="", placeholder=True, label=PLACEHOLDER_LABELS["team"])]}
    return {}


def _cta_href(answers: NewSiteAnswers, has_contact_page: bool) -> str:
    # Reads the user's own answers, not the ContactSection, so a placeholder
    # phone/email can never become a tel:/mailto: link.
    phone = _user_contact_value(answers, "phone")
    email = _user_contact_value(answers, "email")
    if answers.goal == "call" and phone:
        return "tel:" + re.sub(r"[^\d+]", "", phone)
    if has_contact_page:
        return "/contact"
    if email:
        return f"mailto:{email}"
    return ""


def build_scraped_document(
    answers: NewSiteAnswers,
    *,
    logo_path: str | None,
    hero_path: str | None,
    section_images: list[dict],
    domain: str | None,
    project_root: Path | None = None,
) -> BlueprintDocument:
    """The brief as a BlueprintDocument (scraped.json). `logo_path`,
    `hero_path` and each section image's `path` are project-root-relative;
    `project_root` is only used to open the logo for color extraction (skipped
    when None or the file is missing). `section_images` items are
    `{"path", "alt", "subject"}`."""
    card = style_card(answers.style_card)
    logo_path = _safe_rel_path(logo_path)
    hero_path = _safe_rel_path(hero_path)
    images = [
        {
            "path": _safe_rel_path(item["path"]),
            "alt": (item.get("alt") or "").strip(),
            "subject": (item.get("subject") or "").strip(),
        }
        for item in section_images or []
        if item.get("path")
    ]

    name = (answers.business_name or "").strip() or "Untitled Business"
    description = (answers.description or "").strip()
    audience = (answers.audience or "").strip()
    host = domain or PLACEHOLDER_DOMAIN

    site_pages = _site_pages(answers)
    keys = {key for key, _, _ in site_pages}
    navigation = [NavLink(label=label, href=f"/{slug}") for _, label, slug in site_pages]

    # Section images: one whose subject names a service becomes that
    # service's image; the first left over illustrates About.
    services = [
        ServiceItem(title=item.title, description=item.description or "") for item in answers.services or []
    ]
    unused = list(images)
    for service in services:
        match = next((img for img in unused if img["subject"].lower() == service.title.lower()), None)
        if match:
            service.icon_image = match["path"]
            unused.remove(match)
    about_image = unused[0]["path"] if unused else None

    cta_text = (answers.cta_text or "").strip() or GOAL_CTA_TEXT.get(answers.goal or "", "")
    cta_href = _cta_href(answers, "contact" in keys)
    about_body = description
    if audience:
        about_body = f"{about_body}\n\nWho we serve: {audience}" if about_body else f"Who we serve: {audience}"
    about = AboutSection(heading=f"About {name}", body=about_body, image=about_image)
    contact = _contact_section(answers)
    footer = FooterSection(
        links=list(navigation),
        social_links=_social_links(answers.contact.social_links if answers.contact else None),
        copyright_text=f"© {name}. All rights reserved.",
    )

    pages: list[PageBlueprint] = []
    for key, label, slug in site_pages:
        sections = PageSections(footer=footer.model_copy(deep=True))
        all_images: list[PageImage] = []
        if key == "home":
            sections.hero = HeroSection(
                headline=name,
                subheadline=description,
                cta_text=cta_text,
                cta_href=cta_href,
                background_image=hero_path,
            )
            sections.services_features = [s.model_copy() for s in services]
            sections.about = about.model_copy()
            sections.cta_section = CtaSection(
                heading=GOAL_CTA_HEADING.get(answers.goal or "", ""),
                body=audience,
                cta_text=cta_text,
                cta_href=cta_href,
            )
            # Home shows contact details too, so a one-page site keeps them.
            sections.contact = contact.model_copy(deep=True)
            if hero_path:
                all_images.append(PageImage(path=hero_path, alt=name))
            all_images += [PageImage(path=img["path"], alt=img["alt"]) for img in images]
        else:
            sections.hero = HeroSection(headline=label)
            if key == "about":
                sections.about = about.model_copy()
            elif key == "services":
                sections.services_features = [s.model_copy() for s in services]
            elif key == "contact":
                sections.contact = contact.model_copy(deep=True)
            elif key == "gallery":
                sections.gallery_portfolio = [GalleryItem(image=img["path"], caption=img["alt"]) for img in images]
            elif key == CUSTOM_PAGE_KEY:
                sections.additional_sections = [AdditionalSection(key=slug, title=label)]
            else:
                # testimonials / pricing / team: one empty "add your own" box
                # on their own page only (never on home). faq stays empty.
                for field, items in _placeholder_items(key).items():
                    setattr(sections, field, items)
            if key in ("about", "services", "gallery"):
                all_images = [PageImage(path=img["path"], alt=img["alt"]) for img in images]
        page_url = f"https://{host}/{slug}"
        pages.append(PageBlueprint(page_url=page_url, sections=sections, all_images=all_images))

    meta = MetaBlock(
        site_name=name,
        tagline=description,
        logo=logo_path,
        colors=ColorPalette(**_resolve_colors(answers, logo_path, project_root, card)),
        fonts=Fonts(**card["fonts"]),
        tone=card["tone"],
        site_category=brief_industries.category_for(answers.industry),
    )
    return BlueprintDocument(meta=meta, navigation=navigation, pages=pages)


# Call B's user message carries the brief; this keeps it bounded whatever
# the answers hold (every field is length-capped in schemas/draft.py, but
# together they can pass ~5k chars). Facts are listed most-important first,
# so a cut only ever drops the tail -- and a cut can only make the FAQ guard
# stricter (fewer brief facts to match), never looser.
MAX_BRIEF_TEXT_CHARS = 4000


def build_brief_text(answers: NewSiteAnswers) -> str:
    """The plain-text brief for review_blueprint(source_kind="new"): only
    what the user typed, one fact per line. Contact lines come from the
    user's own values, never from PLACEHOLDER_CONTACT, so a fake phone can
    never back an FAQ answer. Capped at MAX_BRIEF_TEXT_CHARS."""
    lines: list[str] = []

    def add(label: str, value: str | None) -> None:
        value = (value or "").strip()
        if value:
            lines.append(f"{label}: {value}")

    add("Business name", answers.business_name)
    add("Industry", brief_industries.label_for(answers.industry))
    add("What we do", answers.description)
    add("Audience", answers.audience)
    add("Main call to action", (answers.cta_text or "").strip() or GOAL_CTA_TEXT.get(answers.goal or "", ""))
    services = answers.services or []
    if services:
        lines.append("Services:")
        for item in services:
            description = (item.description or "").strip()
            lines.append(f"- {item.title}: {description}" if description else f"- {item.title}")
    for field, label in (("phone", "Phone"), ("email", "Email"), ("address", "Address"), ("hours", "Opening hours")):
        add(label, _user_contact_value(answers, field))
    text = "\n".join(lines)
    if len(text) > MAX_BRIEF_TEXT_CHARS:
        cut = text[:MAX_BRIEF_TEXT_CHARS]
        newline = cut.rfind("\n")
        text = cut[:newline] if newline > 0 else cut
    return text


def _content_type_for(path: str) -> str | None:
    suffix = PurePosixPath(path).suffix.lower()
    return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(suffix)


def build_metadata_stub(
    project_id: str,
    answers: NewSiteAnswers,
    *,
    domain: str | None,
    page_count: int,
    section_assets: list[dict],
) -> dict:
    """The new-site `metadata.json`: same keys crawl_service writes, plus
    `kind: "new"`. `pages` is empty (no crawled HTML, so blueprint_review
    finds no page files and the gap-check returns nothing). Section images
    are listed as `asset_type: "image"` so `site_generator._copy_images`,
    the full-site build and storage cleanup pick them up unchanged.
    `section_assets` items need a `storage_path` (project-root-relative) and
    may carry a `content_type`. `answers` is part of the signature for the
    brief stage's call site; nothing from it belongs in metadata today."""
    assets = []
    for item in section_assets or []:
        storage_path = _safe_rel_path(item.get("storage_path"))
        if not storage_path:
            continue
        assets.append(
            {
                "original_url": None,
                "asset_type": "image",
                "storage_path": storage_path,
                "content_type": item.get("content_type") or _content_type_for(storage_path),
            }
        )
    return {
        "project_id": project_id,
        "kind": "new",
        "source_url": f"https://{domain}/" if domain else None,
        "page_count": page_count,
        "pages": [],
        "assets": assets,
    }
