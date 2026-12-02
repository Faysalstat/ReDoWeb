"""Phase 2 T10.7: logo display (PRD-phase2 FR-P2-57/58/67). The pure
heuristics in services/logo_display.py (show-name smart default, Auto
light/dark) and brand_swap_service applying the right kit file: lockup vs
symbol, light vs dark, the new-site wordmark replaced once, and Original
byte-identical. No AI or HTTP calls."""

import json
import uuid
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.models import BrandImageSelection
from app.services import brand_swap_service as swap
from app.services import logo_display

LOGO = "ab12cd34_logo.png"


def _img(size, color=(200, 30, 30, 255)) -> bytes:
    out = BytesIO()
    Image.new("RGBA", size, color).save(out, "PNG")
    return out.getvalue()


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def _snapshot(root: Path) -> dict[str, bytes]:
    base = root / "generated"
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}


def _kit(root: Path) -> tuple[Path, dict]:
    """A candidate with the T10.4 kit: symbol 80x80, lockups 240x80."""
    base = root / "brand_candidates" / "pro" / "1"
    files = {"c1.png": _img((80, 80)), "c1-lockup-light.png": _img((240, 80), (0, 0, 0, 255)),
             "c1-lockup-dark.png": _img((240, 80), (255, 255, 255, 255)), "c1.svg": b"<svg/>"}
    for name, data in files.items():
        _write(base / name, data)
    rel = "brand_candidates/pro/1"
    variants = {"symbol_png": f"{rel}/c1.png", "symbol_svg": f"{rel}/c1.svg",
                "lockup_light_png": f"{rel}/c1-lockup-light.png", "lockup_dark_png": f"{rel}/c1-lockup-dark.png"}
    return base / "c1.png", variants


def _sel(show=None, theme=None) -> BrandImageSelection:
    return BrandImageSelection(project_id=uuid.uuid4(), tier="pro", role="logo", version=0,
                               logo_show_name=show, logo_theme=theme)


def _analyse(html, *, new_site=False, site_name="Acme Plumbing", site_dir=None):
    return logo_display.analyse(html, site_dir, new_site=new_site, logo_names={LOGO}, site_name=site_name)


# --- smart default ----------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        f'<header><a href="/"><img src="images/{LOGO}"><span>Acme Plumbing</span></a><nav>Home</nav></header>',
        f'<header><div class="brand"><img src="images/{LOGO}"><strong>ACME plumbing</strong></div></header>',
        f'<header><img src="images/{LOGO}"> <span class="name">Acme Plumbing Co.</span></header>',
        f'<header><a href="/"><img src="images/{LOGO}"></a><h1>Acme Plumbng</h1></header>',  # near-miss spelling
    ],
)
def test_redesign_with_the_name_beside_the_logo_defaults_off(header):
    assert _analyse(f"<html><body>{header}</body></html>").show_name_default is False


@pytest.mark.parametrize(
    "header",
    [
        f'<header><a href="/"><img src="images/{LOGO}" alt="Acme Plumbing"></a><nav>Home About</nav></header>',
        f'<header><img src="images/{LOGO}"><nav><a>About Acme Plumbing</a></nav></header>',  # nav skipped
        f'<header><img src="images/{LOGO}"><p>Call us today for a free quote on any job</p></header>',
    ],
)
def test_redesign_with_a_logo_only_defaults_on(header):
    assert _analyse(f"<html><body>{header}</body></html>").show_name_default is True


def test_redesign_without_a_findable_logo_defaults_off_and_new_site_wordmark_on():
    assert _analyse('<header><img src="images/other.png"> Acme Plumbing</header>').show_name_default is False
    wordmark = '<header><a data-rdw="logo" href="index.html">Acme Plumbing</a></header>'
    assert _analyse(wordmark, new_site=True).show_name_default is True


def test_no_site_name_counts_any_short_text_beside_the_logo():
    html = f'<header><a href="/"><img src="images/{LOGO}"><span>Bob\'s Pipes</span></a></header>'
    assert _analyse(html, site_name="").show_name_default is False


# --- auto theme -------------------------------------------------------------


