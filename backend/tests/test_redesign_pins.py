"""Phase 2 T4.0: pinning tests for the redesign path (docs/PRD-phase2.md
section 10 "Must Not Break", docs/phase2-implementation-plan.md "Redesign
must stay byte-identical").

These freeze what a redesign project produces *today*, before Phase 2 tasks
touch the code next to it. They test no new behaviour.

IF YOU INTENTIONALLY CHANGE THE REDESIGN PROMPT / OUTPUT, UPDATE THE PINNED
HASH WITH THE USER'S SIGN-OFF. A failing pin here means redesign output
drifted; that is a bug unless the user agreed to the change.

Text pins are stored as (length, sha256 of the UTF-8 bytes). On a mismatch
the assertion message shows the new values, so an approved change is a
copy-paste of those values.
"""

import hashlib
import json
import threading
import types
import uuid
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.ai import blueprint_review, site_generator
from app.ai.blueprint_legacy_compat import render_design_md_compat
from app.ai.blueprint_schema import (
    AboutSection,
    AdditionalSection,
    BlogItem,
    BlueprintDocument,
    ColorPalette,
    ContactSection,
    CredentialItem,
    CtaSection,
    FaqItem,
    Fonts,
    FooterSection,
    GalleryItem,
    HeroSection,
    MetaBlock,
    NavLink,
    PageBlueprint,
    PageSections,
    PricingPlan,
    ServiceItem,
    SocialLink,
    StatItem,
    TeamMember,
    TestimonialItem,
)
from app.auth.dependencies import get_current_user
from app.db.session import get_db
from app.main import app
from app.models import CrawlSnapshot, Project, SubmissionLog
from app.rate_limit import limiter
from app.routers import projects as projects_router
from app.services import brand_assets_service, tier_actions_service


def _fingerprint(text: str) -> tuple[int, str]:
    return len(text), hashlib.sha256(text.encode("utf-8")).hexdigest()


def _assert_pinned(text: str, expected: tuple[int, str], what: str) -> None:
    actual = _fingerprint(text)
    assert actual == expected, (
        f"{what} drifted from its redesign pin. New (length, sha256) = {actual!r}. "
        f"Only update the pin with the user's sign-off.\n--- text start ---\n{text[:400]}"
    )


# --- 1. site_generator prompt constants (protects T4.3) ----------------------

# If you intentionally change the redesign prompt, update this hash with the user's sign-off.
TECH_CONSTRAINTS_PIN = (1413, "43412faa61b4a5f8967054e3b278b2a3c33e58acfd8434a7acbba9bda1eab333")
# Same rule. The full-site build is redesign behaviour too.
FULL_SITE_TECH_CONSTRAINTS_PIN = (2226, "16e6517882dfc7847372326c3cd95602235bd27395600136427a8c7b96f19b34")


def test_tech_constraints_pinned():
    """T4.3 adds TECH_CONSTRAINTS_NEW_SITE next to this; the redesign
    constant must stay byte-identical."""
    _assert_pinned(site_generator.TECH_CONSTRAINTS, TECH_CONSTRAINTS_PIN, "site_generator.TECH_CONSTRAINTS")


def test_full_site_tech_constraints_pinned():
    """T4.3 / T4.8 (Generate all pages for new sites) must not change the
    redesign full-site constraints."""
    _assert_pinned(
        site_generator.FULL_SITE_TECH_CONSTRAINTS,
        FULL_SITE_TECH_CONSTRAINTS_PIN,
        "site_generator.FULL_SITE_TECH_CONSTRAINTS",
    )


# --- 2. blueprint_review prompt constants + what is actually sent (T4.2) -----

# If you intentionally change a redesign review prompt, update the hash with the user's sign-off.
META_REVIEW_SYSTEM_PROMPT_PIN = (2483, "9db54d880565b0352e62277c7af089b651413d749aa67a1dfdffe3b43cf036fd")
CONTENT_REVIEW_SYSTEM_PROMPT_PIN = (3250, "2903d9c1b70b58e9a579f422c623df9008af35f1935cb36ce89b4d5eda281b59")
GAP_CHECK_SYSTEM_PROMPT_PIN = (1827, "6758166774710ce63f1ce149d29187ca7593805680885983bfed2bb7248b449d")
META_SYSTEM_WITH_CATEGORIES_PIN = (2933, "7c887e4fcc7db18f079d637470874c123a185fb94149051a358310660b741f3c")


def test_blueprint_review_prompt_constants_pinned():
    """T4.2 adds CONTENT_SYSTEM_PROMPT_FROM_BRIEF and a source_kind kwarg;
    the three redesign prompt constants must stay byte-identical. (The meta
    prompt embeds font_library.font_list_text(), so a font-list change also
    moves this pin.)"""
    _assert_pinned(blueprint_review.META_REVIEW_SYSTEM_PROMPT, META_REVIEW_SYSTEM_PROMPT_PIN, "META_REVIEW_SYSTEM_PROMPT")
    _assert_pinned(
        blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT, CONTENT_REVIEW_SYSTEM_PROMPT_PIN, "CONTENT_REVIEW_SYSTEM_PROMPT"
    )
    _assert_pinned(blueprint_review.GAP_CHECK_SYSTEM_PROMPT, GAP_CHECK_SYSTEM_PROMPT_PIN, "GAP_CHECK_SYSTEM_PROMPT")


def test_assembled_meta_system_prompt_pinned():
    """T4.2: the dynamically assembled Call A system prompt (constant +
    category instruction) for a fixed category list, and the no-category
    case equals the bare constant."""
    assert blueprint_review._build_meta_category_instruction(None) == ""
    assert blueprint_review._build_meta_category_instruction([]) == ""
    assembled = blueprint_review.META_REVIEW_SYSTEM_PROMPT + blueprint_review._build_meta_category_instruction(
        ["business", "portfolio"]
    )
    _assert_pinned(assembled, META_SYSTEM_WITH_CATEGORIES_PIN, "assembled meta system prompt")


REVIEW_PAGE_HTML = """<html><head><title>Acme Co</title></head><body>
<header><nav><a href="/">Home</a><a href="/about">About</a></nav></header>
<main><h1>Welcome to Acme Co</h1><p>We build great things.</p>
<h2>About Us</h2><p>Acme Co was founded in 2010 in Springfield.</p>
<h2>Our Warranty</h2><p>Every product carries a lifetime warranty against rust.</p></main>
<footer><p>(c) 2026 Acme Co</p></footer></body></html>"""


def _review_scraped() -> BlueprintDocument:
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Acme Co",
            tagline="Great things",
            logo="snapshot/assets/logo.png",
            colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
            fonts=Fonts(heading="Inter", body="Inter"),
            tone="friendly",
        ),
        navigation=[NavLink(label="Home", href="/"), NavLink(label="About", href="/about")],
        pages=[
            PageBlueprint(
                page_url="https://acme.example.com/",
                sections=PageSections(
                    hero=HeroSection(
                        headline="Welcome to Acme Co",
                        subheadline="We build great things.",
                        cta_text="Contact",
                        cta_href="/contact",
                        background_image="snapshot/assets/hero.jpg",
                    ),
                    about=AboutSection(heading="About Us", body="Acme Co was founded in 2010 in Springfield."),
                    services_features=[ServiceItem(title="Widgets", description="Hand made")],
                    faq=[FaqItem(question="Do you ship?", answer="Yes.")],
                    cta_section=CtaSection(heading="Ready?", body="Call us.", cta_text="Go", cta_href="/go"),
                    additional_sections=[AdditionalSection(key="warranty", title="Our Warranty", body="Lifetime.")],
                ),
            ),
            PageBlueprint(
                page_url="https://acme.example.com/about",
                sections=PageSections(
                    hero=HeroSection(headline="About Acme"),
                    contact=ContactSection(email="hi@acme.example.com"),
                ),
            ),
        ],
    )


