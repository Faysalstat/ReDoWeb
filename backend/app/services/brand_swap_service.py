"""Switch a purchased tier's logo / hero image (Phase 2 R2, FR-P2-49/50;
docs/phase2-implementation-plan.md "M3 (R2)" -> "Swap"). No AI calls.

Output dirs of a tier: generated/{tier}/ ("preview") plus its full/ and seo/
copies when they exist. The applied image always lives at
images/brand-{role}.{ext} (the dark logo variant at images/brand-logo-dark.png).

Finding the references:
- redesign: the filename `_copy_images` gave the original image, i.e. the
  basename of blueprint.json `meta.logo` / the home hero's `background_image`;
- new site (metadata kind == "new"): the uploaded brand_assets/ files, plus
  the data-rdw anchors (site_generator's contract): a logo wordmark gets an
  <img> inserted (the name text stays next to it), a logo <img> whose src
  holds "brand-logo-dark." gets the dark variant, a gradient hero <section>
  gets a background via an injected <style>.

Logo kit (T10.7, FR-P2-57/58/67): a candidate whose record lists PNG
lockups under `variants` shows the lockup when "Show name in logo" is on
(the row's logo_show_name; null = logo_display's smart default), in the
row's logo_theme (auto = from the header background). On a new site the
lockup then replaces each text wordmark's content (one whole-element edit,
data-rdw-swap="logo-name"), so the name appears once, in alt. Name off or
no lockups: the symbol, as before.

Every change is an exact string replacement (a whole start tag, a CSS url()
token, or "</head>") recorded as [old, new] in a journal at
brand_swap/{tier}/{role}.json. Original replays the journal backwards, so it
restores HTML/CSS byte-identically, and logo and hero undo independently.
An image file overwritten at the stable name (e.g. an uploaded
brand-logo.png) is copied first to brand_swap/{tier}/backup/{dir}/.
brand_swap/ is outside every output dir, so it is never zipped, and the
token-checked preview route refuses it and brand_candidates/
(preview_service.PREVIEW_DENIED_DIRS); candidates are served only by the
owner-checked brand-images route.

A copy made after an apply (full/ or seo/ built from a swapped preview) is
"seeded": any recorded `new` string found in it is journaled for it too.
Strings an SEO pass re-serialised fall back to a reference rewrite back to
original_ref and removal of the data-rdw-swap marked insertions.

width/height of a swapped <img>: when both are set, the height (the
rendered size the design chose) is kept and the width follows the new
image's real aspect ratio (Pillow); with one or neither nothing changes,
because the browser then keeps the aspect ratio itself. The re-serialised
fallback resets them the same way from the original file's real size.

Locking: every caller of apply_selection / restore_original /
reapply_if_selected must hold tier_lock(db, project_id, tier) for the whole
call and commit (or roll back) right after, which releases it. It is a
Postgres transaction-level advisory lock, so it serialises the API (T3.11
swap route) and the queue worker (full-site / SEO re-apply hook) on the same
(project, tier) without touching the Project row lock that purchase,
full-site/SEO start and image_credit_service.start_run/settle_run take
(project row, then wallet). Take tier_lock before any brand_image_selections
or image_batches row lock in the same transaction (no selection/batch row
lock taken before it), and never wait for it while holding the project or
wallet row lock; then no lock-order cycle with those paths exists. Don't
hold it across an AI call.
"""

import hashlib
import html as html_lib
import json
import logging
import re
import shutil
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from sqlalchemy import text

from ..ai import image_postprocess
from ..ai.site_generator import DARK_LOGO_ROLE, RDW_ATTR, RDW_HERO, RDW_LOGO, rdw_section_anchor
from . import brand_assets_service, logo_display
from .download_service import NESTED_OUTPUT_DIRS
from .new_site_zip import KIT_ZIP_NAMES, is_new_site

logger = logging.getLogger(__name__)

SWAP_ROLES = ("logo", "hero")
SWAP_DIR = "brand_swap"
CANDIDATES_DIR = "brand_candidates"
DARK_STABLE = "brand-logo-dark.png"
LIGHT_STABLE = "brand-logo-light.png"  # T10.7: a light-background wordmark lockup under a dark header
_IMAGE_EXTS = {".png": "png", ".jpg": "jpg", ".jpeg": "jpg", ".webp": "webp"}
_TIER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_START_TAG_RE = re.compile(
    r"<[A-Za-z][A-Za-z0-9-]*(?:\s+[^\s\"'>/=]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'>]+))?)*\s*/?>"
)
_STYLE_BLOCK_RE = re.compile(r"(<style\b[^>]*>)(.*?)(</style\s*>)", re.I | re.S)
_URL_RE = re.compile(r"url\(\s*(['\"]?)([^'\")]+)\1\s*\)", re.I)
_DIM_RE = re.compile(r"(?<=\s)(width|height)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
_SWAP_MARK = "data-rdw-swap"
_STABLE_NAME_RE = re.compile(r"^brand-(logo|logo-dark|logo-light|hero)\.(png|jpg|webp)$")
_LOCKUP_MARK = "logo-name"


class BrandSwapError(ValueError):
    """The swap can't run (bad tier/role/candidate or a path outside the project)."""


TIER_LOCK_NAMESPACE = 0x52445753  # "RDWS": the classid of the two-key advisory lock


def tier_lock_key(project_id, tier: str) -> tuple[int, int]:
    """(namespace, signed 32-bit hash of "project_id:tier") for the two-key
    pg_advisory_xact_lock, a key space apart from single-key locks."""
    digest = hashlib.sha256(f"{project_id}:{tier}".encode("utf-8")).digest()
    return TIER_LOCK_NAMESPACE, int.from_bytes(digest[:4], "big", signed=True)


def tier_lock(db, project_id, tier: str) -> None:
    """Blocks until this transaction holds the brand-swap lock of
    (project, tier); released at commit/rollback. A no-op off Postgres
    (SQLite unit tests have one connection anyway)."""
    if db.get_bind().dialect.name != "postgresql":
        return
    namespace, key = tier_lock_key(project_id, tier)
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, :key)"), {"ns": namespace, "key": key})


