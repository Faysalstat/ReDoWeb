"""Deterministic (no-AI) rendering of a BlueprintDocument into the old
design.md shape (YAML frontmatter + freeform markdown body), so
app/ai/site_generator.py -- explicitly out of scope for the structured-JSON
blueprint pipeline -- keeps working unchanged until a follow-up plan
rewires it to read blueprint.json directly. See
docs/blueprint-json-pipeline-plan.md.

Only touches fields postprocess.parse_frontmatter() and site_generator.py
actually read: site_name, colors, logo, fonts (tone/tagline are included
too since they're harmless extra frontmatter keys).
"""

import yaml

from .blueprint_schema import BlueprintDocument, PageSections


def render_design_md_compat(blueprint: BlueprintDocument) -> str:
    frontmatter = {
        "site_name": blueprint.meta.site_name,
        "colors": blueprint.meta.colors.model_dump(),
        "logo": blueprint.meta.logo,
        "fonts": blueprint.meta.fonts.model_dump(),
    }
    if blueprint.meta.tone:
        frontmatter["tone"] = blueprint.meta.tone
    if blueprint.meta.tagline:
        frontmatter["tagline"] = blueprint.meta.tagline

    front = yaml.safe_dump(frontmatter, sort_keys=False, default_flow_style=False, allow_unicode=True).strip()
    body = _render_body(blueprint)
    return f"---\n{front}\n---\n\n{body}"


def _render_body(blueprint: BlueprintDocument) -> str:
    lines: list[str] = []

    if blueprint.navigation:
        lines.append("## Navigation")
        for link in blueprint.navigation:
            lines.append(f"- {link.label} ({link.href})")
        lines.append("")

    for index, page in enumerate(blueprint.pages):
        page_title = "Home Page" if index == 0 else page.page_url
        lines.append(f"## {page_title}")
        lines.extend(_render_sections(page.sections))

    return "\n".join(lines).strip() + "\n"


