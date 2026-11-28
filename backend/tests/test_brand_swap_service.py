"""brand_swap_service (Phase 2 T3.9): switching a purchased tier's logo /
hero on fixture sites. No AI or HTTP calls; selections and batches are plain
model objects (a SQLite session only for reapply_if_selected)."""
import json
import shutil
import uuid
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import BrandImageSelection, ImageBatch, User
from app.services import brand_swap_service as swap
from app.services.brand_swap_service import BrandSwapError

LOGO = "ab12cd34_logo.png"
HERO = "ef56ab78_hero.jpg"

REDESIGN_INDEX = (
    "<!DOCTYPE html><html><head>"
    f'<meta property="og:image" content="https://example.com/images/{LOGO}">'
    f"<style>.hero{{background:url('images/{HERO}') center}}</style></head>\n<body>"
    f'<header><img src="images/{LOGO}" alt="Acme" width="120" height="40" class="logo"></header>\n'
    f"<p>Notes: images/{LOGO}.bak and x{LOGO} stay as they are &amp; so does this.</p>\n"
    f'<footer><img src="./images/{LOGO}" alt="Acme"></footer></body></html>\n'
)
REDESIGN_CSS = f'.banner{{background-image:url("images/{HERO}")}}\n.other{{background:url(images/other.png)}}\n'


def _img(size, color=(200, 30, 30, 255), fmt="PNG") -> bytes:
    out = BytesIO()
    image = Image.new("RGBA", size, color)
    if fmt != "PNG":
        image = image.convert("RGB")
    image.save(out, fmt)
    return out.getvalue()


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def _snapshot(root: Path) -> dict[str, bytes]:
    base = root / "generated"
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}


def _candidates(root: Path) -> dict[str, Path]:
    files = {
        "logo-1": ("logo-1.png", _img((80, 40))),
        "logo-2": ("logo-2.png", _img((100, 100), (10, 120, 10, 255))),
        "hero-1": ("hero-1.webp", _img((160, 90), fmt="WEBP")),
    }
    paths = {}
    for cid, (name, data) in files.items():
        path = root / "brand_candidates" / "pro" / "1" / name
        _write(path, data)
        paths[cid] = path
    return paths


def _sel(role: str) -> BrandImageSelection:
    return BrandImageSelection(project_id=uuid.uuid4(), tier="pro", role=role, version=0)


@pytest.fixture
def redesign(tmp_path):
    root = tmp_path / "projects" / str(uuid.uuid4())
    _write(root / "metadata.json", "{}")
    blueprint = {
        "meta": {"logo": f"snapshot/assets/{LOGO}"},
        "pages": [{"sections": {"hero": {"background_image": f"snapshot/assets/{HERO}"}}}],
    }
    _write(root / "blueprint" / "blueprint.json", json.dumps(blueprint))
    for sub in ("", "full/", "seo/"):
        base = root / "generated" / "pro" / sub
        _write(base / "index.html", REDESIGN_INDEX)
        _write(base / "style.css", REDESIGN_CSS)
        _write(base / "images" / LOGO, _img((300, 100), (0, 0, 255, 255)))
        _write(base / "images" / HERO, _img((400, 200), fmt="JPEG"))
        _write(base / "images" / "other.png", _img((10, 10)))
    _write(root / "generated" / "pro" / "full" / "about-us.html", f'<img src="images/{LOGO}" height="20">')
    _write(root / "downloads" / "pro.zip", b"zip")
    return root