@pytest.mark.parametrize(
    "header, theme",
    [
        ('<header class="bg-gray-900 text-white">', "dark"),
        ('<header class="sticky md:bg-white bg-slate-900/90">', "dark"),
        ('<header class="bg-[#0b1020]">', "dark"),
        ('<header class="navbar navbar-dark">', "dark"),
        ('<header style="background-color: rgb(12, 12, 40)">', "dark"),
        ('<header class="bg-white shadow">', "light"),
        ('<header class="bg-blue-100">', "light"),
        ("<header>", "light"),  # nothing known -> light
    ],
)
def test_auto_theme_from_the_header(header, theme):
    html = f'<html><body>{header}<a href="/"><img src="images/{LOGO}"></a></header></body></html>'
    assert _analyse(html).theme == theme


def test_auto_theme_from_style_blocks_and_linked_local_css(tmp_path):
    _write(tmp_path / "style.css", "/* x */ .site-header .inner { color: red }\nheader.top { background: #111 url(x.png) }")
    html = (
        '<html><head><link rel="stylesheet" href="style.css"><link rel="stylesheet" href="https://cdn.x/y.css">'
        "<style>body{background:#fff}</style></head><body>"
        f'<header class="top"><a href="/"><img src="images/{LOGO}"></a></header></body></html>'
    )
    assert _analyse(html, site_dir=tmp_path).theme == "dark"
    # A descendant rule for another ancestor does not match.
    html2 = html.replace('class="top"', 'class="other"').replace("<body>", '<body><div class="x">', 1)
    assert _analyse(html2, site_dir=tmp_path).theme == "light"
    # A stylesheet outside the site folder is never read.
    _write(tmp_path.parent / "evil.css", "header { background: #000 }")
    html3 = html.replace("style.css", "../evil.css").replace('class="top"', "")
    assert _analyse(html3, site_dir=tmp_path).theme == "light"


def test_parse_color_and_darkness():
    assert logo_display.parse_color("#000") == (0, 0, 0)
    assert logo_display.parse_color("rgba(0,0,0,0.2)") is None  # mostly transparent
    assert logo_display.parse_color("#00000010") is None
    assert logo_display.parse_color("url(a.png)") is None
    assert logo_display.is_dark((30, 41, 59)) and not logo_display.is_dark((241, 245, 249))


# --- swap: new site ---------------------------------------------------------

NEW_INDEX = (
    '<html><head></head><body><header class="bg-white"><a href="index.html" class="brand" data-rdw="logo">'
    'Acme &amp; Sons</a><nav><a href="about.html">About</a></nav></header><main>Hi</main>'
    '<footer class="bg-gray-900"><span class="f" data-rdw="logo">Acme &amp; Sons</span></footer></body></html>'
)


@pytest.fixture
def new_site(tmp_path):
    root = tmp_path / "projects" / str(uuid.uuid4())
    _write(root / "metadata.json", json.dumps({"kind": "new"}))
    _write(root / "blueprint" / "blueprint.json", json.dumps({"meta": {"site_name": "Acme & Sons"}}))
    for sub in ("", "full/"):
        _write(root / "generated" / "pro" / sub / "index.html", NEW_INDEX)
    return root