def _render_sections(sections: PageSections) -> list[str]:
    lines: list[str] = []

    if sections.hero.headline or sections.hero.subheadline:
        lines.append("### Hero")
        if sections.hero.headline:
            lines.append(f"Headline: {sections.hero.headline}")
        if sections.hero.subheadline:
            lines.append(f"Subheading: {sections.hero.subheadline}")
        if sections.hero.cta_text:
            lines.append(f"CTA: {sections.hero.cta_text} ({sections.hero.cta_href})")
        lines.append("")

    if sections.about.heading or sections.about.body:
        lines.append("### About")
        if sections.about.heading:
            lines.append(f"**{sections.about.heading}**")
        if sections.about.body:
            lines.append(sections.about.body)
        lines.append("")

    if sections.services_features:
        lines.append("### Services / Features")
        for item in sections.services_features:
            lines.append(f"- **{item.title}**: {item.description}" if item.description else f"- **{item.title}**")
        lines.append("")

    if sections.faq:
        lines.append("### FAQ")
        for item in sections.faq:
            lines.append(f"- **{item.question}** {item.answer}")
        lines.append("")

    if sections.cta_section.heading or sections.cta_section.body:
        lines.append("### Call To Action")
        if sections.cta_section.heading:
            lines.append(f"**{sections.cta_section.heading}**")
        if sections.cta_section.body:
            lines.append(sections.cta_section.body)
        if sections.cta_section.cta_text:
            lines.append(f"CTA: {sections.cta_section.cta_text} ({sections.cta_section.cta_href})")
        lines.append("")

    testimonials, empty_testimonials = _split_placeholders(sections.testimonials)
    if testimonials:
        lines.append("### Testimonials")
        for item in testimonials:
            attribution = f" -- {item.author}" if item.author else ""
            lines.append(f'- "{item.quote}"{attribution}')
        lines.append("")
    lines.extend(_render_empty_boxes("Testimonials", "no quotes, names or ratings", empty_testimonials))

    team, empty_team = _split_placeholders(sections.team)
    if team:
        lines.append("### Team")
        for member in team:
            role = f" ({member.role})" if member.role else ""
            lines.append(f"- **{member.name}**{role}: {member.bio}" if member.bio else f"- **{member.name}**{role}")
        lines.append("")
    lines.extend(_render_empty_boxes("Team", "no names, roles, bios or photos", empty_team))

    pricing, empty_pricing = _split_placeholders(sections.pricing)
    if pricing:
        lines.append("### Pricing")
        for plan in pricing:
            features = ", ".join(plan.features)
            lines.append(f"- **{plan.plan}** ({plan.price}): {features}" if plan.price else f"- **{plan.plan}**: {features}")
        lines.append("")
    lines.extend(_render_empty_boxes("Pricing", "no plan names, prices or features", empty_pricing))

    if sections.stats_social_proof:
        lines.append("### By The Numbers")
        for stat in sections.stats_social_proof:
            lines.append(f"- {stat.number} {stat.label}")
        lines.append("")

    if sections.credentials_awards:
        lines.append("### Credentials / Awards")
        for cred in sections.credentials_awards:
            lines.append(f"- {cred.name}")
        lines.append("")

    if sections.blog_news:
        lines.append("### Blog / News")
        for post in sections.blog_news:
            lines.append(f"- **{post.title}**: {post.excerpt}" if post.excerpt else f"- **{post.title}**")
        lines.append("")

    if sections.contact.email or sections.contact.phone or sections.contact.address:
        lines.append("### Contact")
        placeholder_fields = sections.contact.placeholder_fields
        if sections.contact.email:
            lines.append(_contact_line("Email", "email", sections.contact.email, placeholder_fields))
        if sections.contact.phone:
            lines.append(_contact_line("Phone", "phone", sections.contact.phone, placeholder_fields))
        if sections.contact.address:
            lines.append(_contact_line("Address", "address", sections.contact.address, placeholder_fields))
        if sections.contact.hours:
            lines.append(_contact_line("Hours", "hours", sections.contact.hours, placeholder_fields))
        lines.append("")

    if sections.gallery_portfolio:
        lines.append("### Gallery")
        for item in sections.gallery_portfolio:
            lines.append(f"- {item.caption}" if item.caption else "- (image, no caption)")
        lines.append("")

    # additional_sections holds real, site-derived content that doesn't fit
    # any of the named types above (blueprint_schema.py's AdditionalSection
    # docstring) -- rendering it under its own heading is the whole point of
    # that field existing; dropping it here silently threw away most of a
    # real site's reviewed content (verified against doggyduty.pet: 11 real
    # entries -- product details, warranty terms, contact info found by the
    # gap-check pass -- were being lost before ever reaching design.md).
    for extra in sections.additional_sections:
        lines.append(f"### {extra.title}")
        if extra.body:
            lines.append(extra.body)
        for item in extra.items:
            lines.append(f"- {item}")
        lines.append("")

    if sections.footer.links or sections.footer.social_links or sections.footer.copyright_text:
        lines.append("### Footer")
        for link in sections.footer.links:
            lines.append(f"- {link.label} ({link.href})")
        for social in sections.footer.social_links:
            lines.append(f"- {social.platform}: {social.url}")
        if sections.footer.copyright_text:
            lines.append(sections.footer.copyright_text)
        lines.append("")

    return lines


# --- Phase 2 (new-site) placeholder markers -----------------------------------
# A redesign document never has a placeholder (no placeholder_fields, no
# placeholder=True item), so none of the code below changes its output
# (pinned in tests/test_redesign_pins.py). For a new site the markers are
# fixed, greppable tokens -- PLACEHOLDER and EMPTY BOX -- that
# site_generator.NEW_SITE_ADDENDUM tells the model how to render (PRD
# FR-P2-15/16, Appendix E #3). Driven only by the schema flags, never by
# matching the fake values' text.

PLACEHOLDER_CONTACT_MARKER = "PLACEHOLDER -- show as greyed sample text, do not link"
EMPTY_BOX_MARKER = "EMPTY BOX"
_DEFAULT_BOX_LABEL = "Add your own here"


def _contact_line(label: str, field: str, value: str, placeholder_fields: list[str]) -> str:
    if field in placeholder_fields:
        return f"- {label} ({PLACEHOLDER_CONTACT_MARKER}): {value}"
    return f"- {label}: {value}"


def _split_placeholders(items: list) -> tuple[list, list]:
    real = [item for item in items if not getattr(item, "placeholder", False)]
    empty = [item for item in items if getattr(item, "placeholder", False)]
    return real, empty


def _render_empty_boxes(title: str, no_content: str, items: list) -> list[str]:
    if not items:
        return []
    count = "one" if len(items) == 1 else str(len(items))
    lines = [
        f'### {title} ({EMPTY_BOX_MARKER} -- render {count} dashed "add your own" '
        f"box{'' if len(items) == 1 else 'es'} with this label, {no_content})"
    ]
    for item in items:
        lines.append(f"- Box label: {item.label or _DEFAULT_BOX_LABEL}")
    lines.append("")
    return lines
