import fnmatch
import os
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path

from ..config import get_settings
from .new_site_zip import prepare_new_site_zip, redesign_brand_files

# Internal artifacts that live in the generated output folder but aren't
# part of the user's site: the agent loop's per-iteration debug traces and
# the structured blueprint (design.md is the user-facing blueprint and IS
# shipped, per PRD FR9). Matched against each file's name, at any depth.
EXCLUDED_NAME_PATTERNS = ("_debug_trace*.json", "blueprint.json")

# Sibling build outputs that live INSIDE the preview output directory
# (generated/{tier}/full/, generated/{tier}/seo/) -- zipping the preview
# must never pick them up, finished or half-built (Download stays enabled
# while those builds run). See docs/seo-agent-and-buy-flow-plan.md.
NESTED_OUTPUT_DIRS = ("full", "seo")


def is_excluded(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in EXCLUDED_NAME_PATTERNS)


def write_site_zip(
    output_dir: Path,
    archive_path: Path,
    excluded_dirs: tuple[str, ...] = (),
    *,
    transform: Callable[[str, bytes], bytes] | None = None,
    extra_files: dict[str, bytes] | None = None,
) -> Path:
    """Zips `output_dir` into `archive_path`, skipping internal artifacts and
    any top-level subdirectory named in `excluded_dirs`. Written to a temp
    file then atomically renamed, so two concurrent downloads of the same
    tier never serve a half-written archive.

    New sites only (new_site_zip): `transform(rel_path, bytes)` may change
    a file's bytes in the archive (never on disk), and `extra_files` adds
    archive entries -- a name already taken by a real file is skipped.
    Without them (every redesign) the archive is built exactly as before."""
    tmp_path = archive_path.with_name(f".{archive_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            written = set()
            for path in sorted(output_dir.rglob("*")):
                rel = path.relative_to(output_dir)
                if len(rel.parts) > 1 and rel.parts[0] in excluded_dirs:
                    continue
                if path.is_file() and not is_excluded(path.name):
                    if transform is None:
                        archive.write(path, rel.as_posix())
                    else:
                        data = path.read_bytes()
                        new_data = transform(rel.as_posix(), data)
                        if new_data is data:
                            archive.write(path, rel.as_posix())
                        else:
                            archive.writestr(rel.as_posix(), new_data, compress_type=zipfile.ZIP_DEFLATED)
                    written.add(rel.as_posix())
            for name, data in (extra_files or {}).items():
                if name not in written:
                    archive.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        os.replace(tmp_path, archive_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    return archive_path


def _in_candidates(project_root: Path, tier_key: str, path: Path | None) -> Path | None:
    """`path` resolved, when it is a file inside brand_candidates/{tier}/."""
    if path is None:
        return None
    base = (project_root / "brand_candidates" / tier_key).resolve()
    resolved = Path(path).resolve()
    return resolved if resolved.is_relative_to(base) and resolved.is_file() else None


def build_download_zip(
    project_id: str,
    tier_key: str,
    output_storage_path: str,
    *,
    brand_logo_path: Path | None = None,
    brand_logo_variants: dict[str, Path] | None = None,
) -> Path:
    """Zips the generated output folder for one tier into
    {storage_root}/projects/{project_id}/downloads/{tier_key}.zip, rebuilt on
    every call -- output is overwritten in place on every generate_tier_task
    run (see site_generator.generate_site), so a stale zip would silently
    serve old content otherwise. `brand_logo_path`: the tier's applied AI
    logo candidate for the brand/ folder; `brand_logo_variants` its kit
    files (T10.7b). Kit paths outside brand_candidates/{tier}/ are ignored.
    A redesign gets a brand/ folder only with an applied candidate there."""
    settings = get_settings()
    project_root = Path(settings.storage_root) / "projects" / project_id
    output_dir = project_root / output_storage_path
    downloads_dir = project_root / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    variants = {
        key: path
        for key, path in (brand_logo_variants or {}).items()
        if _in_candidates(project_root, tier_key, path) is not None
    }
    # None for a redesign -> the archive is built exactly as before. For a
    # new site the extras are recomputed on every call, like the rest of the
    # ZIP, so a changed blueprint.json or brand logo is never served stale.
    new_site = prepare_new_site_zip(project_root, output_dir, brand_logo_path, variants)
    if new_site is None:
        # Redesign: only an applied AI logo (inside brand_candidates/{tier}/)
        # adds files, all under brand/; without one the ZIP is unchanged.
        redesign_extra = redesign_brand_files(
            project_root, _in_candidates(project_root, tier_key, brand_logo_path), variants
        )
        if redesign_extra:
            return write_site_zip(
                output_dir, downloads_dir / f"{tier_key}.zip", excluded_dirs=NESTED_OUTPUT_DIRS,
                extra_files=redesign_extra,
            )
    return write_site_zip(
        output_dir,
        downloads_dir / f"{tier_key}.zip",
        excluded_dirs=NESTED_OUTPUT_DIRS,
        transform=new_site.transform if new_site else None,
        extra_files=new_site.extra_files if new_site else None,
    )