def test_new_site_lockup_replaces_the_wordmark_once_and_original_is_exact(new_site):
    root = new_site
    before = _snapshot(root)
    symbol, variants = _kit(root)
    sel = _sel()

    swap.apply_selection(root, sel, symbol, variants)

    for sub in ("", "full/"):
        base = root / "generated" / "pro" / sub
        html = (base / "index.html").read_text()
        # The name only lives in alt now: no duplicate visible name.
        assert html.count("Acme &amp; Sons") == 2 and html.count('alt="Acme &amp; Sons"') == 2
        assert ('<a href="index.html" class="brand" data-rdw="logo"><img src="images/brand-logo.png" '
                'alt="Acme &amp; Sons" width="120" height="40"') in html
        # The dark footer wordmark gets the dark lockup.
        assert '<span class="f" data-rdw="logo"><img src="images/brand-logo-dark.png" alt="Acme &amp; Sons"' in html
        assert (base / "images" / "brand-logo.png").read_bytes() == (symbol.parent / "c1-lockup-light.png").read_bytes()
        assert (base / "images" / "brand-logo-dark.png").read_bytes() == (symbol.parent / "c1-lockup-dark.png").read_bytes()
        assert not (base / "images" / "brand-logo-light.png").exists()
        assert not list(base.rglob("*.svg"))  # PNG only on the site

    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_new_site_name_off_inserts_the_symbol_beside_the_wordmark(new_site):
    root = new_site
    before = _snapshot(root)
    symbol, variants = _kit(root)
    sel = _sel(show=False)
    swap.apply_selection(root, sel, symbol, variants)
    html = (root / "generated" / "pro" / "index.html").read_text()
    assert 'data-rdw="logo"><img src="images/brand-logo.png" alt="" width="40" height="40"' in html
    assert 'data-rdw-swap="logo">Acme &amp; Sons</a>' in html
    assert (root / "generated" / "pro" / "images" / "brand-logo.png").read_bytes() == symbol.read_bytes()
    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_new_site_explicit_dark_theme_applies_to_every_wordmark(new_site):
    root = new_site
    symbol, variants = _kit(root)
    swap.apply_selection(root, _sel(theme="dark"), symbol, variants)
    html = (root / "generated" / "pro" / "index.html").read_text()
    assert html.count('src="images/brand-logo.png"') == 2 and "brand-logo-dark.png" not in html
    base = root / "generated" / "pro" / "images"
    assert (base / "brand-logo.png").read_bytes() == (symbol.parent / "c1-lockup-dark.png").read_bytes()


def test_new_site_dark_header_light_footer_uses_the_light_stable_name(new_site):
    root = new_site
    page = NEW_INDEX.replace('class="bg-white"', 'class="bg-black"').replace('class="bg-gray-900"', 'class="bg-white"')
    _write(root / "generated" / "pro" / "index.html", page)
    before = _snapshot(root)
    symbol, variants = _kit(root)
    sel = _sel()
    swap.apply_selection(root, sel, symbol, variants)
    html = (root / "generated" / "pro" / "index.html").read_text()
    assert 'data-rdw="logo"><img src="images/brand-logo.png"' in html
    assert '<span class="f" data-rdw="logo"><img src="images/brand-logo-light.png"' in html
    base = root / "generated" / "pro" / "images"
    assert (base / "brand-logo.png").read_bytes() == (symbol.parent / "c1-lockup-dark.png").read_bytes()
    assert (base / "brand-logo-light.png").read_bytes() == (symbol.parent / "c1-lockup-light.png").read_bytes()
    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_identical_header_and_footer_wordmarks_each_get_their_own_theme(new_site):
    """T10.7b: byte-identical wordmarks on different backgrounds are applied
    by position, so the dark footer gets the dark lockup; Original exact."""
    root = new_site
    mark = '<span class="brand" data-rdw="logo">Acme &amp; Sons</span>'
    page = (f'<html><head></head><body><header class="bg-white">{mark}<nav>x</nav></header><main>Hi</main>'
            f'<footer class="bg-gray-900">{mark}</footer><aside>{mark}</aside></body></html>')
    _write(root / "generated" / "pro" / "index.html", page)
    before = _snapshot(root)
    symbol, variants = _kit(root)
    sel = _sel()
    swap.apply_selection(root, sel, symbol, variants)
    html = (root / "generated" / "pro" / "index.html").read_text()
    light = '<span class="brand" data-rdw="logo"><img src="images/brand-logo.png" alt="Acme &amp; Sons"'
    dark = '<span class="brand" data-rdw="logo"><img src="images/brand-logo-dark.png" alt="Acme &amp; Sons"'
    header, rest = html.split("</header>")
    footer, aside = rest.split("</footer>")
    assert light in header and dark in footer and light in aside
    assert html.count('data-rdw-swap="logo-name"') == 3 and "Acme &amp; Sons</span>" not in html
    swap.restore_original(root, sel)
    assert _snapshot(root) == before
    # Again after a switch back and forth (the journal holds both edits).
    swap.apply_selection(root, sel, symbol, variants)
    swap.apply_selection(root, sel, symbol, variants)
    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_reserialised_copy_gets_the_wordmark_text_back(new_site):
    root = new_site
    symbol, variants = _kit(root)
    sel = _sel()
    swap.apply_selection(root, sel, symbol, variants)
    seo = root / "generated" / "pro" / "seo"
    html = (root / "generated" / "pro" / "index.html").read_text()
    # An SEO pass re-serialises the page: the journal strings no longer match.
    _write(seo / "index.html", html.replace('" data-rdw-swap', '"  data-rdw-swap').replace("<main>", "<main >"))
    swap.restore_original(root, sel)
    restored = (seo / "index.html").read_text()
    assert "data-rdw-swap" not in restored
    assert 'data-rdw="logo">Acme &amp; Sons</a>' in restored


