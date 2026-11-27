"""New-site placeholder facts and tel:/mailto: unlinking (PRD FR-P2-15/18/19).

Shared by seo_postprocess.finalize_seo (the SEO copy) and the download ZIP
builder (every new-site ZIP, so tiers and downloads that skipped SEO are
covered too). Pure functions: a blueprint and a parsed page in, results out.
A redesign blueprint has no placeholders, so every function here is a no-op
for it (facts unchanged, nothing unlinked).
"""

import re

from bs4 import BeautifulSoup

from .blueprint_schema import BlueprintDocument


def norm_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value)).strip().lower()


def digits(value: str) -> str:
    return re.sub(r"\D", "", str(value))


def real_items(items: list) -> list:
    # A placeholder=True item is an empty "add your own" box (new sites
    # only), not something the site states.
    return [item for item in items if not getattr(item, "placeholder", False)]


def blueprint_facts(blueprint: BlueprintDocument) -> dict:
    """What the original site actually stated -- the only facts structured
    data may claim. Placeholder contact values (`placeholder_fields`) and
    placeholder boxes are new-site sample content, never facts; a redesign
    blueprint has neither, so its facts are unchanged."""
    phones, emails, addresses = set(), set(), []
    has = {"testimonials": False, "pricing": False, "credentials": False}
    for page in blueprint.pages:
        sections = page.sections
        fake = set(sections.contact.placeholder_fields)
        if sections.contact.phone and "phone" not in fake:
            phones.add(digits(sections.contact.phone))
        if sections.contact.email and "email" not in fake:
            emails.add(sections.contact.email.strip().lower())
        if sections.contact.address and "address" not in fake:
            addresses.append(norm_text(sections.contact.address))
        has["testimonials"] |= bool(real_items(sections.testimonials))
        has["pricing"] |= bool(real_items(sections.pricing))
        has["credentials"] |= bool(sections.credentials_awards)
    return {"phones": {p for p in phones if p}, "emails": emails, "address_text": " ".join(addresses), **has}


def placeholder_contact_values(blueprint: BlueprintDocument) -> dict:
    """The fake phone numbers (digits only) and emails (lowercased) a new
    site's blueprint carries in `placeholder_fields`. Empty for a redesign."""
    phones, emails = set(), set()
    for page in blueprint.pages:
        contact = page.sections.contact
        if contact.phone and "phone" in contact.placeholder_fields and digits(contact.phone):
            phones.add(digits(contact.phone))
        if contact.email and "email" in contact.placeholder_fields:
            emails.add(contact.email.strip().lower())
    return {"phones": phones, "emails": emails}


def blueprint_has_placeholders(blueprint: BlueprintDocument) -> bool:
    """True when any page has a placeholder contact field or an empty
    placeholder box -- i.e. only ever for a new site."""
    for page in blueprint.pages:
        sections = page.sections
        if sections.contact.placeholder_fields:
            return True
        for items in (sections.testimonials, sections.pricing, sections.team):
            if any(getattr(item, "placeholder", False) for item in items):
                return True
    return False


def is_placeholder_target(href: str, placeholders: dict, facts: dict) -> bool:
    scheme, _, target = href.strip().partition(":")
    scheme = scheme.lower()
    if scheme == "tel":
        number = digits(target)
        if len(number) < 7 or number in facts["phones"]:
            return False
        return any(number[-7:] == p[-7:] for p in placeholders["phones"])
    if scheme == "mailto":
        email = target.split("?", 1)[0].strip().lower()
        return bool(email) and email in placeholders["emails"] and email not in facts["emails"]
    return False


def unlink_placeholder_contacts(soup: BeautifulSoup, placeholders: dict, facts: dict) -> list[str]:
    """A tel:/mailto: link to a fake placeholder value would dial/mail a
    number nobody owns: replace the <a> with its contents (the visible
    sample text stays). Returns the removed hrefs, in page order."""
    removed = []
    for link in soup.find_all("a", href=True):
        href = link["href"]
        if is_placeholder_target(href, placeholders, facts):
            link.unwrap()
            removed.append(href)
    return removed