def test_apply_switch_then_original_is_byte_identical(redesign):
    root = redesign
    before = _snapshot(root)
    cands = _candidates(root)
    sel = _sel("logo")

    assert swap.apply_selection(root, sel, cands["logo-1"]) == 1
    assert sel.original_ref == LOGO
    assert sel.details["dirs"] == {"preview": "applied", "full": "applied", "seo": "applied"}
    assert not (root / "downloads" / "pro.zip").exists()
    for sub in ("", "full/", "seo/"):
        html = (root / "generated" / "pro" / sub / "index.html").read_text()
        assert '<img src="images/brand-logo.png" alt="Acme" width="120" height="40" class="logo">' not in html
        assert '<img src="images/brand-logo.png" alt="Acme" width="80" height="40" class="logo">' in html
        assert '<img src="./images/brand-logo.png" alt="Acme">' in html
        assert 'content="https://example.com/images/brand-logo.png"' in html
        # Precise matching: plain text and look-alike names are untouched.
        assert f"images/{LOGO}.bak and x{LOGO} stay" in html
        assert (root / "generated" / "pro" / sub / "images" / "brand-logo.png").read_bytes() == cands["logo-1"].read_bytes()
        # The original file stays, and the hero is untouched.
        assert (root / "generated" / "pro" / sub / "images" / LOGO).exists()
        assert f"url('images/{HERO}')" in html
    about = (root / "generated" / "pro" / "full" / "about-us.html").read_text()
    assert about == '<img src="images/brand-logo.png" height="20">'  # one dimension: left alone

    assert swap.apply_selection(root, sel, cands["logo-2"]) == 2
    html = (root / "generated" / "pro" / "index.html").read_text()
    assert '<img src="images/brand-logo.png" alt="Acme" width="40" height="40" class="logo">' in html
    assert (root / "generated" / "pro" / "images" / "brand-logo.png").read_bytes() == cands["logo-2"].read_bytes()

    sel.candidate_id = "logo-2"
    assert swap.restore_original(root, sel) == 3
    assert sel.candidate_id is None and sel.batch_id is None
    assert _snapshot(root) == before


def test_logo_and_hero_undo_independently(redesign):
    root = redesign
    before = _snapshot(root)
    cands = _candidates(root)
    logo, hero = _sel("logo"), _sel("hero")
    swap.apply_selection(root, logo, cands["logo-1"])
    swap.apply_selection(root, hero, cands["hero-1"])
    css = (root / "generated" / "pro" / "style.css").read_text()
    assert css == '.banner{background-image:url("images/brand-hero.webp")}\n.other{background:url(images/other.png)}\n'
    html = (root / "generated" / "pro" / "index.html").read_text()
    assert "url('images/brand-hero.webp')" in html

    swap.restore_original(root, logo)
    html = (root / "generated" / "pro" / "index.html").read_text()
    assert f'src="images/{LOGO}"' in html and "url('images/brand-hero.webp')" in html
    assert not (root / "generated" / "pro" / "images" / "brand-logo.png").exists()

    swap.restore_original(root, hero)
    assert _snapshot(root) == before


def test_redesign_hero_the_generator_did_not_use_is_not_used(redesign):
    root = redesign
    blueprint = {"meta": {}, "pages": [{"sections": {"hero": {"background_image": "snapshot/assets/zz99zz99_hero.jpg"}}}]}
    _write(root / "blueprint" / "blueprint.json", json.dumps(blueprint))
    before = _snapshot(root)
    sel = _sel("hero")
    swap.apply_selection(root, sel, _candidates(root)["hero-1"])
    assert sel.details["dirs"] == {"preview": "not_used", "full": "not_used", "seo": "not_used"}
    assert _snapshot(root) == before


def test_paths_cannot_escape_the_project(redesign):
    root = redesign
    _candidates(root)
    outside = root.parent / "evil.png"
    _write(outside, _img((10, 10)))

    def batch(path, tier="pro", role="logo"):
        return ImageBatch(tier=tier, role=role, candidates=[{"id": "c1", "path": path, "passed": True}])

    for bad in ("../evil.png", "generated/pro/images/other.png", str(outside), "brand_candidates/pro/../../evil.png"):
        with pytest.raises(BrandSwapError):
            swap.resolve_candidate_path(root, batch(bad), "c1", tier="pro", role="logo")
    ok = "brand_candidates/pro/1/logo-1.png"
    with pytest.raises(BrandSwapError):
        swap.resolve_candidate_path(root, batch(ok, tier="premium"), "c1", tier="pro", role="logo")
    with pytest.raises(BrandSwapError):
        swap.resolve_candidate_path(root, batch(ok), "other-id", tier="pro", role="logo")
    assert swap.resolve_candidate_path(root, batch(ok), "c1", tier="pro", role="logo").name == "logo-1.png"

    with pytest.raises(BrandSwapError):
        swap.output_dirs(root, "../x")
    before = _snapshot(root)
    with pytest.raises(BrandSwapError):
        swap.apply_selection(root, _sel("logo"), outside)
    bad_tier = _sel("logo")
    bad_tier.tier = "../.."
    with pytest.raises(BrandSwapError):
        swap.apply_selection(root, bad_tier, root / "brand_candidates" / "pro" / "1" / "logo-1.png")
    assert _snapshot(root) == before


