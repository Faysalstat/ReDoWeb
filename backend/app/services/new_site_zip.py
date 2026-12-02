"""Extra ZIP contents for new-site projects (metadata.json kind == "new";
PRD-phase2 FR-P2-19, §6 points 1-3). A redesign gets None from
`prepare_new_site_zip`, so its ZIP is built exactly as before.

For a new site the ZIP gets:
- REPLACE-BEFORE-LAUNCH.md: every placeholder contact value and empty box,
  by page and section. Always included for a new site (FR-P2-19 says every
  new-site ZIP has it); with nothing to replace it says so.
- brand/logo.png, brand/logo-light.png, brand/logo-dark.png,
  brand/logo-full.png and favicon.png / favicon-32.png / favicon-48.png /
  apple-touch-icon.png at the root -- only when a brand logo file exists
  (the tier's applied AI logo candidate when there is one, else the upload).
  Any image failure is logged and the brand files are left out; the
  download itself never fails because of them. T10.7b: an applied
  SVG-engine logo gives the SVG kit instead (brand/logo.svg, lockups,
  black/white, brand/head-snippet.html; favicon.ico, apple-touch-icon,
  icon-192/512, maskable-512, site.webmanifest at the root); an
  image-engine logo adds its Pillow lockups to the PNG kit. A redesign
  gets the same kit, all inside brand/, only when an AI logo is applied
  (redesign_brand_files).
- In every .html copy: tel:/mailto: links to a placeholder value are
  unwrapped (placeholder_links, same rule as the SEO pass), and icon links
  to the favicons are added to a top-level page that has no icon link yet.
- SEO-NEXT-STEPS.md (SEO output only) gets a pointer to the checklist.

Files on disk are never modified: only the bytes written into the archive.
Existing files in the output always win over an extra file of the same name.
"""

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from bs4 import BeautifulSoup

from ..ai import image_postprocess
from ..ai.blueprint_schema import BlueprintDocument
from ..ai.site_generator import page_output_filenames
from ..ai.placeholder_links import (
    blueprint_facts,
    blueprint_has_placeholders,
    placeholder_contact_values,
    unlink_placeholder_contacts,
)
from . import brand_assets_service

logger = logging.getLogger(__name__)

CHECKLIST_NAME = "REPLACE-BEFORE-LAUNCH.md"
SEO_NEXT_STEPS_NAME = "SEO-NEXT-STEPS.md"
SEO_NEXT_STEPS_POINTER = (
    "\n## Before you launch\n\n"
    f"This site still has sample content. `{CHECKLIST_NAME}` lists every sample\n"
    "contact detail and empty box, page by page. Replace them before you publish.\n"
)
FAVICON_LINKS = (
    '<link rel="icon" type="image/png" href="favicon.png">'
    '<link rel="apple-touch-icon" href="apple-touch-icon.png">'
)
# The SVG kit's web icons (logo_svg.icons.web_icon_set) sit at the root;
# relative hrefs, since every page is a top-level file.
SVG_KIT_ICON_LINKS = (
    '<link rel="icon" href="favicon.ico" sizes="16x16 32x32 48x48">'
    '<link rel="apple-touch-icon" href="apple-touch-icon.png">'
    '<link rel="manifest" href="site.webmanifest">'
)
HEAD_SNIPPET_NAME = "head-snippet.html"
# Applied candidate's kit `variants` key -> ZIP name (T10.7b). Only these
# keys are ever read (brand_swap_service.candidate_kit_files).
KIT_ZIP_NAMES = {
    "symbol_svg": "brand/logo.svg",
    "symbol_png": "brand/logo.png",
    "lockup_light_svg": "brand/logo-lockup-light.svg",
    "lockup_light_png": "brand/logo-lockup-light.png",
    "lockup_dark_svg": "brand/logo-lockup-dark.svg",
    "lockup_dark_png": "brand/logo-lockup-dark.png",
    "black_svg": "brand/logo-black.svg",
    "white_svg": "brand/logo-white.svg",
}
_ICON_LINK_RE = re.compile(r"<link\b[^>]*\brel\s*=\s*[\"']?[^\"'>]*icon", re.IGNORECASE)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)

_CONTACT_FIELD_LABELS = {"address": "Address", "email": "Email", "phone": "Phone", "hours": "Opening hours", "map": "Map"}
_BOX_SECTIONS = (("testimonials", "Testimonials"), ("pricing", "Pricing"), ("team", "Team"))


@dataclass
class NewSiteZip:
    transform: Callable[[str, bytes], bytes]
    extra_files: dict[str, bytes] = field(default_factory=dict)