# Hashes of the user messages sent for the fixed fixture above.
META_USER_TEXT_PIN = (161, "ee680f34809b7892d6f1c34869cd53ab8d742d5dd908e4e178fa2e71ecc7b4f9")
CONTENT_USER_TEXT_PIN = (860, "60eeefa3fc8b1185e23c93efe8d3f4dab9a1e288d4d16c9162232fe155539803")
GAP_USER_TEXT_PIN = (617, "de13287538c0c97739f4c9ef5979ab6fa6358d3e37c3ba23962af1e850ef764e")


def test_review_blueprint_sends_pinned_prompts_for_redesign(tmp_path, monkeypatch):
    """T4.2: review_blueprint() called the way the real redesign pipeline
    calls it (page_indices=[0], include_meta=True, categories given) sends
    exactly these three calls with exactly these system prompts and user
    messages. A fake vision_json_chat records them; no AI call is made."""
    (tmp_path / "snapshot" / "pages").mkdir(parents=True)
    (tmp_path / "snapshot" / "pages" / "index.html").write_text(REVIEW_PAGE_HTML, encoding="utf-8")
    metadata = {
        "source_url": "https://acme.example.com/",
        "pages": [{"url": "https://acme.example.com/", "storage_path": "snapshot/pages/index.html"}],
        "assets": [],
    }
    (tmp_path / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")

    calls = []
    lock = threading.Lock()

    def fake_vision_json_chat(system_prompt, user_text, image_paths, model=None):
        with lock:
            calls.append(
                {
                    "system": system_prompt,
                    "user": user_text,
                    "images": [Path(p).relative_to(tmp_path).as_posix() for p in image_paths],
                    "model": model,
                }
            )
        return {}, {}

    monkeypatch.setattr(blueprint_review, "vision_json_chat", fake_vision_json_chat)

    scraped = _review_scraped()
    blueprint, usage = blueprint_review.review_blueprint(
        tmp_path,
        scraped,
        model="test/model",
        page_indices=[0],
        include_meta=True,
        available_categories=["business", "portfolio"],
    )

    by_system = {call["system"]: call for call in calls}
    assert len(calls) == 3
    meta_system = blueprint_review.META_REVIEW_SYSTEM_PROMPT + blueprint_review._build_meta_category_instruction(
        ["business", "portfolio"]
    )
    assert set(by_system) == {
        meta_system,
        blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT,
        blueprint_review.GAP_CHECK_SYSTEM_PROMPT,
    }
    assert all(call["model"] == "test/model" for call in calls)

    meta = by_system[meta_system]
    assert meta["images"] == ["snapshot/assets/logo.png"]
    _assert_pinned(meta["user"], META_USER_TEXT_PIN, "meta (Call A) user text")

    content = by_system[blueprint_review.CONTENT_REVIEW_SYSTEM_PROMPT]
    assert content["images"] == []
    _assert_pinned(content["user"], CONTENT_USER_TEXT_PIN, "content (Call B) user text")

    gap = by_system[blueprint_review.GAP_CHECK_SYSTEM_PROMPT]
    assert gap["images"] == []
    assert "lifetime warranty against rust" in gap["user"]  # the page HTML was really read
    _assert_pinned(gap["user"], GAP_USER_TEXT_PIN, "gap-check (Call C) user text")

    # Empty model answers keep the scraped content (degrade path unchanged).
    assert [page.page_url for page in blueprint.pages] == ["https://acme.example.com/"]
    assert blueprint.pages[0].sections == scraped.pages[0].sections
    assert usage == {"prompt_tokens": 0, "completion_tokens": 0}


# --- 3. design.md rendering (protects T5.1 / T5.3) ---------------------------


def _simple_blueprint() -> BlueprintDocument:
    """Same shape as test_blueprint_legacy_compat._make_blueprint."""
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Acme Co",
            colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
            fonts=Fonts(heading="Inter", body="Inter"),
        ),
        pages=[PageBlueprint(page_url="https://acme.example.com/", sections=PageSections(hero=HeroSection(headline="Welcome")))],
    )


def _full_blueprint() -> BlueprintDocument:
    """Every section type filled, two pages, navigation, tone/tagline, a
    non-ASCII character -- reaches every branch of the renderer."""
    home = PageSections(
        hero=HeroSection(
            headline="Fresh bread daily",
            subheadline="Baked every morning",
            cta_text="Order now",
            cta_href="/order",
            background_image="snapshot/assets/hero.jpg",
        ),
        about=AboutSection(heading="Our story", body="Family-run since 1990. Café upstairs.", image="snapshot/assets/a.jpg"),
        services_features=[ServiceItem(title="Bread", description="Sourdough and rye"), ServiceItem(title="Cakes")],
        faq=[FaqItem(question="Do you deliver?", answer="Yes, within 5 miles."), FaqItem(question="Gluten free?")],
        cta_section=CtaSection(heading="Visit us", body="Open every day.", cta_text="Directions", cta_href="/map"),
        footer=FooterSection(
            links=[NavLink(label="Privacy", href="/privacy")],
            social_links=[SocialLink(platform="Instagram", url="https://instagram.com/acme")],
            copyright_text="(c) 2026 Acme Bakery",
        ),
        testimonials=[TestimonialItem(quote="Best bread in town", author="Jo"), TestimonialItem(quote="Lovely")],
        gallery_portfolio=[GalleryItem(image="snapshot/assets/g1.jpg", caption="Our oven"), GalleryItem(image="snapshot/assets/g2.jpg")],
        team=[TeamMember(name="Ann", role="Baker", bio="Bakes."), TeamMember(name="Bob")],
        pricing=[PricingPlan(plan="Loaf", price="$5", features=["Fresh", "Local"]), PricingPlan(plan="Box", features=["Mixed"])],
        stats_social_proof=[StatItem(number="30", label="years")],
        credentials_awards=[CredentialItem(name="Best Bakery 2024")],
        contact=ContactSection(address="1 Main St", email="hi@acme.example", phone="555-0100", hours="7-5"),
        blog_news=[BlogItem(title="New rye", excerpt="Try it"), BlogItem(title="Holiday hours")],
        additional_sections=[AdditionalSection(key="warranty", title="Freshness promise", body="Baked today.", items=["No preservatives"])],
    )
    about_page = PageSections(hero=HeroSection(headline="About the bakery"), about=AboutSection(body="We bake."))
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Acme Bakery",
            tagline="Fresh every day",
            logo="snapshot/assets/logo.png",
            colors=ColorPalette(primary="#112233", secondary="#445566", accent="#778899"),
            fonts=Fonts(heading="Playfair Display", body="Inter"),
            tone="warm and friendly",
        ),
        navigation=[NavLink(label="Home", href="/"), NavLink(label="About", href="/about")],
        pages=[
            PageBlueprint(page_url="https://acme.example/", sections=home),
            PageBlueprint(page_url="https://acme.example/about", sections=about_page),
        ],
    )


SIMPLE_DESIGN_MD = """---
site_name: Acme Co
colors:
  primary: '#111111'
  secondary: '#222222'
  accent: '#333333'
logo: null
fonts:
  heading: Inter
  body: Inter
---

## Home Page
### Hero
Headline: Welcome
"""

# If you intentionally change design.md rendering, update this hash with the user's sign-off.
FULL_DESIGN_MD_PIN = (1328, "b9bcc1b015ed2ab408facc301fed90ab850985e7a67b4a97c0fb060a7de9f38f")


def test_render_design_md_compat_simple_fixture_exact():
    """T5.3 adds placeholder lines only when placeholders exist; a redesign
    blueprint (the test_blueprint_legacy_compat fixture shape) must render
    exactly as today."""
    assert render_design_md_compat(_simple_blueprint()) == SIMPLE_DESIGN_MD