def test_reserialised_copy_falls_back_to_reference_rewrite(redesign):
    root = redesign
    base = root / "generated" / "pro"
    shutil.rmtree(base / "seo")
    sel = _sel("logo")
    swap.apply_selection(root, sel, _candidates(root)["logo-1"])
    # An SEO pass built seo/ from the switched site and re-serialised it.
    seo = base / "seo"
    _write(seo / "index.html", '<img alt="Acme" class="logo" height="40" src="images/brand-logo.png" width="80"/>')
    _write(seo / "images" / "brand-logo.png", (base / "images" / "brand-logo.png").read_bytes())
    _write(seo / "images" / LOGO, (base / "images" / LOGO).read_bytes())

    swap.restore_original(root, sel)
    assert (seo / "index.html").read_text() == (
        f'<img alt="Acme" class="logo" height="40" src="images/{LOGO}" width="80"/>'
    )
    assert not (seo / "images" / "brand-logo.png").exists()


# --- new sites ------------------------------------------------------------


@pytest.fixture
def new_site(tmp_path):
    root = tmp_path / "projects" / str(uuid.uuid4())
    _write(root / "metadata.json", json.dumps({"kind": "new"}))
    return root


def test_new_site_wordmark_and_dark_logo_without_light(new_site):
    root = new_site
    dark = _img((60, 30), (255, 255, 255, 255))
    _write(root / "brand_assets" / "brand-logo-dark.png", dark)  # no light logo file
    base = root / "generated" / "pro"
    _write(base / "index.html", (
        '<html><head></head><body><header><a href="index.html" class="brand" data-rdw="logo">Acme</a></header>'
        '<footer class="dark"><img src="images/brand-logo-dark.png" alt="Acme" data-rdw="logo" width="60" height="30">'
        "<span>Acme</span></footer></body></html>"
    ))
    _write(base / "images" / "brand-logo-dark.png", dark)
    before = _snapshot(root)
    cands = _candidates(root)
    sel = _sel("logo")

    swap.apply_selection(root, sel, cands["logo-1"])
    html = (base / "index.html").read_text()
    assert '<a href="index.html" class="brand" data-rdw="logo"><img src="images/brand-logo.png" alt="" width="80" height="40"' in html
    assert 'data-rdw-swap="logo">Acme</a>' in html
    assert '<img src="images/brand-logo-dark.png" alt="Acme" data-rdw="logo" width="60" height="30">' in html
    assert (base / "images" / "brand-logo.png").read_bytes() == cands["logo-1"].read_bytes()
    with Image.open(base / "images" / "brand-logo-dark.png") as img:
        assert img.size == (80, 40) and img.convert("RGBA").getpixel((40, 20)) == (255, 255, 255, 255)
    assert sel.original_ref is None and sel.details["original_dark_ref"] == "brand-logo-dark.png"

    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_new_site_uploaded_logo_overwritten_then_restored(new_site):
    root = new_site
    upload = _img((50, 50), (0, 0, 0, 255))
    _write(root / "brand_assets" / "brand-logo.png", upload)
    base = root / "generated" / "pro"
    _write(base / "index.html", '<header><img src="images/brand-logo.png" alt="Acme" data-rdw="logo"> Acme</header>')
    _write(base / "images" / "brand-logo.png", upload)
    before = _snapshot(root)
    sel = _sel("logo")
    swap.apply_selection(root, sel, _candidates(root)["logo-1"])
    assert sel.details["dirs"] == {"preview": "applied"}
    assert (base / "images" / "brand-logo.png").read_bytes() != upload
    assert not (base / "images" / "brand-logo-dark.png").exists()  # no dark anchor, no dark file
    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_new_site_gradient_hero_gets_a_background_and_restores(new_site):
    root = new_site
    base = root / "generated" / "pro"
    _write(base / "index.html", '<html><head><title>A</title></head><body><section class="hero" data-rdw="hero"><h1>Hi</h1></section></body></html>')
    before = _snapshot(root)
    sel = _sel("hero")
    swap.apply_selection(root, sel, _candidates(root)["hero-1"])
    html = (base / "index.html").read_text()
    assert '<style data-rdw-swap="hero">[data-rdw="hero"]{background-image:' in html
    assert 'url("images/brand-hero.webp")' in html and html.count("</head>") == 1
    assert (base / "images" / "brand-hero.webp").is_file()
    swap.restore_original(root, sel)
    assert _snapshot(root) == before


