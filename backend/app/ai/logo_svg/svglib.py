"""SVG colour and geometry helpers, adapted from logo-design-skill's
scripts/svglib.py (MIT, Copyright (c) 2026 kaankiziltug; see
LICENSE-logo-design-skill).

Changes from the original: path data is parsed by fontTools' SVG path parser
(already a dependency for the lockup) instead of a hand-written one, curve
bounds are exact (fontTools.misc.bezierTools), and everything that read the
skill's reference library (catalog/stats paths, data URIs) is gone. Input is
an ElementTree root from sanitize.sanitize_svg, never raw model output.
"""

from __future__ import annotations

import colorsys
import math
import re
from dataclasses import dataclass, field

from fontTools.misc.bezierTools import calcCubicBounds, calcQuadraticBounds
from fontTools.svgLib.path import parse_path

NAMED_COLORS = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff",
    "yellow": "#ffff00", "orange": "#ffa500", "purple": "#800080", "gray": "#808080", "grey": "#808080",
    "silver": "#c0c0c0", "navy": "#000080", "teal": "#008080", "maroon": "#800000", "lime": "#00ff00",
    "aqua": "#00ffff", "cyan": "#00ffff", "fuchsia": "#ff00ff", "magenta": "#ff00ff", "olive": "#808000",
    "pink": "#ffc0cb", "brown": "#a52a2a", "gold": "#ffd700", "indigo": "#4b0082", "violet": "#ee82ee",
}
_HEX_RE = re.compile(r"#([0-9a-f]{6}|[0-9a-f]{3})")
_RGB_RE = re.compile(r"rgba?\(\s*([\d.]+%?)\s*,\s*([\d.]+%?)\s*,\s*([\d.]+%?)")
_NUM_RE = re.compile(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?")
SHAPE_TAGS = ("path", "circle", "ellipse", "rect", "polygon", "polyline", "line")
_HIDDEN_TAGS = ("defs", "clipPath", "linearGradient", "radialGradient", "title")
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def local(tag) -> str:
    return tag.split("}")[-1] if isinstance(tag, str) else ""


def normalize_color(value: str | None) -> str | None:
    """'#rrggbb' for hex / named / rgb() values; None for none, url(),
    currentColor and anything unknown."""
    if not value:
        return None
    v = value.strip().lower()
    if v.startswith("#"):
        m = _HEX_RE.fullmatch(v)
        if not m:
            return None
        h = m.group(1)
        return "#" + ("".join(c * 2 for c in h) if len(h) == 3 else h)
    if v in NAMED_COLORS:
        return NAMED_COLORS[v]
    m = _RGB_RE.match(v)
    if m:
        vals = [round(float(c[:-1]) * 2.55) if c.endswith("%") else round(float(c)) for c in m.groups()]
        return "#%02x%02x%02x" % tuple(max(0, min(255, c)) for c in vals)
    return None


def lightness(hx: str) -> float:
    r, g, b = (int(hx[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return colorsys.rgb_to_hls(r, g, b)[1]


def collect_colors(root) -> list[str]:
    """Distinct visible paint colours (fill, stroke, gradient stops), in
    document order; ['#000000'] when shapes exist but nothing is painted."""
    found: list[str] = []
    painted_shape = False

    def walk(el, in_clip: bool) -> None:
        nonlocal painted_shape
        tag = local(el.tag)
        in_clip = in_clip or tag == "clipPath"
        if not in_clip:
            for attr in ("fill", "stroke", "stop-color"):
                col = normalize_color(el.get(attr))
                if col and col not in found:
                    found.append(col)
            if tag in SHAPE_TAGS:
                painted_shape = True
        for ch in el:
            walk(ch, in_clip)

    walk(root, False)
    return found or (["#000000"] if painted_shape else [])


# --- transforms ---------------------------------------------------------------


def mat_mul(a, b):
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def parse_transform(s: str | None):
    m = IDENTITY
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", s or ""):
        v = [float(x) for x in _NUM_RE.findall(args)]
        if not v:
            continue
        if name == "matrix" and len(v) == 6:
            t = tuple(v)
        elif name == "translate":
            t = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0)
        elif name == "scale":
            t = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == "rotate":
            a = math.radians(v[0])
            r = (math.cos(a), math.sin(a), -math.sin(a), math.cos(a), 0, 0)
            t = mat_mul(mat_mul((1, 0, 0, 1, v[1], v[2]), r), (1, 0, 0, 1, -v[1], -v[2])) if len(v) == 3 else r
        elif name == "skewX":
            t = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
        elif name == "skewY":
            t = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
        else:
            continue
        m = mat_mul(m, t)
    return m


def apply(m, pt):
    x, y = pt
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


# --- geometry -----------------------------------------------------------------


def _num(el, key: str) -> float:
    try:
        return float(el.get(key, "0"))
    except ValueError:
        return 0.0


def shape_to_path_data(el) -> str:
    """Path data for any basic shape (same mapping as the skill)."""
    tag = local(el.tag)
    f = lambda k: _num(el, k)  # noqa: E731
    if tag == "path":
        return el.get("d", "")
    if tag == "rect":
        x, y, w, h = f("x"), f("y"), f("width"), f("height")
        k = min(f("rx") or f("ry"), w / 2, h / 2)
        if k > 0:
            return (f"M{x + k},{y} H{x + w - k} A{k},{k} 0 0 1 {x + w},{y + k} V{y + h - k} "
                    f"A{k},{k} 0 0 1 {x + w - k},{y + h} H{x + k} A{k},{k} 0 0 1 {x},{y + h - k} "
                    f"V{y + k} A{k},{k} 0 0 1 {x + k},{y} Z")
        return f"M{x},{y} H{x + w} V{y + h} H{x} Z"
    if tag in ("circle", "ellipse"):
        cx, cy = f("cx"), f("cy")
        rx, ry = (f("r"), f("r")) if tag == "circle" else (f("rx"), f("ry"))
        return f"M{cx - rx},{cy} A{rx},{ry} 0 1 0 {cx + rx},{cy} A{rx},{ry} 0 1 0 {cx - rx},{cy} Z"
    if tag in ("polygon", "polyline"):
        nums = [float(n) for n in _NUM_RE.findall(el.get("points", ""))]
        pts = list(zip(nums[0::2], nums[1::2]))
        if not pts:
            return ""
        return "M" + " L".join(f"{x},{y}" for x, y in pts) + (" Z" if tag == "polygon" else "")
    if tag == "line":
        return f"M{f('x1')},{f('y1')} L{f('x2')},{f('y2')}"
    return ""


def _union(a, b):
    if a is None:
        return b
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


class _GeometryPen:
    """fontTools pen collecting straight segments and exact per-subpath
    bounds, with the element's transform applied."""

    def __init__(self, matrix, out: "Geometry"):
        self.m, self.out = matrix, out
        self.start = self.cur = None
        self.box = None

    def _add_box(self, box) -> None:
        self.box = _union(self.box, box)

    def moveTo(self, p):
        self.endPath()
        self.start = self.cur = apply(self.m, p)
        self._add_box((*self.cur, *self.cur))

    def lineTo(self, p):
        q = apply(self.m, p)
        if self.cur is not None and q != self.cur:
            self.out.lines.append((self.cur, q))
        self.cur = q
        self._add_box((*q, *q))

    def curveTo(self, *pts):
        tp = [apply(self.m, p) for p in pts]
        if len(tp) == 3 and self.cur is not None:
            self._add_box(calcCubicBounds(self.cur, *tp))
        else:
            for q in tp:
                self._add_box((*q, *q))
        self.cur = tp[-1]

    def qCurveTo(self, *pts):
        tp = [apply(self.m, p) for p in pts if p is not None]
        if len(tp) == 2 and self.cur is not None:
            self._add_box(calcQuadraticBounds(self.cur, *tp))
        else:
            for q in tp:
                self._add_box((*q, *q))
        self.cur = tp[-1]

    def closePath(self):
        if self.cur is not None and self.start is not None and self.cur != self.start:
            self.out.lines.append((self.cur, self.start))
        self.endPath()

    def endPath(self):
        if self.box is not None:
            self.out.subpath_boxes.append(self.box)
            self.out.bbox = _union(self.out.bbox, self.box)
        self.start = self.cur = self.box = None


@dataclass
class Geometry:
    bbox: tuple[float, float, float, float] | None = None
    lines: list[tuple[tuple[float, float], tuple[float, float]]] = field(default_factory=list)
    subpath_boxes: list[tuple[float, float, float, float]] = field(default_factory=list)


def document_geometry(root) -> Geometry:
    """Visible shapes only (defs, gradients and clip paths skipped), with
    ancestor transforms composed."""
    out = Geometry()

    def walk(el, m) -> None:
        tag = local(el.tag)
        if tag in _HIDDEN_TAGS:
            return
        mm = mat_mul(m, parse_transform(el.get("transform")))
        if tag in SHAPE_TAGS:
            pen = _GeometryPen(mm, out)
            try:
                parse_path(shape_to_path_data(el), pen)
            except (ValueError, IndexError, ZeroDivisionError):
                pass
            pen.endPath()
        for ch in el:
            walk(ch, mm)

    walk(root, IDENTITY)
    return out


def line_angle(a, b) -> float:
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180