def test_render_design_md_compat_full_fixture_pinned():
    """T5.1 / T5.3: every section branch of the renderer, pinned by hash."""
    _assert_pinned(render_design_md_compat(_full_blueprint()), FULL_DESIGN_MD_PIN, "design.md (full fixture)")


# --- 4. POST /projects and /projects/with-brand-assets (T4.7, T7.1) ----------

FIXED_PROJECT_ID = uuid.UUID("11111111-2222-4333-8444-555555555555")
FIXED_USER_ID = uuid.UUID("99999999-8888-4777-8666-555555555555")
USER_AGENT = "pin-test-agent/1.0"

# Columns _create_project sets (or leaves at their column default) for a
# redesign today. Any column not listed must stay unset (None).
_PROJECT_COLUMNS_SET_BY_REDESIGN = {
    "id",
    "user_id",
    "kind",
    "source_url",
    "status",
    "tos_accepted",
    "submitted_ip",
    "brand_logo_path",
    "brand_hero_path",
    "brand_assets_later",
}


def _effective(obj, attr: str):
    """The value the row would be inserted with: the attribute if set,
    else the column's scalar Python default (so `kind`/`brand_assets_later`
    being left to their default and being set explicitly to the same value
    pin the same)."""
    value = getattr(obj, attr)
    if value is not None:
        return value
    column = sa_inspect(type(obj)).columns[attr]
    default = column.default
    if default is not None and default.is_scalar:
        return default.arg
    return None


def _project_snapshot(project: Project) -> dict:
    return {key: _effective(project, key) for key in sa_inspect(Project).columns.keys()}


def _png() -> bytes:
    out = BytesIO()
    Image.new("RGB", (64, 32), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def _jpeg() -> bytes:
    out = BytesIO()
    Image.new("RGB", (64, 32), (30, 200, 30)).save(out, "JPEG")
    return out.getvalue()


@pytest.fixture
def submit_env(monkeypatch, tmp_path):
    """The real FastAPI routes with a recording fake DB session (Project
    uses Postgres-only types, so no SQLite) and fakes for the wallet, disk
    and tier checks. Records the order of db/enqueue events."""
    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    projects_router.get_settings.cache_clear()
    monkeypatch.setattr(projects_router.storage_capacity_service, "check_free_disk_space", lambda: None)
    monkeypatch.setattr(
        projects_router.wallet_service, "get_or_create_wallet", lambda db, uid: types.SimpleNamespace(balance=3)
    )
    monkeypatch.setattr(
        projects_router.tier_service,
        "get_enabled_tiers",
        lambda: [types.SimpleNamespace(key="premium"), types.SimpleNamespace(key="pro")],
    )

    events: list = []
    added: list = []

    def _enqueue(db, task_name, payload):
        events.append(("enqueue", task_name, payload))

    monkeypatch.setattr(projects_router, "enqueue", _enqueue)

    class RecordingSession:
        def add(self, obj):
            added.append(obj)
            events.append(("add", type(obj).__name__))

        def flush(self):
            for obj in added:
                if isinstance(obj, Project) and obj.id is None:
                    obj.id = FIXED_PROJECT_ID
            events.append(("flush",))

        def commit(self):
            events.append(("commit",))

        def rollback(self):
            events.append(("rollback",))

    session = RecordingSession()

    def _get_db():
        yield session

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id=FIXED_USER_ID, is_admin=False)
    try:
        yield types.SimpleNamespace(
            http=TestClient(app), events=events, added=added, root=tmp_path
        )
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


EXPECTED_RESPONSE = {"project_id": str(FIXED_PROJECT_ID), "status": "pending"}
EXPECTED_ENQUEUE = (
    "enqueue",
    "run_crawl",
    {"project_id": str(FIXED_PROJECT_ID), "url": "https://example.com/", "tier_keys": ["premium", "pro"]},
)
EXPECTED_EVENTS = [
    ("add", "Project"),
    ("flush",),
    ("add", "SubmissionLog"),
    ("commit",),
    EXPECTED_ENQUEUE,
    ("commit",),
]


def _expected_project(**brand) -> dict:
    expected = {key: None for key in sa_inspect(Project).columns.keys()}
    expected.update(
        id=FIXED_PROJECT_ID,
        user_id=FIXED_USER_ID,
        kind="redesign",
        source_url="https://example.com/",
        status="pending",
        tos_accepted=True,
        submitted_ip="testclient",
        brand_logo_path=None,
        brand_hero_path=None,
        brand_assets_later=False,
    )
    expected.update(brand)
    return expected


def _assert_submission_log(env) -> None:
    logs = [obj for obj in env.added if isinstance(obj, SubmissionLog)]
    assert len(logs) == 1
    log = logs[0]
    assert {
        "project_id": log.project_id,
        "user_id": log.user_id,
        "url": log.url,
        "ip": log.ip,
        "user_agent": log.user_agent,
        "tos_accepted": log.tos_accepted,
    } == {
        "project_id": FIXED_PROJECT_ID,
        "user_id": FIXED_USER_ID,
        "url": "https://example.com/",
        "ip": "testclient",
        "user_agent": USER_AGENT,
        "tos_accepted": True,
    }


def _the_project(env) -> Project:
    projects = [obj for obj in env.added if isinstance(obj, Project)]
    assert len(projects) == 1
    return projects[0]


def test_pin_expected_project_columns_cover_the_model():
    """Guard for the pins below: if a later migration adds a Project column,
    redesign submissions must leave it unset (None) -- the snapshot check
    enforces that automatically; this just documents the known set."""
    assert _PROJECT_COLUMNS_SET_BY_REDESIGN <= set(sa_inspect(Project).columns.keys())


def test_post_projects_pinned(submit_env):
    """T4.7 refactors _create_project and adds /projects/new-site: the JSON
    route's response, Project/SubmissionLog values, enqueue payload and
    commit order must stay identical."""
    res = submit_env.http.post(
        "/api/v1/projects",
        json={"url": "https://example.com", "tos_accepted": True},
        headers={"user-agent": USER_AGENT},
    )
    assert res.status_code == 202
    assert res.json() == EXPECTED_RESPONSE
    assert submit_env.events == EXPECTED_EVENTS
    assert _project_snapshot(_the_project(submit_env)) == _expected_project()
    _assert_submission_log(submit_env)
    assert not (submit_env.root / "projects").exists()


def test_post_with_brand_assets_files_pinned(submit_env):
    """T4.7 / T7.1 (optional brand_draft_id): with both files and no
    brand_draft_id, the multipart route must behave exactly as today."""
    files = {"logo": ("my logo.png", _png(), "image/png"), "hero": ("hero.jpg", _jpeg(), "image/jpeg")}
    res = submit_env.http.post(
        "/api/v1/projects/with-brand-assets",
        data={"url": "https://example.com", "tos_accepted": "true", "brand_assets_later": "false"},
        files=files,
        headers={"user-agent": USER_AGENT},
    )
    assert res.status_code == 202
    assert res.json() == EXPECTED_RESPONSE
    assert submit_env.events == EXPECTED_EVENTS
    assert _project_snapshot(_the_project(submit_env)) == _expected_project(
        brand_logo_path="brand_assets/brand-logo.png",
        brand_hero_path="brand_assets/brand-hero.jpg",
        brand_assets_later=False,
    )
    _assert_submission_log(submit_env)
    brand_dir = submit_env.root / "projects" / str(FIXED_PROJECT_ID) / "brand_assets"
    assert sorted(p.name for p in brand_dir.iterdir()) == ["brand-hero.jpg", "brand-logo.png"]
    assert sorted(p.name for p in brand_dir.parent.iterdir()) == ["brand_assets"]