# --- reapply hook ---------------------------------------------------------


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[User.__table__, ImageBatch.__table__, BrandImageSelection.__table__])
    with Session(bind=engine) as session:
        yield session


def test_reapply_without_selection_touches_nothing(redesign, db):
    before = _snapshot(redesign)
    assert swap.reapply_if_selected(db, redesign, uuid.uuid4(), "pro") == []
    assert _snapshot(redesign) == before
    assert not (redesign / "brand_swap").exists()
    assert (redesign / "downloads" / "pro.zip").exists()


def test_reapply_updates_a_copy_built_after_the_switch(redesign, db):
    root = redesign
    base = root / "generated" / "pro"
    shutil.rmtree(base / "full")
    shutil.rmtree(base / "seo")
    before = _snapshot(root)
    cands = _candidates(root)
    user = User(email="swap@example.com")
    db.add(user)
    db.flush()
    pid = uuid.uuid4()
    batch = ImageBatch(
        user_id=user.id, project_id=pid, tier="pro", run_number=1, role="logo", status="succeeded",
        candidates=[{"id": "logo-1", "path": "brand_candidates/pro/1/logo-1.png", "passed": True}],
    )
    db.add(batch)
    db.flush()
    sel = BrandImageSelection(project_id=pid, tier="pro", role="logo", batch_id=batch.id, candidate_id="logo-1")
    db.add(sel)
    db.flush()
    swap.apply_selection(root, sel, cands["logo-1"])
    assert sel.details["dirs"] == {"preview": "applied"}

    # "Generate all pages" copies the (already switched) preview into full/
    # and builds a new page with the copied header.
    full = base / "full"
    for p in list(base.rglob("*")):
        if p.is_file() and "full" not in p.relative_to(base).parts:
            _write(full / p.relative_to(base), p.read_bytes())
    header = (base / "index.html").read_text().split("<header>")[1].split("</header>")[0]
    _write(full / "about-us.html", f"<header>{header}</header><p>About</p>")

    assert swap.reapply_if_selected(db, root, pid, "pro") == ["logo"]
    assert sel.details["dirs"] == {"preview": "applied", "full": "applied"}
    assert (full / "images" / "brand-logo.png").read_bytes() == cands["logo-1"].read_bytes()

    swap.restore_original(root, sel)
    after = _snapshot(root)
    assert {k: v for k, v in after.items() if not k.startswith("pro/full/")} == before
    # The copy is restored exactly too, even though it never had an original.
    for rel, data in before.items():
        assert after[f"pro/full/{rel[len('pro/'):]}"] == data
    assert f'src="images/{LOGO}" alt="Acme" width="120" height="40"' in (full / "about-us.html").read_text()
    assert not (full / "images" / "brand-logo.png").exists()
