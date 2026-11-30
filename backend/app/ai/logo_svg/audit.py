"""Production checks for a sanitised logo symbol, adapted from
logo-design-skill's scripts/svg_audit.py (MIT, Copyright (c) 2026
kaankiziltug; see LICENSE-logo-design-skill).

Kept from the skill: forbidden constructs, colour count, gradients,
transparency, strokes, near-miss angles, tiny details (< 1/48 of the
canvas), overflow, off-centre margins and a small mark in its canvas, with
the same scoring (FAIL -25, WARN -8, INFO -1). Dropped: the anchor-count
percentiles against the skill's reference library (the library is not
bundled, FR-P2-67), contrast against a background and editor metadata.

The audit runs on sanitize_svg's output, where forbidden elements are
already gone, so it takes sanitize's `dropped` report to say what the model
used (fed back to it in the one revision, T10.4).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.ai.logo_svg import svglib
from app.ai.logo_svg.sanitize import parse_clean

CLEAN_ANGLES = (0, 15, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165, 180)
MAX_COLORS = 4
_PRECISION_RE = re.compile(r"\d\.\d{4,}")
_LEVEL_COST = {"FAIL": 25, "WARN": 8, "INFO": 1}
# sanitize "element X" entries -> finding.
_DROPPED_FINDINGS = {
    "text": ("FAIL", "live-text", "Used <text>: the name is added by code, the symbol must be shapes only. It was removed."),
    "tspan": ("FAIL", "live-text", "Used <tspan>: the symbol must be shapes only. It was removed."),
    "image": ("FAIL", "raster-image", "Used <image> (embedded raster). The mark must be pure vector. It was removed."),
    "foreignObject": ("FAIL", "foreign-object", "Used <foreignObject>. Not portable. It was removed."),
    "script": ("FAIL", "script", "Used <script>. It was removed."),
    "filter": ("WARN", "filter", "Used filters (blur/shadow/glow); they were removed. Use flat shapes."),
    "mask": ("WARN", "mask", "Used <mask>; it was removed. Bake the shape into paths (fill-rule=\"evenodd\")."),
    "style": ("INFO", "style-block", "Used a <style> block; it was removed. Put fill attributes on the shapes."),
    "use": ("WARN", "use", "Used <use>; it was removed. Draw every shape explicitly."),
}


@dataclass
class AuditResult:
    score: int
    findings: list[str] = field(default_factory=list)
    hard_fail: bool = False
    colors: list[str] = field(default_factory=list)


def audit_svg(clean_svg: str, dropped: list[str] | None = None) -> AuditResult:
    findings: list[tuple[str, str, str]] = []

    def add(level: str, code: str, msg: str) -> None:
        findings.append((level, code, msg))

    for entry in dropped or ():
        kind, _, name = entry.partition(" ")
        if kind == "element" and name in _DROPPED_FINDINGS:
            if not any(f[1] == _DROPPED_FINDINGS[name][1] for f in findings):
                add(*_DROPPED_FINDINGS[name])
        elif kind == "attribute" and name.lower().startswith("on"):
            add("FAIL", "event-handler", f"Used an event handler ({name}). It was removed.")

    root = parse_clean(clean_svg)
    tags = [svglib.local(el.tag) for el in root.iter()]
    if "title" not in tags:
        add("INFO", "no-title", "No <title>: add one for accessibility (e.g. <title>Brand logo</title>).")
    # transform is skipped: sanitize's viewBox normalisation writes it.
    if any(_PRECISION_RE.search(v) for el in root.iter() for k, v in el.attrib.items() if k != "transform"):
        add("INFO", "precision", "Coordinates with 4+ decimals: round to 0-2 decimals.")

    colors = svglib.collect_colors(root)
    if len(colors) > MAX_COLORS:
        add("WARN", "many-colors", f"{len(colors)} distinct colours. Use 1-2 (at most {MAX_COLORS}); each extra colour costs recall.")
    elif not colors:
        add("WARN", "no-paint", "No visible paint found.")
    grads = tags.count("linearGradient") + tags.count("radialGradient")
    if grads:
        add("WARN", "gradient", f"{grads} gradient(s). Keep a flat-colour master; gradients weaken in print and at small sizes.")
    if any(el.get(a) not in (None, "1") for el in root.iter() for a in ("opacity", "fill-opacity", "stroke-opacity")):
        add("INFO", "transparency", "Uses transparency. Overlaps need a solid-colour fallback.")
    stroked = sum(1 for el in root.iter() if (el.get("stroke") or "none").strip().lower() not in ("none", "transparent"))
    if stroked:
        add("INFO", "strokes", f"{stroked} element(s) with strokes. Expand strokes to filled outlines so the mark scales predictably.")

    geo = svglib.document_geometry(root)
    vb = [float(v) for v in root.get("viewBox", "0 0 256 256").split()]
    x0, y0, w, h = vb
    size = max(w, h)
    near = []
    for a, b in geo.lines:
        length = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
        if length < size * 0.04:
            continue
        ang = svglib.line_angle(a, b)
        closest = min(CLEAN_ANGLES, key=lambda c: abs(c - ang))
        if 0.3 < abs(closest - ang) <= 3.0:
            near.append(f"{ang:.1f} deg (-> {closest % 180}) at ({a[0]:.0f},{a[1]:.0f})")
    if near:
        add("WARN", "near-miss-angle", f"{len(near)} straight edge(s) are 0.3-3 deg off a clean angle and read as "
            f"mistakes. Snap them: {'; '.join(near[:6])}" + (" ..." if len(near) > 6 else ""))
    ref = size / 48
    tiny = [bb for bb in geo.subpath_boxes
            if max(bb[2] - bb[0], bb[3] - bb[1]) < ref and (bb[2] - bb[0]) * (bb[3] - bb[1]) > 0]
    if tiny:
        ex = "; ".join(f"{bb[2] - bb[0]:.1f}x{bb[3] - bb[1]:.1f} at ({bb[0]:.0f},{bb[1]:.0f})" for bb in tiny[:4])
        add("WARN", "tiny-detail", f"{len(tiny)} sub-shape(s) smaller than 1/48 of the canvas (about 1 px at 48 px): {ex}. "
            "Enlarge, merge or remove them.")

    bb = geo.bbox
    if bb is None:
        add("FAIL", "no-geometry", "Nothing visible is drawn.")
    else:
        left, top = bb[0] - x0, bb[1] - y0
        right, bottom = x0 + w - bb[2], y0 + h - bb[3]
        if min(left, right, top, bottom) < -size * 0.01:
            add("WARN", "overflow", "Artwork extends beyond the viewBox and will be clipped.")
        if abs(left - right) > size * 0.03:
            add("INFO", "off-centre-x", f"Horizontal margins differ (left {left:.1f}, right {right:.1f}). Centre the mark.")
        if abs(top - bottom) > size * 0.03:
            add("INFO", "off-centre-y", f"Vertical margins differ (top {top:.1f}, bottom {bottom:.1f}). Centre the mark "
                "(the optical centre sits slightly above the geometric one).")
        if ((bb[2] - bb[0]) * (bb[3] - bb[1])) / (w * h) < 0.35:
            add("INFO", "small-in-canvas", "The mark occupies little of its canvas; scale it up.")

    score = max(0, 100 - sum(_LEVEL_COST[f[0]] for f in findings))
    return AuditResult(
        score=score,
        findings=[f"{lvl} [{code}] {msg}" for lvl, code, msg in findings],
        hard_fail=any(f[0] == "FAIL" for f in findings),
        colors=colors,
    )