def is_new_site(project_root: Path) -> bool:
    try:
        metadata = json.loads((project_root / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(metadata, dict) and metadata.get("kind") == "new"


def _load_blueprint(project_root: Path) -> BlueprintDocument | None:
    path = project_root / "blueprint" / "blueprint.json"
    try:
        return BlueprintDocument.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        logger.warning(
            "New-site ZIP: blueprint.json unreadable, no checklist or link cleanup",
            extra={"event": "download.new_site_blueprint_unreadable"},
            exc_info=True,
        )
        return None


def _page_names(blueprint: BlueprintDocument) -> list[str]:
    return page_output_filenames([page.page_url for page in blueprint.pages])


def render_checklist(blueprint: BlueprintDocument | None) -> str:
    """REPLACE-BEFORE-LAUNCH.md: page -> section -> each placeholder."""
    lines = [
        "# Replace before launch",
        "",
        "Some parts of this site are sample content we added because the details",
        "weren't given yet: obviously fake contact details and empty \"add your own\"",
        "boxes. Replace or remove each one below before you publish the site.",
        "Pages that aren't in this download yet appear once all pages are generated.",
        "",
    ]
    if blueprint is None:
        lines += [
            "This checklist could not be generated (the site's content file was unreadable).",
            "Check the contact details and any \"add your own\" boxes on every page by hand.",
            "",
        ]
        return "\n".join(lines)
    found = False
    if blueprint_has_placeholders(blueprint):
        for page, filename in zip(blueprint.pages, _page_names(blueprint)):
            entries: list[tuple[str, list[str]]] = []
            contact = page.sections.contact
            fields = [
                f"- {_CONTACT_FIELD_LABELS.get(name, name)}: `{getattr(contact, name) or ''}` (sample value)"
                for name in contact.placeholder_fields
            ]
            if fields:
                entries.append(("Contact", fields))
            for key, title in _BOX_SECTIONS:
                boxes = [
                    f"- Empty box: \"{item.label or 'add your own'}\""
                    for item in getattr(page.sections, key)
                    if getattr(item, "placeholder", False)
                ]
                if boxes:
                    entries.append((title, boxes))
            if not entries:
                continue
            found = True
            lines += [f"## {filename}", ""]
            for title, items in entries:
                lines += [f"### {title}", "", *items, ""]
    if not found:
        lines += ["Nothing to replace: every contact detail came from you and there are no empty boxes.", ""]
    return "\n".join(lines)


def _mark(img):
    """The logo mark with a transparent background. An opaque upload (e.g. a
    JPEG on white) gets its flat near-white background removed first."""
    if image_postprocess.transparency_coverage(img) == 0:
        return image_postprocess.remove_flat_background(img)
    return img


def _svg_kit_files(blueprint: BlueprintDocument | None, variants: dict[str, Path]) -> dict[str, bytes] | None:
    """An SVG-engine logo's kit (T10.7b): every kit file under brand/ (SVGs
    re-sanitised), web icons at the root, the head snippet in brand/. None
    when the symbol SVG can't be read or sanitised (the caller falls back
    to the PNG kit). Raises on an image failure (caller logs)."""
    from ..ai.logo_svg.icons import web_icon_set
    from ..ai.logo_svg.sanitize import SvgRejected, sanitize_svg

    try:
        symbol = sanitize_svg(variants["symbol_svg"].read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, SvgRejected):
        return None
    files: dict[str, bytes] = {}
    for key, name in KIT_ZIP_NAMES.items():
        path = variants.get(key)
        if path is None:
            continue
        if key.endswith("_svg"):
            try:
                files[name] = sanitize_svg(path.read_bytes().decode("utf-8")).encode("utf-8")
            except (UnicodeDecodeError, SvgRejected):
                continue  # a bad variant is left out, the rest of the kit stays
        else:
            files[name] = path.read_bytes()
    site_name = blueprint.meta.site_name if blueprint is not None else ""
    for name, data in web_icon_set(symbol, name=site_name).items():
        files[f"brand/{name}" if name == HEAD_SNIPPET_NAME else name] = data
    return files


def build_brand_files(
    project_root: Path,
    blueprint: BlueprintDocument | None,
    logo_path: Path | None = None,
    logo_variants: dict[str, Path] | None = None,
) -> dict[str, bytes]:
    """brand/ logo files and root favicons; {} when there is no brand logo
    or any image step fails (logged, never raised). `logo_path` is the
    tier's applied AI logo candidate (FR-P2-49: the ZIP follows the
    choice); it replaces the uploaded logo, and its dark variant is derived
    rather than taken from the upload's dark file.

    `logo_variants` (T10.7b): the applied candidate's kit files (already
    resolved inside brand_candidates/{tier}/). With a symbol SVG (the SVG
    engine) the ZIP gets the SVG kit and web icons instead of the PNG kit;
    otherwise the PNG kit plus the candidate's Pillow lockups, if any."""
    from ..ai.site_generator import DARK_LOGO_ROLE

    logo_rel = brand_assets_service.find(project_root, "logo")
    if logo_rel is None and logo_path is None:
        return {}
    variants = (logo_variants or {}) if logo_path is not None else {}
    try:
        if "symbol_svg" in variants:
            files = _svg_kit_files(blueprint, variants)
            if files is not None:
                return files
        source = logo_path if logo_path is not None else project_root / logo_rel
        logo = image_postprocess.load_image(source.read_bytes())
        mark = _mark(logo)
        palette = []
        site_name = ""
        font_path = None
        if blueprint is not None:
            colors = blueprint.meta.colors
            palette = [colors.primary, colors.secondary, colors.accent]
            site_name = blueprint.meta.site_name
            font_path = image_postprocess.resolve_font_file(blueprint.meta.fonts.heading)
        light, dark = image_postprocess.logo_variants(mark, palette)
        dark_rel = brand_assets_service.find(project_root, DARK_LOGO_ROLE) if logo_path is None else None
        if dark_rel is not None:
            dark = image_postprocess.load_image((project_root / dark_rel).read_bytes())
        files = {
            "brand/logo.png": image_postprocess.to_png_bytes(logo),
            "brand/logo-light.png": image_postprocess.to_png_bytes(light),
            "brand/logo-dark.png": image_postprocess.to_png_bytes(dark),
            "brand/logo-full.png": image_postprocess.to_png_bytes(
                image_postprocess.render_logo_full(mark, site_name, font_path=font_path)
            ),
        }
        for theme in ("light", "dark"):
            lockup = variants.get(f"lockup_{theme}_png")
            if lockup is not None:
                files[KIT_ZIP_NAMES[f"lockup_{theme}_png"]] = lockup.read_bytes()
        favicons = image_postprocess.make_favicons(mark)
        files["favicon.png"] = favicons["favicon-48.png"]
        files.update(favicons)
        return files
    except Exception:
        logger.warning(
            "New-site ZIP: brand image processing failed, brand files left out",
            extra={"event": "download.new_site_brand_failed"},
            exc_info=True,
        )
        return {}


def redesign_brand_files(
    project_root: Path, logo_path: Path | None, logo_variants: dict[str, Path] | None = None
) -> dict[str, bytes]:
    """A redesign's ZIP extras (T10.7b): the applied AI logo's kit, every
    file inside brand/ (the site's own files and root are never touched).
    {} without an applied AI logo, so the ZIP stays exactly as before."""
    if logo_path is None:
        return {}
    blueprint = None
    try:
        path = project_root / "blueprint" / "blueprint.json"
        blueprint = BlueprintDocument.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        pass  # only the site name (manifest, PNG lockup) comes from it
    files = build_brand_files(project_root, blueprint, logo_path, logo_variants)
    return {name if name.startswith("brand/") else f"brand/{name}": data for name, data in files.items()}


def _transform_html(
    text: str, placeholders: dict, facts: dict, add_icon_links: bool, icon_links: str = FAVICON_LINKS
) -> str:
    if placeholders["phones"] or placeholders["emails"]:
        lowered = text.lower()
        if "tel:" in lowered or "mailto:" in lowered:
            soup = BeautifulSoup(text, "lxml")
            if unlink_placeholder_contacts(soup, placeholders, facts):
                text = str(soup)
    if add_icon_links and not _ICON_LINK_RE.search(text):
        match = _HEAD_CLOSE_RE.search(text)
        if match:
            text = text[: match.start()] + icon_links + text[match.start():]
    return text


def prepare_new_site_zip(
    project_root: Path,
    output_dir: Path,
    logo_path: Path | None = None,
    logo_variants: dict[str, Path] | None = None,
) -> NewSiteZip | None:
    """None for a redesign (or unreadable metadata.json): build the ZIP
    exactly as before. `logo_path`, `logo_variants`: see build_brand_files."""
    if not is_new_site(project_root):
        return None
    blueprint = _load_blueprint(project_root)
    if blueprint is not None:
        placeholders = placeholder_contact_values(blueprint)
        facts = blueprint_facts(blueprint)
    else:
        placeholders, facts = {"phones": set(), "emails": set()}, {"phones": set(), "emails": set()}
    extra_files = {CHECKLIST_NAME: render_checklist(blueprint).encode("utf-8")}
    brand_files = build_brand_files(project_root, blueprint, logo_path, logo_variants)
    extra_files.update(brand_files)
    # Icon links only point at files that will really be in the ZIP root.
    icon_file, icon_links = (
        ("favicon.ico", SVG_KIT_ICON_LINKS) if "favicon.ico" in brand_files else ("favicon.png", FAVICON_LINKS)
    )
    add_icon_links = icon_file in brand_files and not (output_dir / icon_file).exists()

    def transform(rel: str, data: bytes) -> bytes:
        path = PurePosixPath(rel)
        if rel == SEO_NEXT_STEPS_NAME:
            return data + SEO_NEXT_STEPS_POINTER.encode("utf-8")
        if path.suffix.lower() != ".html":
            return data
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return data
        try:
            new_text = _transform_html(text, placeholders, facts, add_icon_links and len(path.parts) == 1, icon_links)
        except Exception:
            logger.warning(
                "New-site ZIP: page cleanup failed, page shipped as-is",
                extra={"event": "download.new_site_page_failed"},
                exc_info=True,
            )
            return data
        return data if new_text == text else new_text.encode("utf-8")

    return NewSiteZip(transform=transform, extra_files=extra_files)
