"""brand_swap_service (Phase 2 T3.9): switching a purchased tier's logo on
fixture sites (the hero role was removed with AI hero generation, T11.1).
No AI or HTTP calls; selections and batches are plain model objects (a
SQLite session only for reapply_if_selected)."""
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


def test_hero_role_is_refused_and_the_site_hero_is_untouched(redesign):
    """T11.1: AI hero generation was removed, so "hero" is not a swap role:
    applying, restoring or reading the Original of one refuses and writes
    nothing; a logo switch and Original leave the hero image as it was."""
    root = redesign
    before = _snapshot(root)
    cands = _candidates(root)
    assert swap.SWAP_ROLES == ("logo",)
    for call in (
        lambda: swap.apply_selection(root, _sel("hero"), cands["hero-1"]),
        lambda: swap.restore_original(root, _sel("hero")),
        lambda: swap.original_image_file(root, "pro", "hero"),
    ):
        with pytest.raises(BrandSwapError):
            call()
    assert _snapshot(root) == before and not (root / "brand_swap" / "pro" / "hero.json").exists()

    logo = _sel("logo")
    swap.apply_selection(root, logo, cands["logo-1"])
    assert (root / "generated" / "pro" / "style.css").read_text() == REDESIGN_CSS
    assert f"url('images/{HERO}')" in (root / "generated" / "pro" / "index.html").read_text()
    swap.restore_original(root, logo)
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
    # T3.10 (b): width follows the original 300x100 logo again (was 80).
    assert (seo / "index.html").read_text() == (
        f'<img alt="Acme" class="logo" height="40" src="images/{LOGO}" width="120"/>'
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


def test_new_site_hero_anchor_is_left_alone_by_a_logo_switch(new_site):
    """T11.1: the generator's data-rdw="hero" anchor stays; no AI hero is
    ever injected (a logo switch and Original never touch it)."""
    root = new_site
    base = root / "generated" / "pro"
    page = (
        '<html><head><title>A</title></head><body><header><span data-rdw="logo">Acme</span></header>'
        '<section class="hero" data-rdw="hero"><h1>Hi</h1></section></body></html>'
    )
    _write(base / "index.html", page)
    before = _snapshot(root)
    sel = _sel("logo")
    swap.apply_selection(root, sel, _candidates(root)["logo-1"])
    html = (base / "index.html").read_text()
    assert '<section class="hero" data-rdw="hero"><h1>Hi</h1></section>' in html
    assert 'data-rdw-swap="hero"' not in html and not (base / "images" / "brand-hero.webp").exists()
    with pytest.raises(BrandSwapError):
        swap.apply_selection(root, _sel("hero"), _candidates(root)["hero-1"])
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


def test_reapply_skips_a_legacy_hero_selection(redesign, db, caplog):
    """T11.1: a brand_image_selections row with the old "hero" role (no data
    migration) is skipped silently by the re-apply hook: nothing written,
    no brand_swap.reapply_failed warning."""
    import logging

    root = redesign
    cands = _candidates(root)
    user = User(email="legacy-hero@example.com")
    db.add(user)
    db.flush()
    pid = uuid.uuid4()
    batch = ImageBatch(
        user_id=user.id, project_id=pid, tier="pro", run_number=1, role="hero", status="succeeded",
        candidates=[{"id": "hero-1", "path": "brand_candidates/pro/1/hero-1.webp", "passed": True}],
    )
    db.add(batch)
    db.flush()
    db.add(BrandImageSelection(project_id=pid, tier="pro", role="hero", batch_id=batch.id, candidate_id="hero-1"))
    db.flush()
    assert cands["hero-1"].is_file()
    before = _snapshot(root)
    caplog.set_level(logging.WARNING)

    assert swap.reapply_if_selected(db, root, pid, "pro") == []
    assert swap.reapply_after_build(db, root, pid, "pro") == []
    assert _snapshot(root) == before
    assert (root / "downloads" / "pro.zip").exists()
    assert not [r for r in caplog.records if getattr(r, "event", None) == "brand_swap.reapply_failed"]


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


# --- T3.10: SEO-copy dimensions, crash safety, lock, re-apply hook ---------


def test_seo_copy_original_restores_the_original_aspect_ratio(redesign):
    """Swap logo -> SEO builds seo/ from the swapped site and re-serialises
    it -> Original: the seo/ logo gets the original file's aspect ratio."""
    root = redesign
    base = root / "generated" / "pro"
    shutil.rmtree(base / "seo")
    sel = _sel("logo")
    swap.apply_selection(root, sel, _candidates(root)["logo-2"])  # 100x100: width 40
    seo = base / "seo"
    _write(seo / "index.html", (
        '<header><img alt="Acme" class="logo" height="40" src="images/brand-logo.png" width="40"/></header>'
        '<p><img height="20" src="images/brand-logo.png" width="20"/></p>'
    ))
    _write(seo / "images" / "brand-logo.png", (base / "images" / "brand-logo.png").read_bytes())
    _write(seo / "images" / LOGO, (base / "images" / LOGO).read_bytes())  # 300x100

    swap.restore_original(root, sel)
    assert (seo / "index.html").read_text() == (
        f'<header><img alt="Acme" class="logo" height="40" src="images/{LOGO}" width="120"/></header>'
        f'<p><img height="20" src="images/{LOGO}" width="60"/></p>'
    )


def test_crash_mid_apply_still_restores_byte_identically(redesign, monkeypatch):
    root = redesign
    before = _snapshot(root)
    cands = _candidates(root)
    sel = _sel("logo")
    swap.apply_selection(root, sel, cands["logo-1"])

    real_write = swap._write
    calls = {"n": 0}

    def flaky_write(path, text):
        calls["n"] += 1
        # _prepare's undo writes the 4 swapped html files (index x3 +
        # about-us); fail on the 2nd write of the new apply after that.
        if calls["n"] == 6:
            raise OSError("disk full")
        real_write(path, text)

    monkeypatch.setattr(swap, "_write", flaky_write)
    with pytest.raises(OSError):
        swap.apply_selection(root, sel, cands["logo-2"])
    assert calls["n"] == 6
    # Some dirs carry the new candidate, some the original: the journal on
    # disk knows exactly which.
    preview_html = (root / "generated" / "pro" / "index.html").read_text()
    assert 'width="40" height="40"' in preview_html
    journal = json.loads((root / "brand_swap" / "pro" / "logo.json").read_text(encoding="utf-8"))
    assert any('width="40" height="40"' in new for _, new in journal["dirs"]["preview"]["edits"]["index.html"])
    monkeypatch.setattr(swap, "_write", real_write)

    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_crash_during_the_first_apply_still_restores(redesign, monkeypatch):
    root = redesign
    before = _snapshot(root)
    sel = _sel("logo")
    real_write = swap._write

    def failing_second(path, text, _n=[0]):
        _n[0] += 1
        if _n[0] == 2:
            raise OSError("boom")
        real_write(path, text)

    monkeypatch.setattr(swap, "_write", failing_second)
    with pytest.raises(OSError):
        swap.apply_selection(root, sel, _candidates(root)["logo-1"])
    assert (root / "brand_swap" / "pro" / "logo.json").is_file()
    assert sel.version == 0  # never reached _finish
    monkeypatch.setattr(swap, "_write", real_write)
    swap.restore_original(root, sel)
    assert _snapshot(root) == before


class _FakeBind:
    def __init__(self, name):
        self.dialect = type("D", (), {"name": name})()


class _LockDb:
    def __init__(self, dialect):
        self.bind = _FakeBind(dialect)
        self.executed = []

    def get_bind(self):
        return self.bind

    def execute(self, stmt, params):
        self.executed.append((str(stmt), params))


def test_tier_lock_takes_a_per_project_tier_advisory_xact_lock():
    pid = uuid.uuid4()
    db = _LockDb("postgresql")
    swap.tier_lock(db, pid, "pro")
    ns, key = swap.tier_lock_key(pid, "pro")
    assert db.executed == [("SELECT pg_advisory_xact_lock(:ns, :key)", {"ns": ns, "key": key})]
    assert ns == swap.TIER_LOCK_NAMESPACE and -(2**31) <= key < 2**31
    assert swap.tier_lock_key(pid, "pro") == (ns, key)
    assert swap.tier_lock_key(pid, "premium") != (ns, key)
    assert swap.tier_lock_key(uuid.uuid4(), "pro") != (ns, key)

    sqlite = _LockDb("sqlite")
    swap.tier_lock(sqlite, pid, "pro")
    assert sqlite.executed == []


def test_reapply_after_build_without_candidates_makes_no_db_call(redesign):
    class NoDb:
        def __getattr__(self, name):
            raise AssertionError(f"db.{name} used")

    before = _snapshot(redesign)
    assert swap.reapply_after_build(NoDb(), redesign, uuid.uuid4(), "pro") == []
    assert _snapshot(redesign) == before


def test_reapply_after_build_never_raises(redesign, monkeypatch, caplog):
    _candidates(redesign)
    calls = []

    class Db:
        def get_bind(self):
            return _FakeBind("sqlite")

        def commit(self):
            raise RuntimeError("commit failed")

        def rollback(self):
            calls.append("rollback")
            raise RuntimeError("rollback failed too")

    monkeypatch.setattr(swap, "reapply_if_selected", lambda *a: ["logo"])
    with caplog.at_level("WARNING"):
        assert swap.reapply_after_build(Db(), redesign, uuid.uuid4(), "pro") == []
    assert calls == ["rollback"]
    assert any(getattr(r, "event", None) == "brand_swap.reapply_failed" for r in caplog.records)
