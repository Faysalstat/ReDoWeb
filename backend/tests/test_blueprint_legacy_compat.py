from app.ai.blueprint_legacy_compat import render_design_md_compat
from app.ai.blueprint_schema import (
    AdditionalSection,
    BlueprintDocument,
    ColorPalette,
    ContactSection,
    Fonts,
    FooterSection,
    GalleryItem,
    HeroSection,
    MetaBlock,
    NavLink,
    PageBlueprint,
    PageSections,
    PricingPlan,
    SocialLink,
    TeamMember,
    TestimonialItem,
)


def _make_blueprint(sections: PageSections) -> BlueprintDocument:
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Acme Co",
            colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
            fonts=Fonts(heading="Inter", body="Inter"),
        ),
        pages=[PageBlueprint(page_url="https://acme.example.com/", sections=sections)],
    )


def test_render_includes_additional_sections_body_and_items():
    sections = PageSections(
        hero=HeroSection(headline="Welcome"),
        additional_sections=[
            AdditionalSection(
                key="lifetime-warranty",
                title="Lifetime Warranty!",
                body="We guarantee our products for life.",
                items=["Rust proof", "Commercial grade"],
            )
        ],
    )

    design_md = render_design_md_compat(_make_blueprint(sections))

    assert "### Lifetime Warranty!" in design_md
    assert "We guarantee our products for life." in design_md
    assert "- Rust proof" in design_md
    assert "- Commercial grade" in design_md


def test_render_includes_multiple_additional_sections_in_order():
    sections = PageSections(
        hero=HeroSection(headline="Welcome"),
        additional_sections=[
            AdditionalSection(key="a", title="First Extra", body="First body"),
            AdditionalSection(key="b", title="Second Extra", body="Second body"),
        ],
    )

    design_md = render_design_md_compat(_make_blueprint(sections))

    first_index = design_md.index("### First Extra")
    second_index = design_md.index("### Second Extra")
    assert first_index < second_index
    assert "First body" in design_md
    assert "Second body" in design_md


def test_render_omits_additional_sections_heading_when_empty():
    sections = PageSections(hero=HeroSection(headline="Welcome"), additional_sections=[])

    design_md = render_design_md_compat(_make_blueprint(sections))

    assert "additional_sections" not in design_md.lower()


def test_render_includes_gallery_portfolio_captions():
    sections = PageSections(
        hero=HeroSection(headline="Welcome"),
        gallery_portfolio=[GalleryItem(image="snapshot/image/a.jpg", caption="Finished patio")],
    )

    design_md = render_design_md_compat(_make_blueprint(sections))

    assert "### Gallery" in design_md
    assert "Finished patio" in design_md


def test_render_includes_footer_links_and_copyright():
    sections = PageSections(
        hero=HeroSection(headline="Welcome"),
        footer=FooterSection(
            links=[NavLink(label="Privacy", href="/privacy")],
            social_links=[SocialLink(platform="Instagram", url="https://instagram.com/acme")],
            copyright_text="(c) 2026 Acme Co",
        ),
    )

    design_md = render_design_md_compat(_make_blueprint(sections))

    assert "### Footer" in design_md
    assert "Privacy (/privacy)" in design_md
    assert "Instagram: https://instagram.com/acme" in design_md
    assert "(c) 2026 Acme Co" in design_md


def test_render_omits_footer_heading_when_footer_is_empty():
    sections = PageSections(hero=HeroSection(headline="Welcome"), footer=FooterSection())

    design_md = render_design_md_compat(_make_blueprint(sections))

    assert "### Footer" not in design_md


# --- Phase 2 (T5.3): placeholder markers, only when placeholders exist ---------

PLACEHOLDER_MARK = "(PLACEHOLDER -- show as greyed sample text, do not link)"


def test_contact_without_placeholders_renders_exactly_as_before():
    sections = PageSections(
        contact=ContactSection(email="a@acme.com", phone="555-1234", address="1 Main St", hours="9-5")
    )
    rendered = render_design_md_compat(_make_blueprint(sections))
    assert "### Contact\n- Email: a@acme.com\n- Phone: 555-1234\n- Address: 1 Main St\n- Hours: 9-5\n" in rendered
    assert "PLACEHOLDER" not in rendered
    assert "EMPTY BOX" not in rendered


def test_all_four_placeholder_contact_fields_carry_the_marker_and_the_fake_value():
    sections = PageSections(
        contact=ContactSection(
            email="hello@yourbusiness.com",
            phone="+1 (555) 000-0000",
            address="123 Your Street, Your City",
            hours="Mon-Fri 9:00-17:00",
            placeholder_fields=["address", "email", "phone", "hours"],
        )
    )
    rendered = render_design_md_compat(_make_blueprint(sections))
    assert f"- Email {PLACEHOLDER_MARK}: hello@yourbusiness.com" in rendered
    assert f"- Phone {PLACEHOLDER_MARK}: +1 (555) 000-0000" in rendered
    assert f"- Address {PLACEHOLDER_MARK}: 123 Your Street, Your City" in rendered
    assert f"- Hours {PLACEHOLDER_MARK}: Mon-Fri 9:00-17:00" in rendered