def test_variant_paths_outside_the_candidate_folder_are_ignored(new_site):
    root = new_site
    symbol, variants = _kit(root)
    _write(root / "outside.png", _img((240, 80)))
    bad = dict(variants, lockup_light_png="outside.png")
    swap.apply_selection(root, _sel(), symbol, bad)
    # No usable lockup pair: the symbol is applied exactly as before.
    assert (root / "generated" / "pro" / "images" / "brand-logo.png").read_bytes() == symbol.read_bytes()
    svg_as_png = dict(variants, lockup_dark_png=variants["symbol_svg"])
    swap.apply_selection(root, _sel(), symbol, svg_as_png)
    assert (root / "generated" / "pro" / "images" / "brand-logo.png").read_bytes() == symbol.read_bytes()


# --- swap: redesign ---------------------------------------------------------


def _redesign(tmp_path, header_class: str, beside: str = "") -> Path:
    root = tmp_path / "projects" / str(uuid.uuid4())
    _write(root / "metadata.json", "{}")
    _write(root / "blueprint" / "blueprint.json",
           json.dumps({"meta": {"logo": f"snapshot/assets/{LOGO}", "site_name": "Acme Plumbing"}}))
    base = root / "generated" / "pro"
    _write(base / "index.html", (
        f'<html><body><header class="{header_class}"><a href="/"><img src="images/{LOGO}" alt="Acme" '
        f'width="120" height="40"></a>{beside}<nav>Home</nav></header></body></html>'
    ))
    _write(base / "images" / LOGO, _img((300, 100)))
    return root


def test_redesign_logo_only_on_a_dark_header_gets_the_dark_lockup(tmp_path):
    root = _redesign(tmp_path, "bg-zinc-900")
    before = _snapshot(root)
    symbol, variants = _kit(root)
    ctx = swap.logo_context(root, "pro")
    assert ctx.show_name_default is True and ctx.theme == "dark"
    sel = _sel()
    swap.apply_selection(root, sel, symbol, variants)
    base = root / "generated" / "pro"
    assert (base / "images" / "brand-logo.png").read_bytes() == (symbol.parent / "c1-lockup-dark.png").read_bytes()
    assert '<img src="images/brand-logo.png" alt="Acme" width="120" height="40">' in (base / "index.html").read_text()
    # The context still reads the same after the swap (applied brand-logo.* is found).
    assert swap.logo_context(root, "pro", sel) == ctx
    swap.restore_original(root, sel)
    assert _snapshot(root) == before


def test_redesign_with_the_name_beside_keeps_the_symbol_unless_forced(tmp_path):
    root = _redesign(tmp_path, "bg-white", "<span>Acme Plumbing</span>")
    symbol, variants = _kit(root)
    assert swap.logo_context(root, "pro").show_name_default is False
    sel = _sel()
    swap.apply_selection(root, sel, symbol, variants)
    images = root / "generated" / "pro" / "images"
    assert (images / "brand-logo.png").read_bytes() == symbol.read_bytes()
    sel.logo_show_name = True
    swap.apply_selection(root, sel, symbol, variants)
    assert (images / "brand-logo.png").read_bytes() == (symbol.parent / "c1-lockup-light.png").read_bytes()
    assert sel.version == 2