def test_post_with_brand_assets_later_no_files_pinned(submit_env):
    """T4.7 / T7.1: "I'll change them later" ticked, no files -- no
    brand_assets/ folder, later=True, everything else as /projects."""
    res = submit_env.http.post(
        "/api/v1/projects/with-brand-assets",
        data={"url": "https://example.com", "tos_accepted": "true", "brand_assets_later": "true"},
        headers={"user-agent": USER_AGENT},
    )
    assert res.status_code == 202
    assert res.json() == EXPECTED_RESPONSE
    assert submit_env.events == EXPECTED_EVENTS
    assert _project_snapshot(_the_project(submit_env)) == _expected_project(brand_assets_later=True)
    _assert_submission_log(submit_env)
    assert not (submit_env.root / "projects").exists()


# --- 5. latest_page_count (protects T4.5) ------------------------------------


@pytest.fixture
def snapshot_session():
    """crawl_snapshots alone compiles on SQLite (no INET/JSONB columns)."""
    engine = create_engine("sqlite:///:memory:")
    CrawlSnapshot.__table__.create(engine)
    session = Session(bind=engine)
    try:
        yield session
    finally:
        session.close()


def test_latest_page_count_uses_latest_snapshot(snapshot_session):
    """T4.5 adds a blueprint fallback only when no snapshot exists; with a
    snapshot the result must stay the newest snapshot's page_count."""
    from datetime import datetime, timezone

    project_id = uuid.uuid4()
    other_project = uuid.uuid4()
    snapshot_session.add_all(
        [
            CrawlSnapshot(project_id=project_id, page_count=3, crawl_finished_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
            CrawlSnapshot(project_id=project_id, page_count=7, crawl_finished_at=datetime(2026, 2, 1, tzinfo=timezone.utc)),
            CrawlSnapshot(project_id=other_project, page_count=12, crawl_finished_at=datetime(2026, 3, 1, tzinfo=timezone.utc)),
        ]
    )
    snapshot_session.commit()
    assert tier_actions_service.latest_page_count(snapshot_session, project_id) == 7
    assert tier_actions_service.latest_page_count(snapshot_session, other_project) == 12


def test_latest_page_count_without_snapshot_is_one(snapshot_session):
    """T4.5: today a project with no snapshot reports 1 page. (T4.5 may
    change this for kind == "new" only, via a new argument or lookup; the
    redesign default must stay 1.)"""
    assert tier_actions_service.latest_page_count(snapshot_session, uuid.uuid4()) == 1


# --- 6. _brand_images_block + generate_site's assembled prompt (T4.3) ---------

BRAND_BLOCK_LOGO_AND_HERO = (
    "The business owner uploaded their own brand images. Use them exactly as described "
    "(do not swap in other images for these roles):\n"
    "- Logo: images/brand-logo.png -- use this as the site logo in the header and footer.\n"
    "- Hero image: images/brand-hero.jpg -- use this as the home page's main hero image.\n\n"
)


def _save_brand(root: Path, role: str, data: bytes) -> None:
    image = brand_assets_service.process_image_bytes(data, role, max_bytes=5 * 1024 * 1024, max_side=1024)
    brand_assets_service.save(root, image)


def test_brand_images_block_without_uploads_is_empty(tmp_path):
    """T4.3 adds a dark-logo branch; with no uploads the block stays ""."""
    assert site_generator._brand_images_block(tmp_path) == ""
    assert site_generator._brand_images_block(tmp_path, include_hero=False) == ""


def test_brand_images_block_with_logo_and_hero_exact(tmp_path):
    """T4.3: the exact text for an uploaded logo + hero (redesign), and the
    full-site variant without the hero line."""
    _save_brand(tmp_path, "logo", _png())
    _save_brand(tmp_path, "hero", _jpeg())
    assert site_generator._brand_images_block(tmp_path) == BRAND_BLOCK_LOGO_AND_HERO
    assert site_generator._brand_images_block(tmp_path, include_hero=False) == (
        "The business owner uploaded their own brand images. Use them exactly as described "
        "(do not swap in other images for these roles):\n"
        "- Logo: images/brand-logo.png -- use this as the site logo in the header and footer.\n\n"
    )


GENERATE_SITE_USER_MESSAGE_PIN = (828, "f7ec62afb90a1c9a880e7bc59fcacdd8e14697c31910d5550020bd98d3e3b7cc")


class _StopAfterCapture(Exception):
    pass


def _make_generate_site_project(tmp_path: Path, with_brand: bool) -> Path:
    project_root = tmp_path / "project"
    (project_root / "blueprint").mkdir(parents=True)
    (project_root / "blueprint" / "design.md").write_text(SIMPLE_DESIGN_MD, encoding="utf-8")
    (project_root / "snapshot" / "assets").mkdir(parents=True)
    (project_root / "snapshot" / "assets" / "aaaa-photo.jpg").write_bytes(_jpeg())
    metadata = {
        "source_url": "https://example.com/",
        "assets": [
            {
                "original_url": "https://example.com/photo.jpg",
                "storage_path": "snapshot/assets/aaaa-photo.jpg",
                "asset_type": "image",
            }
        ],
    }
    (project_root / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    if with_brand:
        _save_brand(project_root, "logo", _png())
        _save_brand(project_root, "hero", _jpeg())
    return project_root


def _capture_agent_loop(monkeypatch) -> list[dict]:
    """Replaces _run_agent_loop with a fake that records its inputs and
    stops the run (no AI call)."""
    captured: list[dict] = []

    def fake_loop(settings, model, system_prompt, user_message, dispatch, **kwargs):
        captured.append({"system": system_prompt, "user": user_message, "model": model, "kwargs": kwargs})
        raise _StopAfterCapture

    monkeypatch.setattr(site_generator.tier_service, "is_tier_enabled", lambda key: True)
    monkeypatch.setattr(site_generator, "_run_agent_loop", fake_loop)
    return captured


def _first_template() -> Path:
    return sorted(site_generator.PROMPTS_DIR.glob("*.txt"))[0]


def test_generate_site_assembles_pinned_prompts(tmp_path, monkeypatch):
    """T4.3 picks TECH_CONSTRAINTS_NEW_SITE by kind; for a redesign the
    system prompt sent to the agent loop must stay template + TECH_CONSTRAINTS
    and the user message must stay byte-identical for a fixed project. The
    agent loop is replaced by a fake that captures and stops (no AI call)."""
    project_root = _make_generate_site_project(tmp_path, with_brand=True)
    captured = _capture_agent_loop(monkeypatch)
    template = _first_template()
    with pytest.raises(_StopAfterCapture):
        site_generator.generate_site(project_root, "pro", template_override=template.name, generation_model="test/model")

    assert len(captured) == 1
    call = captured[0]
    assert call["system"] == template.read_text(encoding="utf-8") + site_generator.TECH_CONSTRAINTS
    assert call["model"] == "test/model"
    assert BRAND_BLOCK_LOGO_AND_HERO in call["user"]
    _assert_pinned(call["user"], GENERATE_SITE_USER_MESSAGE_PIN, "generate_site user message")


GENERATE_SITE_USER_MESSAGE_NO_BRAND_PIN = (481, "ecc2d7e0efced92da12194e8cd789cc2cd2800466151c935c0b1666e158215e6")


def test_generate_site_without_brand_uploads_pinned(tmp_path, monkeypatch):
    """T4.3 (dark-logo branch): with no brand uploads the user message has
    no brand block at all and stays byte-identical."""
    project_root = _make_generate_site_project(tmp_path, with_brand=False)
    captured = _capture_agent_loop(monkeypatch)
    template = _first_template()
    with pytest.raises(_StopAfterCapture):
        site_generator.generate_site(project_root, "pro", template_override=template.name, generation_model="test/model")

    call = captured[0]
    assert call["system"] == template.read_text(encoding="utf-8") + site_generator.TECH_CONSTRAINTS
    assert "uploaded their own brand images" not in call["user"]
    _assert_pinned(call["user"], GENERATE_SITE_USER_MESSAGE_NO_BRAND_PIN, "generate_site user message (no brand)")


# --- 7. generate_full_site assembled prompts (protects T4.3 / T5.3) -----------

FULL_SITE_PREVIEW_INDEX = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Acme Bakery</title><link rel="stylesheet" href="style.css"><script src="script.js" defer></script></head>
<body><header><nav><a href="index.html">Home</a><a href="https://acme.example/about">About</a></nav></header>
<main><h1>Fresh bread daily</h1></main><footer><p>(c) 2026 Acme Bakery</p></footer></body></html>"""

FULL_SITE_BATCH_USER_MESSAGE_PIN = (2974, "64010ab166f329b8b64bf08352d0250b8250965fd0fb6df268464d4eea96f835")


def _make_full_site_project(tmp_path: Path) -> Path:
    project_root = tmp_path / "project"
    (project_root / "blueprint").mkdir(parents=True)
    blueprint = _full_blueprint()
    blueprint.pages.append(
        PageBlueprint(
            page_url="https://acme.example/contact-us/",
            sections=PageSections(
                hero=HeroSection(headline="Contact the bakery"),
                contact=ContactSection(phone="555-0100", email="hi@acme.example"),
            ),
        )
    )
    (project_root / "blueprint" / "blueprint.json").write_text(
        json.dumps(blueprint.model_dump(mode="json"), indent=2), encoding="utf-8"
    )
    (project_root / "blueprint" / "design.md").write_text(render_design_md_compat(blueprint), encoding="utf-8")
    (project_root / "snapshot" / "assets").mkdir(parents=True)
    (project_root / "snapshot" / "assets" / "aaaa-photo.jpg").write_bytes(_jpeg())
    metadata = {
        "source_url": "https://acme.example/",
        "assets": [
            {
                "original_url": "https://acme.example/photo.jpg",
                "storage_path": "snapshot/assets/aaaa-photo.jpg",
                "asset_type": "image",
            }
        ],
    }
    (project_root / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    preview = project_root / "generated" / "pro"
    preview.mkdir(parents=True)
    (preview / "index.html").write_text(FULL_SITE_PREVIEW_INDEX, encoding="utf-8")
    (preview / "style.css").write_text("body { color: #112233; }\n.hero { padding: 2rem; }\n", encoding="utf-8")
    (preview / "script.js").write_text("console.log('hi');\n", encoding="utf-8")
    (preview / "design.md").write_text("old", encoding="utf-8")
    _save_brand(project_root, "logo", _png())
    return project_root


def test_generate_full_site_assembles_pinned_prompts(tmp_path, monkeypatch):
    """T4.3 / T4.8: for a redesign, the full-site build's system prompt is
    template + FULL_SITE_TECH_CONSTRAINTS, the first batch's user message is
    byte-identical for a fixed 3-page project, and the tool locks and
    required files are unchanged. The agent loop and tool dispatch are
    recorded by fakes (no AI call)."""
    project_root = _make_full_site_project(tmp_path)
    captured = _capture_agent_loop(monkeypatch)
    dispatch_calls = []
    real_make_dispatch = site_generator.make_tool_dispatch

    def recording_make_dispatch(output_dir, **kwargs):
        dispatch_calls.append({"output_dir": output_dir, **kwargs})
        return real_make_dispatch(output_dir, **kwargs)

    monkeypatch.setattr(site_generator, "make_tool_dispatch", recording_make_dispatch)
    template = _first_template()
    with pytest.raises(_StopAfterCapture):
        site_generator.generate_full_site(
            project_root, "pro", template_override=template.name, generation_model="test/model"
        )

    assert len(captured) == 1  # 2 remaining pages -> one batch
    call = captured[0]
    assert call["system"] == template.read_text(encoding="utf-8") + site_generator.FULL_SITE_TECH_CONSTRAINTS
    assert call["model"] == "test/model"
    assert call["kwargs"]["required_files"] == ("about.html", "contact-us.html")
    assert "Logo: images/brand-logo.png" in call["user"]
    assert "Hero image:" not in call["user"]
    _assert_pinned(call["user"], FULL_SITE_BATCH_USER_MESSAGE_PIN, "generate_full_site batch 1 user message")

    assert len(dispatch_calls) == 1
    assert dispatch_calls[0]["output_dir"] == project_root / "generated" / "pro" / "full"
    assert dispatch_calls[0]["locked_files"] == {"index.html"}
    assert dispatch_calls[0]["append_only_files"] == {"style.css", "script.js"}


# --- 8. extract_blueprint_task fan-out (protects T4.2 / T4.6 / T4.7) ----------


class _FakeBlueprintQuery:
    def __init__(self, events):
        self.events = events

    def filter(self, *args):
        return self

    def update(self, values):
        self.events.append(("blueprint_update", values))
        return 0

    def count(self):
        self.events.append(("blueprint_count",))
        return 1


class _FakeTaskSession:
    def __init__(self, project, events):
        self.project = project
        self.events = events
        self.added = []

    def get(self, model, key):
        self.events.append(("get", model.__name__, key))
        return self.project

    def query(self, model):
        self.events.append(("query", model.__name__))
        return _FakeBlueprintQuery(self.events)

    def add(self, obj):
        self.added.append(obj)
        self.events.append(("add", type(obj).__name__))

    def commit(self):
        self.events.append(("commit", self.project.status))

    def close(self):
        self.events.append(("close",))


TASK_PROJECT_ID = "11111111-2222-4333-8444-555555555555"
TASK_USER_ID = uuid.UUID("99999999-8888-4777-8666-555555555555")
TASK_DESIGN_MD = "---\nsite_name: Acme\n---\n\n## Home Page\n"


@pytest.fixture
def blueprint_task_env(monkeypatch, tmp_path):
    from app.workers import tasks_blueprint

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    tasks_blueprint.get_settings.cache_clear()
    events: list = []
    project = types.SimpleNamespace(
        id=uuid.UUID(TASK_PROJECT_ID),
        user_id=TASK_USER_ID,
        status="crawled",
        rejection_reason=None,
        estimated_generation_cost_usd=None,
        pending_tier_keys=None,
    )
    session = _FakeTaskSession(project, events)
    monkeypatch.setattr(tasks_blueprint, "SessionLocal", lambda: session)
    monkeypatch.setattr(tasks_blueprint.model_config_service, "get_vision_model", lambda db: "vision/model-x")
    monkeypatch.setattr(
        tasks_blueprint.prompt_template_service, "get_active_template_categories", lambda db: ["business", "portfolio"]
    )
    project_root = tmp_path / "projects" / TASK_PROJECT_ID
    state = types.SimpleNamespace(threshold=1.0, estimate=0.25, pipeline_error=None)

    def fake_pipeline(root, **kwargs):
        events.append(("pipeline", root, kwargs))
        if state.pipeline_error is not None:
            raise state.pipeline_error
        (root / "blueprint").mkdir(parents=True, exist_ok=True)
        (root / "blueprint" / "design.md").write_text(TASK_DESIGN_MD, encoding="utf-8")
        return {
            "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            "blueprint": {"meta": {"site_name": "Acme", "tagline": "t", "colors": {}, "fonts": {}, "tone": "x"}},
            "design_md_path": "blueprint/design.md",
            "scraped_json_path": "blueprint/scraped.json",
            "blueprint_json_path": "blueprint/blueprint.json",
        }

    monkeypatch.setattr(tasks_blueprint, "run_blueprint_pipeline", fake_pipeline)
    monkeypatch.setattr(
        tasks_blueprint.token_usage_service, "record_usage", lambda db, **kw: events.append(("record_usage", kw))
    )

    def fake_estimate(db, tier_keys, design_md):
        events.append(("estimate", list(tier_keys), design_md))
        return types.SimpleNamespace(total_estimated_cost_usd=state.estimate)

    monkeypatch.setattr(tasks_blueprint.cost_estimation_service, "estimate_generation_cost", fake_estimate)
    monkeypatch.setattr(
        tasks_blueprint.cost_settings_service, "get_generation_cost_alert_usd", lambda db: state.threshold
    )
    monkeypatch.setattr(
        tasks_blueprint, "enqueue", lambda db, name, payload: events.append(("enqueue", name, payload))
    )
    yield types.SimpleNamespace(
        task=tasks_blueprint, events=events, session=session, project=project, root=project_root, state=state
    )
    tasks_blueprint.get_settings.cache_clear()


def _expected_task_events(env, tail: list) -> list:
    return [
        ("get", "Project", uuid.UUID(TASK_PROJECT_ID)),
        ("commit", "extracting_blueprint"),
        (
            "pipeline",
            env.root,
            {
                "vision_model": "vision/model-x",
                "page_indices": [0],
                "include_meta": True,
                "available_categories": ["business", "portfolio"],
            },
        ),
        (
            "record_usage",
            {
                "project_id": uuid.UUID(TASK_PROJECT_ID),
                "user_id": TASK_USER_ID,
                "job_id": None,
                "model_name": "vision/model-x",
                "purpose": "blueprint_extraction",
                "prompt_tokens": 120,
                "completion_tokens": 30,
            },
        ),
        ("query", "Blueprint"),
        ("blueprint_update", {"is_current": False}),
        ("query", "Blueprint"),
        ("blueprint_count",),
        ("add", "Blueprint"),
        ("estimate", ["premium", "pro"], TASK_DESIGN_MD),
        *tail,
        ("close",),
    ]


def test_extract_blueprint_task_fans_out_one_job_per_tier(blueprint_task_env):
    """T4.2 / T4.6 / T4.7: the redesign blueprint stage calls the pipeline
    with page_indices=[0], include_meta=True and the live categories,
    records usage under the resolved vision model, writes a new current
    Blueprint row (version = existing + 1), and -- under the cost
    threshold -- enqueues one generate_tier job per tier, in order, before
    the final commit."""
    env = blueprint_task_env
    assert env.task.extract_blueprint_task(TASK_PROJECT_ID, ["premium", "pro"]) == TASK_PROJECT_ID
    assert env.events == _expected_task_events(
        env,
        [
            ("enqueue", "generate_tier", {"project_id": TASK_PROJECT_ID, "tier": "premium"}),
            ("enqueue", "generate_tier", {"project_id": TASK_PROJECT_ID, "tier": "pro"}),
            ("commit", "blueprint_ready"),
        ],
    )
    assert env.project.status == "blueprint_ready"
    assert env.project.estimated_generation_cost_usd is None
    assert env.project.pending_tier_keys is None

    (row,) = env.session.added
    assert {
        "project_id": row.project_id,
        "version": row.version,
        "source": row.source,
        "design_md_storage_path": row.design_md_storage_path,
        "scraped_json_storage_path": row.scraped_json_storage_path,
        "blueprint_json_storage_path": row.blueprint_json_storage_path,
        "site_name": row.site_name,
        "is_current": row.is_current,
    } == {
        "project_id": uuid.UUID(TASK_PROJECT_ID),
        "version": 2,
        "source": "ai_extracted",
        "design_md_storage_path": "blueprint/design.md",
        "scraped_json_storage_path": "blueprint/scraped.json",
        "blueprint_json_storage_path": "blueprint/blueprint.json",
        "site_name": "Acme",
        "is_current": True,
    }


def test_extract_blueprint_task_cost_gate_pauses_without_fan_out(blueprint_task_env):
    """T4.6 reuses the cost gate: over the threshold, the redesign stage sets
    awaiting_cost_approval + the estimate + pending_tier_keys and enqueues
    nothing."""
    env = blueprint_task_env
    env.state.estimate = 5.0
    env.task.extract_blueprint_task(TASK_PROJECT_ID, ["premium", "pro"])
    assert env.events == _expected_task_events(env, [("commit", "awaiting_cost_approval")])
    assert env.project.status == "awaiting_cost_approval"
    assert env.project.estimated_generation_cost_usd == 5.0
    assert env.project.pending_tier_keys == ["premium", "pro"]


def test_extract_blueprint_task_pipeline_failure_marks_failed(blueprint_task_env):
    """Pipeline failure: status failed, a user-facing reason, one commit,
    the exception re-raised, nothing enqueued."""
    env = blueprint_task_env
    env.state.pipeline_error = RuntimeError("raw debug text")
    with pytest.raises(RuntimeError):
        env.task.extract_blueprint_task(TASK_PROJECT_ID, ["premium", "pro"])
    assert env.events[-2:] == [("commit", "failed"), ("close",)]
    assert not any(event[0] == "enqueue" for event in env.events)
    assert env.project.status == "failed"
    assert env.project.rejection_reason == "Something went wrong while analyzing your site. Please try again."


# --- 9. SEO facts + JSON-LD stripping (protects T5.4) -------------------------


def _seo_blueprint(with_optional: bool) -> BlueprintDocument:
    home = PageSections(
        hero=HeroSection(headline="Fresh bread"),
        contact=ContactSection(address="1 Main  St,\nSpringfield", email=" Hi@Acme.Example ", phone="(555) 010-0100"),
    )
    if with_optional:
        home.testimonials = [TestimonialItem(quote="Great", author="Jo")]
        home.pricing = [PricingPlan(plan="Loaf", price="$5")]
        home.credentials_awards = [CredentialItem(name="Best Bakery 2024")]
    other = PageSections(contact=ContactSection(phone="+1 555 222 3333"))
    return BlueprintDocument(
        meta=MetaBlock(
            site_name="Acme Bakery",
            colors=ColorPalette(primary="#111111", secondary="#222222", accent="#333333"),
            fonts=Fonts(heading="Inter", body="Inter"),
        ),
        pages=[
            PageBlueprint(page_url="https://acme.example/", sections=home),
            PageBlueprint(page_url="https://acme.example/contact", sections=other),
        ],
    )


def test_blueprint_facts_pinned():
    """T5.4 adds a placeholder filter to blueprint_facts; for a redesign
    blueprint (no placeholders) the facts must stay exactly these."""
    from app.ai.seo_postprocess import blueprint_facts

    assert blueprint_facts(_seo_blueprint(with_optional=True)) == {
        "phones": {"5550100100", "15552223333"},
        "emails": {"hi@acme.example"},
        "address_text": "1 main st, springfield",
        "testimonials": True,
        "pricing": True,
        "credentials": True,
    }
    assert blueprint_facts(_seo_blueprint(with_optional=False)) == {
        "phones": {"5550100100", "15552223333"},
        "emails": {"hi@acme.example"},
        "address_text": "1 main st, springfield",
        "testimonials": False,
        "pricing": False,
        "credentials": False,
    }


SEO_JSONLD = {
    "@context": "https://schema.org",
    "@type": "Bakery",
    "name": "Acme Bakery",
    "telephone": "+1 (555) 999-8888",
    "email": "hi@acme.example",
    "address": {"@type": "PostalAddress", "streetAddress": "1 Main St", "addressLocality": "Springfield"},
    "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.9"},
    "priceRange": "$$",
    "award": "Best Bakery 2024",
    "department": [{"@type": "Store", "telephone": "555-010-0100", "email": "fake@other.example"}],
}


def _seo_page(tmp_path: Path) -> Path:
    out = tmp_path / "seo"
    out.mkdir()
    (out / "index.html").write_text(
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Acme Bakery</title>"
        "<script type=\"application/ld+json\">" + json.dumps(SEO_JSONLD) + "</script></head>"
        "<body><h1>Fresh bread</h1></body></html>",
        encoding="utf-8",
    )
    return out


def _jsonld_after_finalize(out: Path) -> dict:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup((out / "index.html").read_text(encoding="utf-8"), "html.parser")
    (script,) = soup.find_all("script", attrs={"type": "application/ld+json"})
    return json.loads(script.string)


def test_finalize_seo_strips_unknown_contact_and_fabricated_claims(tmp_path):
    """T5.4: finalize_seo strips a phone/email not in the blueprint, and
    ratings/prices/awards when the redesign site had none; known contact
    details stay. Pinned exactly."""
    from app.ai.seo_postprocess import finalize_seo

    out = _seo_page(tmp_path)
    report = finalize_seo(out, _seo_blueprint(with_optional=False), "https://acme.example")

    assert _jsonld_after_finalize(out) == {
        "@context": "https://schema.org",
        "@type": "Bakery",
        "name": "Acme Bakery",
        "email": "hi@acme.example",
        "address": {"@type": "PostalAddress", "streetAddress": "1 Main St", "addressLocality": "Springfield"},
        "department": [{"@type": "Store", "telephone": "555-010-0100"}],
    }
    assert report["jsonld_fields_removed"] == [
        "index.html: $.telephone (not in the source site's contact details)",
        "index.html: $.aggregateRating (no testimonials on the source site)",
        "index.html: $.priceRange (no pricing on the source site)",
        "index.html: $.award (no credentials on the source site)",
        "index.html: $.department[0].email (not in the source site's contact details)",
    ]
    assert report["jsonld_dropped_invalid"] == []


def test_finalize_seo_keeps_claims_the_site_made(tmp_path):
    """T5.4: with testimonials/pricing/credentials on the site, only the
    unknown contact details are stripped."""
    from app.ai.seo_postprocess import finalize_seo

    out = _seo_page(tmp_path)
    report = finalize_seo(out, _seo_blueprint(with_optional=True), "https://acme.example")
    expected = dict(SEO_JSONLD)
    del expected["telephone"]
    expected["department"] = [{"@type": "Store", "telephone": "555-010-0100"}]
    assert _jsonld_after_finalize(out) == expected
    assert report["jsonld_fields_removed"] == [
        "index.html: $.telephone (not in the source site's contact details)",
        "index.html: $.department[0].email (not in the source site's contact details)",
    ]


# --- 10. generate_full_site_task review + build calls (protects T4.10) --------


class _FullSiteQuery:
    def __init__(self, session, target):
        self.session = session
        self.target = getattr(target, "__name__", None) or str(target)

    def filter(self, *args):
        return self

    def order_by(self, *args):
        return self

    def one_or_none(self):
        return self.session.blueprint_row

    def first(self):
        self.session.events.append(("first", self.target))
        if self.target == "GenerationJob":
            return self.session.preview_job
        if self.target == "TokenUsageLog.model_name":
            return ("gen/model-y",)
        return None

    def update(self, values):
        return 0

    def count(self):
        return 1


class _FullSiteSession:
    def __init__(self, project, job, preview_job, blueprint_row):
        self.project, self.job, self.preview_job, self.blueprint_row = project, job, preview_job, blueprint_row
        self.events: list = []
        self.added: list = []

    def get(self, model, key):
        self.events.append(("get", model.__name__))
        return {"Project": self.project, "GenerationJob": self.job}.get(model.__name__)

    def query(self, target):
        return _FullSiteQuery(self, target)

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        pass

    def commit(self):
        self.events.append(("commit",))

    def close(self):
        self.events.append(("close",))


def _three_page_scraped() -> BlueprintDocument:
    scraped = _review_scraped()
    scraped.pages.append(
        PageBlueprint(page_url="https://acme.example.com/contact", sections=PageSections(hero=HeroSection(headline="Hi")))
    )
    return scraped


@pytest.fixture
def full_site_task_env(monkeypatch, tmp_path):
    """generate_full_site_task with a recording fake session (Project and
    GenerationJob are Postgres-only), a fake review_blueprint and a fake
    generate_full_site. No AI call, no DB."""
    from app.workers import tasks_full_site

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    tasks_full_site.get_settings.cache_clear()
    project_root = tmp_path / "projects" / TASK_PROJECT_ID
    (project_root / "blueprint").mkdir(parents=True)
    scraped = _three_page_scraped()
    home_only = scraped.model_copy(deep=True)
    home_only.pages = home_only.pages[:1]
    (project_root / "blueprint" / "scraped.json").write_text(json.dumps(scraped.model_dump(mode="json")), encoding="utf-8")
    (project_root / "blueprint" / "blueprint.json").write_text(
        json.dumps(home_only.model_dump(mode="json")), encoding="utf-8"
    )
    project = types.SimpleNamespace(
        id=uuid.UUID(TASK_PROJECT_ID), user_id=TASK_USER_ID, kind="redesign", brand_draft_id=None
    )
    job = types.SimpleNamespace(id=uuid.uuid4(), overall_status="running", failure_reason=None, finished_at=None)
    preview_job = types.SimpleNamespace(id=uuid.uuid4(), output=types.SimpleNamespace(template_used="tpl_prompt.txt"))
    blueprint_row = types.SimpleNamespace(
        scraped_json_storage_path="blueprint/scraped.json",
        blueprint_json_storage_path="blueprint/blueprint.json",
        design_md_storage_path="blueprint/design.md",
    )
    session = _FullSiteSession(project, job, preview_job, blueprint_row)
    monkeypatch.setattr(tasks_full_site, "SessionLocal", lambda: session)
    monkeypatch.setattr(tasks_full_site.model_config_service, "get_vision_model", lambda db: "vision/model-x")
    monkeypatch.setattr(tasks_full_site.token_usage_service, "record_usage", lambda db, **kw: None)
    reviews: list = []
    builds: list = []

    def fake_review(*args, **kwargs):
        reviews.append((args, kwargs))
        reviewed = args[1].model_copy(deep=True)
        reviewed.pages = [reviewed.pages[i] for i in kwargs["page_indices"]]
        return reviewed, {"prompt_tokens": 7, "completion_tokens": 3}

    def fake_build(*args, **kwargs):
        builds.append((args, kwargs))
        return {
            "postprocess": {
                "contrast_warnings": [],
                "alt_text_added": 0,
                "og_tags_added": 0,
                "reveal_visibility_fixes": 0,
                "sitemap_written": True,
            },
            "template_used": "tpl_prompt.txt",
            "output_dir": "generated/pro/full",
            "summary": "ok",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            "iterations": 1,
            "model": "gen/model-y",
        }

    monkeypatch.setattr(tasks_full_site, "review_blueprint", fake_review)
    monkeypatch.setattr(tasks_full_site, "generate_full_site", fake_build)
    yield types.SimpleNamespace(
        task=tasks_full_site,
        session=session,
        project=project,
        job=job,
        root=project_root,
        scraped=scraped,
        reviews=reviews,
        builds=builds,
    )
    tasks_full_site.get_settings.cache_clear()


def test_generate_full_site_task_redesign_review_and_build_calls_pinned(full_site_task_env):
    """T4.10 adds from-brief kwargs for kind == "new" only: a redesign's
    full-site run must call review_blueprint with exactly these arguments
    (no source_kind / brief_text at all), never look up a wizard draft, and
    build with the preview's template and model."""
    env = full_site_task_env
    env.task.generate_full_site_task(TASK_PROJECT_ID, "pro", str(env.job.id))

    assert env.reviews == [
        ((env.root, env.scraped), {"model": "vision/model-x", "page_indices": [1, 2], "include_meta": False})
    ]
    assert env.builds == [
        ((env.root, "pro"), {"template_override": "tpl_prompt.txt", "generation_model": "gen/model-y"})
    ]
    assert ("get", "ProjectDraft") not in env.session.events
    assert ("first", "ProjectDraft") not in env.session.events
    assert env.job.overall_status == "succeeded"
    written = json.loads((env.root / "blueprint" / "blueprint.json").read_text(encoding="utf-8"))
    assert [page["page_url"] for page in written["pages"]] == [page.page_url for page in env.scraped.pages]


# --- 11. full-site / SEO tasks without a brand selection (protects T3.10) ----


def _tree(base: Path) -> dict[str, bytes]:
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}


FULL_SITE_SESSION_EVENTS = [
    ("get", "Project"),
    ("get", "GenerationJob"),
    ("first", "GenerationJob"),
    ("first", "TokenUsageLog.model_name"),
    ("commit",),
    ("close",),
]


def test_generate_full_site_task_without_selection_session_and_output_pinned(full_site_task_env):
    """T3.10 adds a brand re-apply step after the job's commit. A redesign
    that never ran an image agent (no brand_candidates/ folder) must make
    exactly these session calls and leave the built files untouched."""
    env = full_site_task_env
    full = env.root / "generated" / "pro" / "full"
    full.mkdir(parents=True)
    (full / "index.html").write_text('<img src="images/logo.png" width="120" height="40">', encoding="utf-8")
    (full / "style.css").write_text(".hero{background:url(images/hero.jpg)}", encoding="utf-8")
    before = _tree(env.root / "generated")

    env.task.generate_full_site_task(TASK_PROJECT_ID, "pro", str(env.job.id))

    assert env.session.events == FULL_SITE_SESSION_EVENTS
    assert [type(obj).__name__ for obj in env.session.added] == ["Blueprint", "GenerationOutput"]
    assert env.job.overall_status == "succeeded"
    assert _tree(env.root / "generated") == before
    assert not (env.root / "brand_swap").exists()


class _SeoQuery:
    def __init__(self, session, target):
        self.session = session
        self.target = getattr(target, "__name__", None) or str(target)

    def filter(self, *args):
        return self

    def order_by(self, *args):
        return self

    def first(self):
        self.session.events.append(("first", self.target))
        # The first lookup is the full_site scope: none, so the preview is used.
        if self.target == "GenerationJob" and self.session.lookups > 0:
            return self.session.preview_job
        self.session.lookups += 1
        return None


class _SeoSession(_FullSiteSession):
    def __init__(self, project, job, preview_job):
        super().__init__(project, job, preview_job, None)
        self.lookups = 0

    def query(self, target):
        return _SeoQuery(self, target)


@pytest.fixture
def seo_task_env(monkeypatch, tmp_path):
    """run_seo_task with a recording fake session, a fake run_seo_pass that
    edits the seo/ copy, and progress persistence captured in memory."""
    from app.services import job_progress
    from app.workers import tasks_seo

    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    tasks_seo.get_settings.cache_clear()
    root = tmp_path / "projects" / TASK_PROJECT_ID
    (root / "blueprint").mkdir(parents=True)
    (root / "blueprint" / "blueprint.json").write_text(
        json.dumps(_review_scraped().model_dump(mode="json")), encoding="utf-8"
    )
    (root / "metadata.json").write_text(json.dumps({"source_url": "https://acme.example.com/"}), encoding="utf-8")
    preview = root / "generated" / "pro"
    (preview / "images").mkdir(parents=True)
    (preview / "index.html").write_text(
        '<html><head><title>Acme</title></head><body><img src="images/logo.png" width="120" height="40"></body></html>',
        encoding="utf-8",
    )
    (preview / "images" / "logo.png").write_bytes(_png())

    project = types.SimpleNamespace(
        id=uuid.UUID(TASK_PROJECT_ID), user_id=TASK_USER_ID, kind="redesign", source_url="https://acme.example.com/"
    )
    job = types.SimpleNamespace(id=uuid.uuid4(), overall_status="running", failure_reason=None, finished_at=None)
    preview_output = types.SimpleNamespace(template_used="tpl_prompt.txt", output_storage_path="generated/pro")
    preview_job = types.SimpleNamespace(id=uuid.uuid4(), scope="preview", output=preview_output)
    preview_output.job = preview_job
    session = _SeoSession(project, job, preview_job)
    monkeypatch.setattr(tasks_seo, "SessionLocal", lambda: session)
    monkeypatch.setattr(tasks_seo, "check_free_disk_space", lambda: None)
    monkeypatch.setattr(tasks_seo.model_config_service, "get_generation_model", lambda tier, db: "gen/model-y")
    monkeypatch.setattr(
        tasks_seo.token_usage_service, "record_usage", lambda db, **kw: types.SimpleNamespace(cost_estimate_usd=0.0)
    )
    persisted: list = []
    monkeypatch.setattr(job_progress, "persist_to_db", lambda job_id, state: persisted.append(json.loads(json.dumps(state))))
    passes: list = []

    def fake_seo_pass(seo_dir, **kwargs):
        passes.append((seo_dir, sorted(kwargs)))
        page = seo_dir / "index.html"
        page.write_text(page.read_text(encoding="utf-8").replace("<title>Acme</title>", "<title>Acme | Home</title>"), encoding="utf-8")
        return {
            "summary": "ok",
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            "iterations": 1,
            "model": "gen/model-y",
            "report": {"edits": 1, "pages_edited": ["index.html"]},
        }

    monkeypatch.setattr(tasks_seo, "run_seo_pass", fake_seo_pass)
    yield types.SimpleNamespace(
        task=tasks_seo, session=session, job=job, root=root, persisted=persisted, passes=passes
    )
    tasks_seo.get_settings.cache_clear()


SEO_SESSION_EVENTS = [
    ("get", "Project"),
    ("get", "GenerationJob"),
    ("first", "GenerationJob"),
    ("first", "GenerationJob"),
    ("commit",),
    ("close",),
]


def test_run_seo_task_without_selection_session_and_output_pinned(seo_task_env):
    """T3.10 adds a brand re-apply step after the SEO job's commit. Without
    a brand_candidates/ folder the session calls, the seo/ output, the
    progress log and the returned dict stay exactly as before."""
    env = seo_task_env
    result = env.task.run_seo_task(TASK_PROJECT_ID, "pro", str(env.job.id))

    assert result == {"output_dir": "generated/pro/seo", "report": {"edits": 1, "pages_edited": ["index.html"]}}
    assert env.session.events == SEO_SESSION_EVENTS
    assert [type(obj).__name__ for obj in env.session.added] == ["GenerationOutput"]
    assert env.job.overall_status == "succeeded"
    seo = env.root / "generated" / "pro" / "seo"
    assert _tree(seo) == {
        "images/logo.png": _png(),
        "index.html": (
            b'<html><head><title>Acme | Home</title></head><body><img src="images/logo.png" width="120" height="40">'
            b"</body></html>"
        ),
    }
    final = env.persisted[-1]
    assert final["status"] == "succeeded"
    assert [entry["message"] for entry in final["log"]] == [
        "Copying your site",
        "Working on a copy of the single-page site (2 file(s)); the original stays untouched",
        "Public address: https://acme.example.com · model: gen/model-y",
        "Saving",
        "Tokens: 2 in / 1 out · est. $0.0000 · 1 step(s)",
    ]
    assert final["detail"] == "1 edit(s) on 1 page(s) · sitemap, robots.txt and llms.txt added"
    assert not (env.root / "brand_swap").exists()