def test_user_given_contact_fields_stay_unmarked_next_to_placeholders():
    sections = PageSections(
        contact=ContactSection(
            email="owner@real.com",
            phone="+1 (555) 000-0000",
            address="9 Real Road",
            hours="Mon-Fri 9:00-17:00",
            placeholder_fields=["phone", "hours"],
        )
    )
    rendered = render_design_md_compat(_make_blueprint(sections))
    assert "- Email: owner@real.com" in rendered
    assert "- Address: 9 Real Road" in rendered
    assert f"- Phone {PLACEHOLDER_MARK}: +1 (555) 000-0000" in rendered
    assert f"- Hours {PLACEHOLDER_MARK}: Mon-Fri 9:00-17:00" in rendered
    assert rendered.count("PLACEHOLDER") == 2


def test_placeholder_items_render_as_empty_boxes_with_label_and_no_content():
    sections = PageSections(
        testimonials=[TestimonialItem(quote="", placeholder=True, label="Add your first testimonial here")],
        pricing=[PricingPlan(plan="", placeholder=True, label="Add your plans and prices here")],
        team=[TeamMember(name="", placeholder=True, label="Add a team member here")],
    )
    rendered = render_design_md_compat(_make_blueprint(sections))
    assert (
        '### Testimonials (EMPTY BOX -- render one dashed "add your own" box with this label, '
        "no quotes, names or ratings)\n- Box label: Add your first testimonial here\n\n"
    ) in rendered
    assert (
        '### Pricing (EMPTY BOX -- render one dashed "add your own" box with this label, '
        "no plan names, prices or features)\n- Box label: Add your plans and prices here\n"
    ) in rendered
    assert (
        '### Team (EMPTY BOX -- render one dashed "add your own" box with this label, '
        "no names, roles, bios or photos)\n- Box label: Add a team member here\n"
    ) in rendered
    # The old item renderers never run for a placeholder: no empty quote,
    # no empty bold name/plan.
    assert '- ""' not in rendered
    assert "- ****" not in rendered
    assert "### Testimonials\n" not in rendered
    assert "### Team\n" not in rendered
    assert "### Pricing\n" not in rendered


def test_real_items_render_as_before_next_to_a_placeholder_box():
    sections = PageSections(
        testimonials=[
            TestimonialItem(quote="Great work", author="Sam"),
            TestimonialItem(quote="", placeholder=True, label="Add another testimonial"),
        ]
    )
    rendered = render_design_md_compat(_make_blueprint(sections))
    assert '### Testimonials\n- "Great work" -- Sam\n\n### Testimonials (EMPTY BOX' in rendered
    assert "- Box label: Add another testimonial" in rendered


def test_placeholder_box_without_label_gets_a_generic_label():
    sections = PageSections(team=[TeamMember(name="", placeholder=True)])
    rendered = render_design_md_compat(_make_blueprint(sections))
    assert "- Box label: Add your own here" in rendered


def test_brief_built_document_marks_fakes_and_boxes_but_not_user_values():
    """End to end through the real brief mapper (T5.2): a brief with only an
    email given fakes the other three contact fields, and ticked
    testimonials/pricing/team pages get their empty boxes."""
    from app.ai.brief_blueprint import PLACEHOLDER_CONTACT, PLACEHOLDER_LABELS, build_scraped_document
    from app.schemas.draft import NewSiteAnswers

    answers = NewSiteAnswers(
        business_name="Bloom Bakery",
        industry="restaurant_cafe",
        description="Fresh sourdough and pastries baked every morning.",
        audience="Families in Riverside",
        goal="visit",
        cta_text="Find us",
        services=[{"title": "Sourdough"}],
        pages=["home", "contact", "testimonials", "pricing", "team"],
        style_card="elegant",
        contact={"email": "hi@bloom.test"},
    )
    doc = build_scraped_document(
        answers, logo_path="brand_assets/brand-logo.png", hero_path=None, section_images=[], domain="bloom.test"
    )
    rendered = render_design_md_compat(doc)
    assert "- Email: hi@bloom.test" in rendered
    for field in ("phone", "address", "hours"):
        assert f"{PLACEHOLDER_MARK}: {PLACEHOLDER_CONTACT[field]}" in rendered
    assert f"{PLACEHOLDER_MARK}: hi@bloom.test" not in rendered
    for label in PLACEHOLDER_LABELS.values():
        assert f"- Box label: {label}" in rendered
    assert rendered.count("(EMPTY BOX -- ") == 3
