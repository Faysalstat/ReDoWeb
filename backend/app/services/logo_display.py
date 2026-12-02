"""Logo display decisions for an applied AI logo (Phase 2 T10.7, PRD-phase2
FR-P2-67): "Show name in logo" smart default and the Auto light/dark
theme. Pure and deterministic: reads the tier's index.html (and its linked
local CSS), never calls a model, never writes.

Smart default for `logo_show_name` (null on the selection row):
- the logo element is the header logo: a redesign's <img> whose src is the
  original logo file (or the applied brand-logo.*), a new site's
  data-rdw="logo" element; one inside <header>/<nav> wins, else the first;
- a text wordmark (new site, no <img>) -> on: the lockup replaces it;
- an <img> -> off when brand-name text sits beside it: any text node in its
  <a>, in up to 3 wrappers above it (stopping at header/nav/footer/body),
  or in up to 2 siblings either side (nav/ul skipped) that equals the
  site name, contains it with at most 3 extra words, or is >= 85% similar
  (difflib). With no site name known, any short text (<= 4 words) beside
  it counts. Otherwise on;
- no logo <img> found on a redesign -> off (conservative: no duplicate).

Auto theme: walk the logo element and its ancestors up to <html>; the first
one whose background can be worked out decides: inline style, then
Tailwind/Bootstrap classes (bg-black/-white, bg-{colour}-{shade}: >= 600
dark, <= 300 light, bg-[#hex], bg-dark/-light, navbar-dark/-light), then
the last matching CSS rule from <style> blocks and linked local .css files
(simple selectors: tag, #id, .class, descendant parts; pseudo/attribute
selectors ignored). A colour is dark when its WCAG relative luminance is
below 0.179 (white text contrasts better). Nothing found -> light.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

THEMES = ("light", "dark")
_STOP = {"header", "nav", "footer", "body", "html", "[document]"}
_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_BG_RE = re.compile(r"background(?:-color)?\s*:\s*([^;]+)", re.I)
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|\b(?:black|white)\b", re.I)
_TW_RE = re.compile(r"^bg-(?:([a-z]+)-(\d{2,3})|\[(#[0-9a-fA-F]{3,8})\])$")
_COMPOUND_RE = re.compile(r"^([a-zA-Z][\w-]*|\*)?((?:[.#][\w-]+)*)$")
_CLASS_THEMES = {"bg-black": "dark", "bg-dark": "dark", "navbar-dark": "dark",
                 "bg-white": "light", "bg-light": "light", "navbar-light": "light"}
_MAX_CSS_BYTES = 512 * 1024


@dataclass(frozen=True)
class LogoContext:
    show_name_default: bool
    theme: str  # the Auto result: "light" | "dark"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def parse_color(value: str) -> tuple[int, int, int] | None:
    m = _COLOR_RE.search(value or "")
    if not m:
        return None
    token = m.group(0).lower()
    if token in ("black", "white"):
        return (0, 0, 0) if token == "black" else (255, 255, 255)
    if token.startswith("#"):
        h = token[1:]
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) not in (6, 8) or (len(h) == 8 and int(h[6:8], 16) < 128):
            return None
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    parts = re.findall(r"[\d.]+%?", token)
    try:
        rgb = tuple(min(255, round(float(p[:-1]) * 2.55 if p.endswith("%") else float(p))) for p in parts[:3])
        if len(rgb) < 3 or (len(parts) > 3 and float(parts[3].rstrip("%")) / (100 if parts[3].endswith("%") else 1) < 0.5):
            return None
    except ValueError:
        return None
    return rgb


def is_dark(rgb: tuple[int, int, int]) -> bool:
    def channel(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b < 0.179


def _class_theme(classes: list[str]) -> str | None:
    for cls in classes:
        if ":" in cls:  # md:, hover:, dark: variants say nothing about the default look
            continue
        cls = cls.split("/")[0]
        if cls in _CLASS_THEMES:
            return _CLASS_THEMES[cls]
        m = _TW_RE.match(cls)
        if m and m.group(3):
            rgb = parse_color(m.group(3))
            if rgb:
                return "dark" if is_dark(rgb) else "light"
        elif m and m.group(1) not in ("opacity", "gradient", "clip", "origin", "blend"):
            shade = int(m.group(2))
            if shade >= 600:
                return "dark"
            if shade <= 300:
                return "light"
    return None


def _compound_matches(el: Tag, compound: str) -> bool:
    m = _COMPOUND_RE.match(compound)
    if not m or not compound:
        return False
    tag, rest = m.group(1), m.group(2)
    if tag and tag != "*" and tag.lower() != el.name:
        return False
    classes = set(el.get("class") or [])
    for kind, name in re.findall(r"([.#])([\w-]+)", rest):
        if (kind == "." and name not in classes) or (kind == "#" and el.get("id") != name):
            return False
    return True


def _selector_matches(el: Tag, selector: str) -> bool:
    selector = selector.strip()
    if selector == ":root":
        return el.name == "html"
    if not selector or ":" in selector or "[" in selector:
        return False
    parts = [p for p in re.split(r"\s*[>+~]\s*|\s+", selector) if p]
    if not parts or not _compound_matches(el, parts[-1]):
        return False
    node = el
    for compound in reversed(parts[:-1]):
        node = next((a for a in node.parents if isinstance(a, Tag) and _compound_matches(a, compound)), None)
        if node is None:
            return False
    return True


def _css_rules(css: str) -> list[tuple[list[str], str]]:
    rules = []
    for selectors, body in _RULE_RE.findall(_COMMENT_RE.sub("", css)):
        colors = [parse_color(v) for v in _BG_RE.findall(body) if "var(" not in v]
        colors = [c for c in colors if c]
        if colors:
            rules.append(([s for s in selectors.split(",") if s.strip()], "dark" if is_dark(colors[-1]) else "light"))
    return rules


def _local_css(soup: BeautifulSoup, site_dir: Path | None) -> str:
    """<style> blocks + linked .css files inside site_dir (never remote)."""
    texts = [s.get_text() for s in soup.find_all("style")]
    if site_dir is not None:
        base = site_dir.resolve()
        for link in soup.find_all("link", href=True):
            rel = " ".join(link.get("rel") or []).lower()
            href = link["href"].split("?")[0].split("#")[0]
            if "stylesheet" not in rel or re.match(r"^[a-z][a-z0-9+.-]*:|^//", href, re.I):
                continue
            path = (base / href.lstrip("/")).resolve()
            if path.is_relative_to(base) and path.suffix.lower() == ".css" and path.is_file():
                if path.stat().st_size <= _MAX_CSS_BYTES:
                    texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(texts)


def element_theme(el: Tag | None, rules: list[tuple[list[str], str]]) -> str:
    """Auto theme for one element (see the module docstring)."""
    node = el
    while isinstance(node, Tag) and node.name != "[document]":
        inline = [parse_color(v) for v in _BG_RE.findall(node.get("style") or "") if "var(" not in v]
        inline = [c for c in inline if c]
        if inline:
            return "dark" if is_dark(inline[-1]) else "light"
        found = _class_theme(list(node.get("class") or []))
        if found:
            return found
        matched = [theme for selectors, theme in rules if any(_selector_matches(node, s) for s in selectors)]
        if matched:
            return matched[-1]
        node = node.parent
    return "light"


def _in_header(el: Tag) -> bool:
    return any(p.name in ("header", "nav") for p in el.parents if isinstance(p, Tag))


def _name_in(text: str, names: list[str]) -> bool:
    t = _norm(text)
    if not t:
        return False
    if not names:
        return len(t.split()) <= 4
    for name in names:
        if t == name or difflib.SequenceMatcher(None, t, name).ratio() >= 0.85:
            return True
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", t) and len(t.split()) <= len(name.split()) + 3:
            return True
    return False


def has_name_beside(img: Tag, names: list[str]) -> bool:
    """True when brand-name text sits next to the logo <img> (see docstring)."""
    names = [n for n in (_norm(x) for x in names) if n]
    anchor = img.find_parent("a")
    node = anchor if anchor is not None and anchor.name not in _STOP else img
    places: list = [anchor] if anchor is not None else []
    wrapper = node
    for _ in range(3):
        wrapper = wrapper.parent
        if not isinstance(wrapper, Tag) or wrapper.name in _STOP:
            break
        places.append(wrapper)
    for direction in ("previous_siblings", "next_siblings"):
        count = 0
        for sib in getattr(node, direction):
            if isinstance(sib, Tag) and sib.name in ("nav", "ul", "ol", "script", "style"):
                continue
            if isinstance(sib, (Tag, NavigableString)):
                places.append(sib)
                count += isinstance(sib, Tag)
            if count >= 2:
                break
    for place in places:
        strings = [place] if isinstance(place, NavigableString) else place.find_all(string=True)
        if any(_name_in(str(s), names) for s in strings if s.parent is None or s.parent.name not in ("script", "style")):
            return True
    return False


def _pick(elements: list[Tag]) -> Tag | None:
    return next((e for e in elements if _in_header(e)), elements[0] if elements else None)


def soup_and_rules(html: str, site_dir: Path | None) -> tuple[BeautifulSoup, list]:
    soup = BeautifulSoup(html, "html.parser")
    return soup, _css_rules(_local_css(soup, site_dir))


def logo_elements(soup: BeautifulSoup, *, new_site: bool, logo_names: set[str]) -> list[Tag]:
    """The page's logo elements in document order: data-rdw="logo" ones on a
    new site, <img> tags whose src file is one of logo_names on a redesign."""
    if new_site:
        return soup.find_all(attrs={"data-rdw": "logo"})
    found = []
    for img in soup.find_all("img", src=True):
        if Path(img["src"].split("?")[0].split("#")[0]).name in logo_names:
            found.append(img)
    return found


def analyse(html: str, site_dir: Path | None, *, new_site: bool, logo_names: set[str], site_name: str) -> LogoContext:
    """Smart show-name default and Auto theme for one page (index.html)."""
    soup, rules = soup_and_rules(html, site_dir)
    elements = logo_elements(soup, new_site=new_site, logo_names=logo_names)
    if new_site:
        elements = [e for e in elements if "brand-logo-dark." not in (e.get("src") or "")] or elements
    el = _pick(elements)
    if el is None:
        show = new_site
        el = soup.find("header") or soup.find("nav")
    elif el.name != "img":
        show = True  # a text wordmark: the lockup replaces it
    else:
        show = not has_name_beside(el, [site_name] if site_name else [])
    return LogoContext(show_name_default=show, theme=element_theme(el, rules))