def _inside(base: Path, path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(base.resolve()):
        raise BrandSwapError("Path is outside the project folder.")
    return resolved


def output_dirs(project_root: Path, tier: str) -> list[tuple[str, Path]]:
    if not _TIER_RE.match(tier or ""):
        raise BrandSwapError("Invalid tier.")
    base = _inside(project_root, project_root / "generated" / tier)
    dirs = [("preview", base)] if base.is_dir() else []
    return dirs + [(n, _inside(project_root, base / n)) for n in NESTED_OUTPUT_DIRS if (base / n).is_dir()]


def resolve_candidate_path(project_root: Path, batch, candidate_id: str, *, tier: str, role: str) -> Path:
    """The file of one candidate of an image_batches row. The path comes from
    the row (relative to the project root), never from the client, and must
    stay inside brand_candidates/{tier}/."""
    if not _TIER_RE.match(tier or "") or batch is None or batch.tier != tier or batch.role != role:
        raise BrandSwapError("Candidate not found.")
    candidate = next((c for c in batch.candidates or [] if c.get("id") == candidate_id), None)
    if candidate is None or candidate.get("passed") is False or not candidate.get("path"):
        raise BrandSwapError("Candidate not found.")
    path = _inside(project_root / CANDIDATES_DIR / tier, project_root / candidate["path"])
    if path.suffix.lower() not in _IMAGE_EXTS or not path.is_file():
        raise BrandSwapError("Candidate not found.")
    return path


def candidate_variants(batch, candidate_id: str | None) -> dict:
    """The candidate record's additive kit `variants` (T10.4), {} if none."""
    candidate = next(
        (c for c in (getattr(batch, "candidates", None) or []) if isinstance(c, dict) and c.get("id") == candidate_id),
        None,
    )
    variants = candidate.get("variants") if candidate else None
    return variants if isinstance(variants, dict) else {}


def candidate_kit_files(project_root: Path, tier: str, variants: dict | None) -> dict[str, Path]:
    """The candidate's kit files for the ZIP (T10.7b): known keys only
    (new_site_zip.KIT_ZIP_NAMES), each path from the row resolved inside
    brand_candidates/{tier}/, with the key's suffix, an existing file.
    Anything else is ignored."""
    if not variants or not _TIER_RE.match(tier or ""):
        return {}
    root = Path(project_root).resolve()
    base, out = root / CANDIDATES_DIR / tier, {}
    for key in KIT_ZIP_NAMES:
        rel = variants.get(key)
        try:
            path = _inside(base, root / rel) if isinstance(rel, str) and rel else None
        except BrandSwapError:
            path = None
        if path is not None and path.suffix.lower() == "." + key.rsplit("_", 1)[1] and path.is_file():
            out[key] = path
    return out


def _lockup_files(root: Path, tier: str, variants: dict | None) -> dict[str, bytes] | None:
    """{"light": png, "dark": png} of the candidate's lockups, or None when
    either is missing. Each path comes from the row and must resolve inside
    brand_candidates/{tier}/ and be a PNG (SVG never goes on the site)."""
    if not variants or not _TIER_RE.match(tier or ""):
        return None
    base, out = root / CANDIDATES_DIR / tier, {}
    for theme in logo_display.THEMES:
        rel = variants.get(f"lockup_{theme}_png")
        try:
            path = _inside(base, root / rel) if isinstance(rel, str) and rel else None
        except BrandSwapError:
            path = None
        if path is None or path.suffix.lower() != ".png" or not path.is_file():
            return None
        out[theme] = path.read_bytes()
    return out


def logo_context(project_root: Path, tier: str, selection=None) -> logo_display.LogoContext:
    """Smart show-name default and Auto theme of the tier's header logo, read
    from the preview's index.html (logo_display). Read-only, no lock."""
    root = Path(project_root).resolve()
    dirs = output_dirs(root, tier)
    new_site = is_new_site(root)
    probe = selection if selection is not None else SimpleNamespace(details=None, original_ref=None)
    orig = _originals(root, "logo", new_site, probe, dirs)[0] if dirs else None
    return _context(root, dirs, new_site, orig)


def _context(root: Path, dirs, new_site: bool, orig: str | None) -> logo_display.LogoContext:
    if not dirs or not (dirs[0][1] / "index.html").is_file():
        return logo_display.LogoContext(show_name_default=new_site, theme="light")
    names = {n for n in (orig, *(f"brand-logo.{e}" for e in set(_IMAGE_EXTS.values()))) if n}
    site_name = (_blueprint(root).get("meta") or {}).get("site_name")
    return logo_display.analyse(
        _read(dirs[0][1] / "index.html"), dirs[0][1], new_site=new_site, logo_names=names,
        site_name=site_name if isinstance(site_name, str) else "",
    )


def resolve_display(selection, context: logo_display.LogoContext) -> tuple[bool, str]:
    """(show name, theme) the apply uses: the row's prefs, null/auto -> context."""
    show = selection.logo_show_name if getattr(selection, "logo_show_name", None) is not None else context.show_name_default
    theme = getattr(selection, "logo_theme", None)
    return bool(show), theme if theme in logo_display.THEMES else context.theme


# --- text edits -----------------------------------------------------------


def _ref_re(name: str) -> re.Pattern:
    return re.compile(r"(?<![\w.-])images/" + re.escape(name) + r"(?![\w.-])")


def _sub_refs(text: str, mapping: dict[str, str]) -> tuple[str, set[str]]:
    """Rewrites images/{old} references; returns the target names hit."""
    hits = set()
    for old, new in mapping.items():
        text, n = _ref_re(old).subn(f"images/{new}", text)
        if n:
            hits.add(new)
    return text, hits


def _src_name(tag: str) -> str | None:
    m = re.search(r"\ssrc\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", tag, re.I)
    return Path(m.group(1).strip("\"'").split("?")[0]).name if m else None


def _set_dims(tag: str, size: tuple[int, int]) -> str:
    dims = {m.group(1).lower(): m.group(2).strip("\"'") for m in _DIM_RE.finditer(tag)}
    if not (dims.get("width", "").isdigit() and dims.get("height", "").isdigit()):
        return tag
    w, h = size
    new = {"width": str(max(1, round(int(dims["height"]) * w / h))), "height": dims["height"]}
    return _DIM_RE.sub(lambda m: f'{m.group(1)}="{new[m.group(1).lower()]}"', tag)


def _has_rdw(tag: str, value: str) -> bool:
    return re.search(rf"\s{RDW_ATTR}\s*=\s*([\"']?){re.escape(value)}\1(?=[\s/>])", tag) is not None


def _tag_name(tag: str) -> str:
    return re.match(r"<([A-Za-z0-9-]+)", tag).group(1).lower()


def _plan_text(
    text: str, is_css: bool, mapping: dict[str, str], sizes: dict[str, tuple[int, int]]
) -> tuple[list[list[str]], set[str]]:
    """([old, new] replacements, names referenced) for `mapping`. An identity
    entry (same-name overwrite) is still a reference, and its <img>
    width/height still follow the new file. Units never overlap: whole start
    tags, CSS url() tokens in .css files, whole <style> blocks in HTML."""
    edits: dict[str, str] = {}
    hits: set[str] = set()

    def css_refs(css: str) -> str:
        def one(m: re.Match) -> str:
            new, found = _sub_refs(m.group(0), mapping)
            hits.update(found)
            return new

        return _URL_RE.sub(one, css)

    if is_css:
        for m in _URL_RE.finditer(text):
            new = css_refs(m.group(0))
            if new != m.group(0):
                edits[m.group(0)] = new
        return [[o, n] for o, n in edits.items()], hits
    for m in _START_TAG_RE.finditer(text):
        tag = m.group(0)
        new, found = _sub_refs(tag, mapping)
        hits.update(found)
        name = _src_name(new)
        if found and _tag_name(tag) == "img" and name in found and name in sizes:
            new = _set_dims(new, sizes[name])
        if new != tag:
            edits[tag] = new
    for block in _STYLE_BLOCK_RE.finditer(text):
        new = block.group(1) + css_refs(block.group(2)) + block.group(3)
        if new != block.group(0):
            edits[block.group(0)] = new
    return [[o, n] for o, n in edits.items()], hits


def _wordmark_edits(text: str, stable: str, size: tuple[int, int]) -> list[list[str]]:
    w, h = size
    img = (
        f'<img src="images/{stable}" alt="" width="{max(1, round(40 * w / h))}" height="40" '
        f'style="height:1.5em;width:auto;vertical-align:middle;margin-right:.5em" {_SWAP_MARK}="logo">'
    )
    tags = {m.group(0) for m in _START_TAG_RE.finditer(text)}
    return [[t, t + img] for t in sorted(tags) if _has_rdw(t, RDW_LOGO) and _tag_name(t) != "img"]


def _wordmark_lockup_edits(
    text: str, site_dir: Path, stable: str, lockup: dict, sizes: dict[str, tuple[int, int]]
) -> tuple[list[tuple[int, int, str, str]], set[str]]:
    """New site, name shown (FR-P2-58): each text wordmark's content is
    replaced by the lockup <img> (the name in alt), so the name appears once.
    The whole element is one journaled edit. Auto theme picks per wordmark
    (a dark footer gets the dark lockup); an explicit theme applies to all.
    A wordmark holding a nested same-name tag or an <img> is left alone.
    Returns (start, end, old, new) per wordmark in document order, applied
    by position (_splice), so byte-identical wordmarks on different
    backgrounds each get their own theme (T10.7b)."""
    tags = [m for m in _START_TAG_RE.finditer(text) if _has_rdw(m.group(0), RDW_LOGO) and _tag_name(m.group(0)) != "img"]
    themes = [lockup["theme"]] * len(tags)
    if tags and not lockup["explicit"]:
        soup, rules = logo_display.soup_and_rules(text, site_dir)
        els = [e for e in soup.find_all(attrs={RDW_ATTR: RDW_LOGO}) if e.name != "img"]
        if len(els) == len(tags):
            themes = [logo_display.element_theme(e, rules) for e in els]
    edits: list[tuple[int, int, str, str]] = []
    used: set[str] = set()
    for m, theme in zip(tags, themes):
        name = _tag_name(m.group(0))
        close = re.compile(rf"</{name}\s*>", re.I).search(text, m.end())
        inner = text[m.end():close.start()] if close else ""
        if close is None or re.search(rf"<(?:{name}|img)\b", inner, re.I):
            continue
        src = stable if theme == lockup["theme"] else (DARK_STABLE if theme == "dark" else LIGHT_STABLE)
        alt = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", inner)).strip().replace('"', "&quot;")
        alt = alt or html_lib.escape(lockup["site_name"], quote=True)
        w, h = sizes[src]
        img = (
            f'<img src="images/{src}" alt="{alt}" width="{max(1, round(40 * w / h))}" height="40" '
            f'style="height:2.5rem;width:auto;max-width:100%;vertical-align:middle" {_SWAP_MARK}="{_LOCKUP_MARK}">'
        )
        edits.append((m.start(), close.end(), text[m.start():close.end()], m.group(0) + img + close.group(0)))
        used.add(src)
    return edits, used


def _splice(text: str, splices: list[tuple[int, int, str, str]], done: list[list[str]]) -> str:
    """Applies (start, end, old, new) edits planned on this exact `text` by
    position. Skips one nested in an earlier applied edit, one whose span
    no longer matches, and one whose new text is already present (it could
    not be undone exactly). Each applied [old, new] is journaled once: the
    undo's str.replace restores every copy of an identical pair."""
    out: list[str] = []
    pos = 0
    for start, end, old, new in sorted(splices, key=lambda s: s[0]):
        if start < pos or text[start:end] != old or new in text:
            continue
        out += [text[pos:start], new]
        pos = end
        if [old, new] not in done:
            done.append([old, new])
    return "".join(out) + text[pos:]


def _hero_style_edit(stable: str) -> str:
    return (
        f'<style {_SWAP_MARK}="hero">[{RDW_ATTR}="{RDW_HERO}"]{{background-image:linear-gradient('
        f'rgba(0,0,0,.45),rgba(0,0,0,.45)),url("images/{stable}")!important;'
        "background-size:cover!important;background-position:center!important}</style></head>"
    )


def _site_files(d: Path) -> list[Path]:
    return sorted(
        p for p in d.rglob("*")
        if p.is_file() and p.suffix.lower() in (".html", ".css")
        and not (len(p.relative_to(d).parts) > 1 and p.relative_to(d).parts[0] in NESTED_OUTPUT_DIRS)
    )


def _read(p: Path) -> str:
    return p.read_bytes().decode("utf-8", errors="surrogateescape")


def _write(p: Path, text: str) -> None:
    p.write_bytes(text.encode("utf-8", errors="surrogateescape"))


# --- journal --------------------------------------------------------------


def _swap_root(project_root: Path, tier: str) -> Path:
    return _inside(project_root, project_root / SWAP_DIR / tier)


def _journal_path(project_root: Path, tier: str, role: str) -> Path:
    return _swap_root(project_root, tier) / f"{role}.json"


def _load_journal(project_root: Path, tier: str, role: str) -> dict:
    path = _journal_path(project_root, tier, role)
    if not path.is_file():
        return {"dirs": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_journal(project_root: Path, tier: str, role: str, journal: dict) -> None:
    path = _journal_path(project_root, tier, role)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(journal, indent=1), encoding="utf-8")


def _seed(dirs: list[tuple[str, Path]], journal: dict) -> None:
    """Journals recorded `new` strings found in any dir's files (a copy built
    from an already-swapped dir), and the stable images such copies carry."""
    known = {tuple(e) for entry in journal["dirs"].values() for edits in entry["edits"].values() for e in edits}
    names = {n for entry in journal["dirs"].values() for n in entry["images"]}
    for key, d in dirs:
        entry = journal["dirs"].setdefault(key, {"edits": {}, "images": []})
        for p in _site_files(d):
            rel = p.relative_to(d).as_posix()
            text = _read(p)
            have = {tuple(e) for e in entry["edits"].get(rel, [])}
            found = [list(e) for e in known if e not in have and e[1] in text]
            if found:
                entry["edits"].setdefault(rel, []).extend(found)
        entry["images"] = sorted(set(entry["images"]) | {n for n in names if (d / "images" / n).is_file()})


_MARKED = {
    "logo": re.compile(rf"<img\b[^>]*\s{_SWAP_MARK}=[\"']?logo\b[^>]*>"),
    "hero": re.compile(rf"<style\s{_SWAP_MARK}=[\"']?hero\b.*?</style>", re.S),
}
# A wordmark lockup <img> in a re-serialised copy is turned back into its alt text.
_MARKED_NAME = re.compile(rf"<img\b[^>]*\salt=\"([^\"]*)\"[^>]*\s{_SWAP_MARK}=[\"']?{_LOCKUP_MARK}\b[^>]*>")


def _undo(
    project_root: Path, tier: str, role: str, dirs: list[tuple[str, Path]], journal: dict, reverse: dict[str, str]
) -> None:
    """Replays the journal backwards. Whatever is left (an SEO pass
    re-serialised a seeded copy) gets the `reverse` reference rewrite and
    loses this role's data-rdw-swap insertions; a clean undo leaves neither.
    Rewritten <img> width/height follow the original file's real size."""
    backup_root = _swap_root(project_root, tier) / "backup"
    for key, d in dirs:
        entry = journal["dirs"].get(key)
        if entry is None:
            continue
        sizes = _original_sizes(backup_root, key, d, set(reverse.values()))
        for p in _site_files(d):
            rel = p.relative_to(d).as_posix()
            text = original = _read(p)
            for old, new in reversed(entry["edits"].get(rel, [])):
                text = text.replace(new, old)
            for old, new in _plan_text(text, p.suffix.lower() == ".css", reverse, sizes)[0]:
                text = text.replace(old, new)
            if role == "logo":
                text = _MARKED_NAME.sub(lambda m: m.group(1), text)
            text = _MARKED[role].sub("", text)
            if text != original:
                _write(p, text)
        site_text = "".join(_read(p) for p in _site_files(d))
        for name in entry["images"]:
            if not _STABLE_NAME_RE.match(name):
                continue
            target = d / "images" / name
            source = next((b for b in (backup_root / key / name, backup_root / "preview" / name) if b.is_file()), None)
            if source is not None:
                shutil.copyfile(source, target)
            elif target.is_file() and not _ref_re(name).search(site_text):
                target.unlink()
        journal["dirs"][key] = {"edits": {}, "images": []}


def _original_sizes(backup_root: Path, key: str, d: Path, names: set[str]) -> dict[str, tuple[int, int]]:
    """Real (w, h) of each original image: its backup (an overwritten
    stable name) or the dir's own file. Unreadable files are skipped."""
    sizes = {}
    for name in names:
        if not _IMAGE_EXTS.get(Path(name).suffix.lower()):
            continue
        for path in (backup_root / key / name, backup_root / "preview" / name, d / "images" / name):
            if path.is_file():
                try:
                    sizes[name] = _size(path.read_bytes())
                except Exception:
                    pass
                break
    return sizes


# --- originals and images ---------------------------------------------------


def _blueprint(project_root: Path) -> dict:
    try:
        return json.loads((project_root / "blueprint" / "blueprint.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _anchor_srcs(dirs: list[tuple[str, Path]], value: str) -> list[str]:
    """src filenames of the <img data-rdw=value> anchors in the first dir."""
    names: list[str] = []
    for p in _site_files(dirs[0][1]) if dirs else []:
        if p.suffix.lower() != ".html":
            continue
        for m in _START_TAG_RE.finditer(_read(p)):
            tag = m.group(0)
            name = _src_name(tag) if _tag_name(tag) == "img" and _has_rdw(tag, value) else None
            if name and name not in names:
                names.append(name)
    return names


def _originals(project_root: Path, role: str, new_site: bool, selection, dirs) -> tuple[str | None, str | None]:
    """(original_ref, original dark logo ref): stored at the first apply,
    computed from disk before that. New sites: the brand_assets/ file, else
    (cleaned up) the anchor <img> src; a dark logo never needs a light one."""
    details = selection.details or {}
    if "original_dark_ref" in details or selection.original_ref:
        return selection.original_ref, details.get("original_dark_ref")
    if new_site:
        anchors = _anchor_srcs(dirs, RDW_LOGO if role == "logo" else RDW_HERO)
        dark_anchors = [n for n in anchors if "brand-logo-dark." in n]
        light_anchors = [n for n in anchors if n not in dark_anchors]
        rel = brand_assets_service.find(project_root, role)
        light = Path(rel).name if rel else (light_anchors[0] if light_anchors else None)
        if role != "logo":
            return light, None
        dark_rel = brand_assets_service.find(project_root, DARK_LOGO_ROLE)
        return light, Path(dark_rel).name if dark_rel else (dark_anchors[0] if dark_anchors else None)
    bp = _blueprint(project_root)
    if role == "logo":
        value = (bp.get("meta") or {}).get("logo")
    else:
        pages = bp.get("pages") or [{}]
        value = (((pages[0] or {}).get("sections") or {}).get("hero") or {}).get("background_image")
    return (Path(value).name if value else None), None


def _dark_variant(data: bytes) -> bytes:
    img = image_postprocess.load_image(data)
    if image_postprocess.transparency_coverage(img) == 0:
        img = image_postprocess.remove_flat_background(img)
    return image_postprocess.to_png_bytes(image_postprocess.logo_variants(img)[1])


def _size(data: bytes) -> tuple[int, int]:
    with Image.open(BytesIO(data)) as img:
        return img.size


def _delete_cached_zip(project_root: Path, tier: str) -> None:
    _inside(project_root, project_root / "downloads" / f"{tier}.zip").unlink(missing_ok=True)


# --- public API -----------------------------------------------------------


def _prepare(project_root: Path, selection) -> tuple[Path, list[tuple[str, Path]], dict, bool, str | None, str | None]:
    if selection.role not in SWAP_ROLES:
        raise BrandSwapError("Invalid role.")
    project_root = project_root.resolve()
    dirs = output_dirs(project_root, selection.tier)
    journal = _load_journal(project_root, selection.tier, selection.role)
    new_site = is_new_site(project_root)
    orig, orig_dark = _originals(project_root, selection.role, new_site, selection, dirs)
    _seed(dirs, journal)
    _undo(project_root, selection.tier, selection.role, dirs, journal, _reverse_map(selection.role, orig, orig_dark))
    return project_root, dirs, journal, new_site, orig, orig_dark


def _reverse_map(role: str, orig: str | None, orig_dark: str | None) -> dict[str, str]:
    """Stable name -> original, for the leftovers of a re-serialised copy."""
    mapping = {f"brand-{role}.{e}": orig for e in set(_IMAGE_EXTS.values()) if orig and f"brand-{role}.{e}" != orig}
    if role == "logo" and orig_dark and orig_dark != DARK_STABLE:
        mapping[DARK_STABLE] = orig_dark
    return mapping


def _finish(project_root: Path, selection, journal: dict, status: dict, orig, orig_dark, event: str) -> int:
    _save_journal(project_root, selection.tier, selection.role, journal)
    _delete_cached_zip(project_root, selection.tier)
    selection.original_ref = orig
    selection.details = {"dirs": status, "original_dark_ref": orig_dark}
    selection.version = (selection.version or 0) + 1
    selection.applied_at = datetime.now(timezone.utc)
    logger.info(
        "Brand image switched",
        extra={
            "event": event,
            "project_id": str(selection.project_id),
            "tier": selection.tier,
            "role": selection.role,
            "version": selection.version,
            "dirs": status,
        },
    )
    return selection.version


def apply_selection(project_root: Path, selection, candidate_path: Path, variants: dict | None = None) -> int:
    """Applies the candidate file to every output dir of selection.tier and
    returns the new version. The caller resolves `candidate_path` with
    resolve_candidate_path and sets batch_id/candidate_id. Each apply first
    undoes the previous one, so switching candidates never stacks edits.

    `variants` (T10.7): the candidate record's kit. A logo with both PNG
    lockups shows the lockup when the name is shown (the row's
    logo_show_name, null = logo_context's smart default), in the row's
    theme (auto = from the header background); the dark-logo slots get the
    dark lockup. Name off, or no lockups: the symbol, exactly as before."""
    tier = selection.tier
    root = project_root.resolve()
    candidate_path = _inside(root / CANDIDATES_DIR / (tier if _TIER_RE.match(tier or "") else "_"), candidate_path)
    ext = _IMAGE_EXTS.get(candidate_path.suffix.lower())
    if ext is None or not candidate_path.is_file():
        raise BrandSwapError("Unsupported candidate file.")
    data = candidate_path.read_bytes()
    project_root, dirs, journal, new_site, orig, orig_dark = _prepare(root, selection)
    role = selection.role
    lockups = _lockup_files(project_root, tier, variants) if role == "logo" else None
    lockup = None
    if lockups:
        show, theme = resolve_display(selection, _context(project_root, dirs, new_site, orig))
        if show:
            data, ext = lockups[theme], "png"
            site_name = (_blueprint(project_root).get("meta") or {}).get("site_name")
            lockup = {"theme": theme, "explicit": getattr(selection, "logo_theme", None) in logo_display.THEMES,
                      "site_name": site_name if isinstance(site_name, str) else ""}
    stable = f"brand-{role}.{ext}"

    files = {stable: data}
    mapping = {n: stable for n in (orig, stable) if n}
    if role == "logo" and orig_dark:
        mapping.update({orig_dark: DARK_STABLE, DARK_STABLE: DARK_STABLE})
    elif role == "logo" and new_site:
        mapping[DARK_STABLE] = DARK_STABLE
    if DARK_STABLE in mapping:
        files[DARK_STABLE] = lockups["dark"] if lockup else _dark_variant(data)
    if lockup and new_site:
        files.update({LIGHT_STABLE: lockups["light"], DARK_STABLE: lockups["dark"]})
    sizes = {name: _size(blob) for name, blob in files.items()}

    backup_root = _swap_root(project_root, tier) / "backup"
    status = {}
    try:
        _apply_dirs(dirs, journal, status, backup_root, new_site, role, stable, files, mapping, sizes, lockup)
    finally:
        # Crash-safe: whatever was edited before an exception is journaled
        # (each edit is recorded before it is written), so Original can
        # still undo it. A stale cached ZIP is dropped either way.
        _save_journal(project_root, tier, role, journal)
        _delete_cached_zip(project_root, tier)
    return _finish(project_root, selection, journal, status, orig, orig_dark, "brand_swap.applied")


def _apply_dirs(dirs, journal, status, backup_root, new_site, role, stable, files, mapping, sizes, lockup=None) -> None:
    for key, d in dirs:
        # Per file: (string edits, positional wordmark-lockup splices).
        planned: dict[Path, tuple[list[list[str]], list[tuple[int, int, str, str]]]] = {}
        used: set[str] = set()
        for p in _site_files(d):
            text = _read(p)
            edits, hits = _plan_text(text, p.suffix.lower() == ".css", mapping, sizes)
            splices: list[tuple[int, int, str, str]] = []
            if new_site and role == "logo" and p.suffix.lower() == ".html" and lockup:
                splices, names = _wordmark_lockup_edits(text, d, stable, lockup, sizes)
                hits |= names
            elif new_site and role == "logo" and p.suffix.lower() == ".html":
                wordmarks = _wordmark_edits(text, stable, sizes[stable])
                edits += wordmarks
                hits |= {stable} if wordmarks else set()
            used |= hits
            if edits or splices:
                planned[p] = (edits, splices)
        if new_site and role == "hero" and not used:
            for p in _site_files(d):
                text = _read(p)
                if p.suffix.lower() == ".html" and text.count("</head>") == 1 and any(
                    _has_rdw(m.group(0), RDW_HERO) for m in _START_TAG_RE.finditer(text)
                ):
                    planned[p], used = ([["</head>", _hero_style_edit(stable)]], []), {stable}
                    break
        if not used:
            status[key] = "not_used"
            continue
        entry = journal["dirs"][key]
        for name in used:
            target = d / "images" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            backup = backup_root / key / name
            if target.is_file() and not backup.is_file():
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(target, backup)
            entry["images"] = sorted(set(entry["images"]) | {name})
            target.write_bytes(files[name])
        for p, (edits, splices) in planned.items():
            text = _read(p)
            done = []
            # Positions were planned on this text: splice before any string edit.
            text = _splice(text, splices, done)
            for old, new in edits:
                if new in text:  # can't be undone exactly; leave it alone
                    continue
                text = text.replace(old, new)
                done.append([old, new])
            entry["edits"][p.relative_to(d).as_posix()] = done
            _write(p, text)
        status[key] = "applied"


def original_image_file(project_root: Path, tier: str, role: str, selection=None) -> Path | None:
    """The tier's Original logo / hero file, for the owner's "Original"
    thumbnail (T9.3a), or None when there is no original image (a text
    wordmark, a gradient hero, an unsupported type such as SVG, or a missing
    file). The name is the selection's recorded original_ref, else (before
    the first switch) the same one apply_selection would record. Read-only:
    no file is changed, so no tier_lock is needed. An original overwritten
    at the stable name is read from its backup."""
    if role not in SWAP_ROLES:
        raise BrandSwapError("Invalid role.")
    root = Path(project_root).resolve()
    dirs = output_dirs(root, tier)
    if not dirs or dirs[0][0] != "preview":
        return None
    probe = selection if selection is not None else SimpleNamespace(details=None, original_ref=None)
    try:
        name, _ = _originals(root, role, is_new_site(root), probe, dirs)
    except (OSError, ValueError):
        return None
    if not name or Path(name).name != name or Path(name).suffix.lower() not in _IMAGE_EXTS:
        return None
    for path in (_swap_root(root, tier) / "backup" / "preview" / name, dirs[0][1] / "images" / name):
        path = _inside(root, path)
        if path.is_file():
            return path
    return None


def restore_original(project_root: Path, selection) -> int:
    """Reverses every swap of selection.role in every output dir of the tier
    and returns the new version. Clears batch_id/candidate_id."""
    project_root, dirs, journal, _, orig, orig_dark = _prepare(project_root, selection)
    selection.batch_id = None
    selection.candidate_id = None
    return _finish(project_root, selection, journal, {k: "original" for k, _ in dirs}, orig, orig_dark, "brand_swap.restored")


def reapply_if_selected(db, project_root: Path, project_id, tier: str) -> list[str]:
    """Re-applies the tier's chosen candidates after a full-site / SEO build.
    No selection row with a candidate -> returns [] without touching
    anything. Failures are logged per role, never raised. The caller holds
    tier_lock and commits (see reapply_after_build)."""
    from ..models import BrandImageSelection, ImageBatch

    rows = (
        db.query(BrandImageSelection)
        .filter(BrandImageSelection.project_id == project_id, BrandImageSelection.tier == tier)
        .all()
    )
    applied = []
    for row in rows:
        if row.candidate_id is None:
            continue
        try:
            batch = db.get(ImageBatch, row.batch_id) if row.batch_id else None
            path = resolve_candidate_path(project_root, batch, row.candidate_id, tier=tier, role=row.role)
            apply_selection(project_root, row, path, candidate_variants(batch, row.candidate_id))
            applied.append(row.role)
        except Exception:
            logger.warning(
                "Brand image re-apply failed",
                extra={"event": "brand_swap.reapply_failed", "project_id": str(project_id), "tier": tier, "role": row.role},
                exc_info=True,
            )
    return applied


def reapply_after_build(db, project_root: Path, project_id, tier: str) -> list[str]:
    """The full-site / SEO re-apply hook, called after the job's own
    "succeeded" commit. Without a brand_candidates/{tier}/ folder no
    selection can apply, so it returns [] before any DB call. Otherwise it
    takes tier_lock, re-applies and commits in its own short transaction.
    Never raises: a failure is logged as brand_swap.reapply_failed and the
    transaction rolled back, so the finished job stays succeeded."""
    try:
        if not (Path(project_root) / CANDIDATES_DIR / tier).is_dir():
            return []
        tier_lock(db, project_id, tier)
        applied = reapply_if_selected(db, Path(project_root), project_id, tier)
        db.commit()
        return applied
    except Exception:
        logger.warning(
            "Brand image re-apply failed",
            extra={"event": "brand_swap.reapply_failed", "project_id": str(project_id), "tier": tier},
            exc_info=True,
        )
        try:
            db.rollback()
        except Exception:
            pass
        return []


# --- section images (new sites, FR-P2-51) ------------------------------------


def _section_img_re(number: int) -> re.Pattern:
    return re.compile(rf"<img\b[^>]*\s{_SWAP_MARK}=[\"']?section-{number}(?![\w-])[^>]*>")


def _section_img(stable: str, number: int, size: tuple[int, int]) -> str:
    w, h = size
    return (
        f'<img src="images/{stable}" alt="" width="{w}" height="{h}" loading="lazy" '
        'style="display:block;width:100%;height:100%;object-fit:cover;border-radius:inherit" '
        f'{_SWAP_MARK}="section-{number}">'
    )


def apply_section_images(project_root: Path, tier: str, images: dict[int, Path]) -> dict[str, list[int]]:
    """Puts section images into the new-site generator's empty
    data-rdw="section-N" slots of every output dir's index.html
    (`images` maps N -> a candidate file under brand_candidates/{tier}/).
    The image lives at images/brand-section-N.{ext}; a later run replaces
    the inserted <img> (marked data-rdw-swap="section-N") instead of
    stacking a second one. Not switchable and not journaled (v1): there is
    no Original to go back to. A slot missing from a page is skipped.
    Returns {dir key: [N applied]}. Same locking rule as apply_selection
    (caller holds tier_lock and commits). Raises BrandSwapError on a bad
    tier or a path outside the project."""
    root = Path(project_root).resolve()
    dirs = output_dirs(root, tier)
    files: dict[int, tuple[str, bytes, tuple[int, int]]] = {}
    for number, path in sorted(images.items()):
        path = _inside(root / CANDIDATES_DIR / tier, Path(path))
        ext = _IMAGE_EXTS.get(path.suffix.lower())
        if ext is None or not path.is_file() or not isinstance(number, int) or number < 1:
            raise BrandSwapError("Unsupported section image.")
        data = path.read_bytes()
        files[number] = (f"brand-section-{number}.{ext}", data, _size(data))

    applied: dict[str, list[int]] = {}
    for key, d in dirs:
        page = d / "index.html"
        if not page.is_file():
            continue
        text = original = _read(page)
        done = []
        for number, (stable, data, size) in files.items():
            img = _section_img(stable, number, size)
            text, replaced = _section_img_re(number).subn(lambda _m: img, text, count=1)
            if not replaced:
                anchor = next(
                    (m.group(0) for m in _START_TAG_RE.finditer(text)
                     if _tag_name(m.group(0)) != "img" and _has_rdw(m.group(0), rdw_section_anchor(number))),
                    None,
                )
                if anchor is None:
                    continue
                text = text.replace(anchor, anchor + img, 1)
            images_dir = d / "images"
            images_dir.mkdir(parents=True, exist_ok=True)
            for other in images_dir.glob(f"brand-section-{number}.*"):
                if other.name != stable:
                    other.unlink()
            (images_dir / stable).write_bytes(data)
            done.append(number)
        if text != original:
            _write(page, text)
        if done:
            applied[key] = done
    if applied:
        _delete_cached_zip(root, tier)
    logger.info(
        "Section images applied",
        extra={"event": "image_gen.sections_applied", "tier": tier, "dirs": applied},
    )
    return applied
