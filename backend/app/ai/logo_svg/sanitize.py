"""Allow-list sanitiser for model-written SVG (FR-P2-63).

The input is parsed with defusedxml (no DTD, no entities, no external
references), then a brand-new tree is built from scratch: only allow-listed
elements and attributes with validated values are copied. Nothing from the
input is serialised unless it passed a check, so unknown constructs are
dropped by default rather than blocked by a deny-list.

Kept: svg, g, path, rect, circle, ellipse, line, polyline, polygon, defs,
linearGradient, radialGradient, stop, clipPath, title. Gradients and
clipPath stay allowed: the skill treats gradients as a warning (keep a flat
master) and clip paths as an exploration tool, not as unsafe, and both only
ever reference a local `#id`; the audit flags gradients. `<use>`, gradient
`href` inheritance, `<style>`, `<text>`, `<image>`, `<foreignObject>`,
filters, masks, scripts and every namespaced/`on*`/`href` attribute are
dropped. A `style` attribute is unpacked into plain presentation attributes
(allow-listed properties only) and never serialised.

With normalize=True (the default) the output always has
viewBox="0 0 256 256" width="256" height="256"; another input viewBox is
mapped into it (aspect kept, centred) by a wrapping group transform.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring as defused_fromstring

SVG_NS = "http://www.w3.org/2000/svg"
CANVAS = 256

MAX_INPUT_BYTES = 200_000
MAX_NODES = 2_000
MAX_DEPTH = 24
MAX_ABS_NUMBER = 100_000.0
MIN_VIEWBOX_SIDE = 1e-3
MAX_PATH_DATA = 60_000
MAX_TITLE_CHARS = 120


class SvgRejected(ValueError):
    """The SVG can't be made safe or has nothing left to draw."""


_PAINT = ("fill", "stroke")
_PRESENTATION = (
    "fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-miterlimit",
    "fill-rule", "clip-rule", "opacity", "fill-opacity", "stroke-opacity", "clip-path",
)
_COMMON = ("id", "transform", *_PRESENTATION)
_GRADIENT_COMMON = ("id", "gradientUnits", "gradientTransform", "spreadMethod")
_SHAPES = {
    "path": ("d",),
    "rect": ("x", "y", "width", "height", "rx", "ry"),
    "circle": ("cx", "cy", "r"),
    "ellipse": ("cx", "cy", "rx", "ry"),
    "line": ("x1", "y1", "x2", "y2"),
    "polyline": ("points",),
    "polygon": ("points",),
}
ALLOWED_ATTRS: dict[str, tuple[str, ...]] = {
    "svg": ("viewBox", "width", "height", *_PRESENTATION),
    "g": _COMMON,
    "defs": ("id",),
    "title": (),
    "linearGradient": (*_GRADIENT_COMMON, "x1", "y1", "x2", "y2"),
    "radialGradient": (*_GRADIENT_COMMON, "cx", "cy", "r", "fx", "fy"),
    "stop": ("offset", "stop-color", "stop-opacity"),
    "clipPath": ("id", "clipPathUnits", "transform"),
    **{tag: (*_COMMON, *geo) for tag, geo in _SHAPES.items()},
}
_SHAPE_TAGS = tuple(_SHAPES)
# Which children each element may have (anything else is dropped).
_CHILDREN = {
    "svg": ("g", "defs", "title", "linearGradient", "radialGradient", "clipPath", *_SHAPE_TAGS),
    "g": ("g", "defs", "linearGradient", "radialGradient", "clipPath", *_SHAPE_TAGS),
    "defs": ("linearGradient", "radialGradient", "clipPath"),
    "linearGradient": ("stop",),
    "radialGradient": ("stop",),
    "clipPath": _SHAPE_TAGS,
}

# Every pattern here is linear (no nested ambiguous quantifiers), and values
# are length-capped before matching, so hostile input can't cause ReDoS.
_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_NUM_RE = re.compile(_NUM)
_LENGTH_RE = re.compile(rf"^\s*{_NUM}\s*(?:px|%)?\s*$")
_NUM_LIST_RE = re.compile(r"^[0-9eE.,+\-\s]*$")
_PATH_RE = re.compile(r"^[MmLlHhVvCcSsQqTtAaZz0-9eE.,+\-\s]*$")
_TRANSFORM_RE = re.compile(r"^\s*(?:(?:matrix|translate|scale|rotate|skewX|skewY)\s*\([0-9eE.,+\-\s]*\)[\s,]*)+$")
MAX_ATTR_CHARS = 300
_ID_RE = re.compile(r"^[A-Za-z_][\w.-]{0,63}$")
_LOCAL_URL_RE = re.compile(r"^url\(\s*#([A-Za-z_][\w.-]{0,63})\s*\)$")
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGB_RE = re.compile(rf"^rgba?\(\s*{_NUM}%?\s*,\s*{_NUM}%?\s*,\s*{_NUM}%?\s*(?:,\s*{_NUM}%?\s*)?\)$")
_ENUMS = {
    "fill-rule": ("nonzero", "evenodd"),
    "clip-rule": ("nonzero", "evenodd"),
    "stroke-linecap": ("butt", "round", "square"),
    "stroke-linejoin": ("miter", "round", "bevel"),
    "gradientUnits": ("userSpaceOnUse", "objectBoundingBox"),
    "clipPathUnits": ("userSpaceOnUse", "objectBoundingBox"),
    "spreadMethod": ("pad", "reflect", "repeat"),
}
_UNSAFE_VALUE_RE = re.compile(r"javascript:|data:|vbscript:|expression\s*\(|@import|[<>\\]", re.I)


def _numbers_ok(value: str) -> bool:
    return all(abs(float(n)) <= MAX_ABS_NUMBER for n in _NUM_RE.findall(value))


def _paint_ok(value: str) -> bool:
    v = value.strip()
    return bool(
        v.lower() in ("none", "currentcolor", "transparent")
        or _HEX_RE.match(v)
        or (v.isalpha() and len(v) <= 20)
        or (_RGB_RE.match(v) and _numbers_ok(v))
        or _LOCAL_URL_RE.match(v)
    )


def _clean_value(name: str, value: str) -> str | None:
    """The value to keep, or None to drop the attribute."""
    value = value.strip()
    cap = MAX_PATH_DATA if name in ("d", "points") else MAX_ATTR_CHARS
    if not value or len(value) > cap or _UNSAFE_VALUE_RE.search(value):
        return None
    if "url(" in value.lower() and not _LOCAL_URL_RE.match(value):
        return None
    if name in ("fill", "stroke", "stop-color"):
        return value if _paint_ok(value) else None
    if name == "clip-path":
        return value if _LOCAL_URL_RE.match(value) else None
    if name == "id":
        return value if _ID_RE.match(value) else None
    if name in _ENUMS:
        return value if value in _ENUMS[name] else None
    if name == "d":
        return value if _PATH_RE.match(value) and _numbers_ok(value) else None
    if name in ("points", "viewBox"):
        return value if _NUM_LIST_RE.match(value) and _numbers_ok(value) else None
    if name in ("transform", "gradientTransform"):
        return value if _TRANSFORM_RE.match(value) and _numbers_ok(value) else None
    if name in ("opacity", "fill-opacity", "stroke-opacity", "stop-opacity", "offset"):
        m = re.fullmatch(rf"({_NUM})(%?)", value)
        if not m:
            return None
        n = float(m.group(1)) / (100 if m.group(2) else 1)
        return value if 0 <= n <= 1 else None
    # Geometry, stroke-width, stroke-miterlimit, width/height.
    return value if _LENGTH_RE.match(value) and _numbers_ok(value) else None


def _split_tag(tag) -> tuple[str | None, str]:
    if not isinstance(tag, str):
        return None, ""
    if tag.startswith("{"):
        ns, _, name = tag[1:].partition("}")
        return ns, name
    return "", tag


def _style_props(style: str) -> dict[str, str]:
    props: dict[str, str] = {}
    for part in style.split(";"):
        key, sep, val = part.partition(":")
        if sep:
            props[key.strip().lower()] = val.strip()
    return props


class _Builder:
    def __init__(self) -> None:
        self.nodes = 0
        self.dropped: list[str] = []

    def _drop(self, what: str) -> None:
        if what not in self.dropped:
            self.dropped.append(what)

    def attrs(self, tag: str, src: ET.Element) -> dict[str, str]:
        allowed = ALLOWED_ATTRS[tag]
        raw: dict[str, str] = {}
        for key, value in src.attrib.items():
            if key.startswith("{") or key == "style":
                if key != "style":
                    self._drop(f"attribute {key.split('}')[-1]}")
                continue
            raw[key] = value
        # A style attribute wins over presentation attributes, like CSS.
        style = src.attrib.get("style")
        if style:
            for key, value in _style_props(style).items():
                if key in allowed and key in _PRESENTATION:
                    raw[key] = value
                else:
                    self._drop(f"style {key}")
        out: dict[str, str] = {}
        for key, value in raw.items():
            if key not in allowed:
                self._drop(f"attribute {key}")
                continue
            clean = _clean_value(key, value)
            if clean is None:
                self._drop(f"value of {key}")
                continue
            out[key] = clean
        return out

    def build(self, src: ET.Element, tag: str, depth: int) -> ET.Element:
        if depth > MAX_DEPTH:
            raise SvgRejected("The SVG is nested too deeply.")
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise SvgRejected("The SVG has too many elements.")
        el = ET.Element(tag, self.attrs(tag, src))
        if tag == "title":
            el.text = re.sub(r"\s+", " ", "".join(src.itertext())).strip()[:MAX_TITLE_CHARS]
            return el
        for child in src:
            ns, name = _split_tag(child.tag)
            if ns not in ("", SVG_NS) or name not in _CHILDREN.get(tag, ()):
                if name:
                    self._drop(f"element {name}")
                continue
            el.append(self.build(child, name, depth + 1))
        return el


def _drop_dangling_refs(root: ET.Element, dropped: list[str]) -> None:
    ids_by_tag: dict[str, set[str]] = {}
    for el in root.iter():
        if "id" in el.attrib:
            ids_by_tag.setdefault(el.tag, set()).add(el.attrib["id"])
    gradients = ids_by_tag.get("linearGradient", set()) | ids_by_tag.get("radialGradient", set())
    clips = ids_by_tag.get("clipPath", set())
    for el in root.iter():
        for key, targets in (("fill", gradients), ("stroke", gradients), ("clip-path", clips)):
            m = _LOCAL_URL_RE.match(el.attrib.get(key, ""))
            if m and m.group(1) not in targets:
                del el.attrib[key]
                dropped.append(f"reference {key}")


def _side_ok(v: float) -> bool:
    return MIN_VIEWBOX_SIDE <= v <= MAX_ABS_NUMBER and float(_fmt(v)) > 0


def _view_box(src: ET.Element) -> tuple[float, float, float, float]:
    vb = _clean_value("viewBox", src.attrib.get("viewBox", ""))
    if vb:
        parts = [float(n) for n in _NUM_RE.findall(vb)]
        # The side check runs on the serialised (_fmt-rounded) value too, so a
        # tiny side can never come out as "0" and divide by zero downstream.
        if len(parts) != 4 or any(not _side_ok(v) for v in parts[2:]):
            raise SvgRejected("The SVG has an invalid viewBox.")
        return parts[0], parts[1], parts[2], parts[3]
    try:
        w = float(re.sub(r"px$", "", src.attrib.get("width", "").strip()))
        h = float(re.sub(r"px$", "", src.attrib.get("height", "").strip()))
    except ValueError:
        return 0.0, 0.0, float(CANVAS), float(CANVAS)
    if _side_ok(w) and _side_ok(h):
        return 0.0, 0.0, w, h
    return 0.0, 0.0, float(CANVAS), float(CANVAS)


def _fmt(n: float) -> str:
    return f"{round(n, 4):g}"


def sanitize_svg_with_report(text: str | bytes, *, normalize: bool = True) -> tuple[str, list[str]]:
    """(clean SVG text, short list of what was dropped). Raises SvgRejected."""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    if not data.strip():
        raise SvgRejected("The SVG is empty.")
    if len(data) > MAX_INPUT_BYTES:
        raise SvgRejected("The SVG is too large.")
    try:
        src = defused_fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (DefusedXmlException, ET.ParseError, ValueError) as exc:
        raise SvgRejected("The SVG could not be parsed safely.") from exc
    ns, name = _split_tag(src.tag)
    if name != "svg" or ns not in ("", SVG_NS):
        raise SvgRejected("The root element is not <svg>.")

    builder = _Builder()
    root = builder.build(src, "svg", 0)
    _drop_dangling_refs(root, builder.dropped)
    if not any(el.tag in _SHAPE_TAGS for el in root.iter()):
        raise SvgRejected("The SVG has no shapes to draw.")

    x, y, w, h = _view_box(src)
    for key in ("viewBox", "width", "height"):
        root.attrib.pop(key, None)
    if normalize:
        if (x, y, w, h) != (0.0, 0.0, float(CANVAS), float(CANVAS)):
            s = CANVAS / max(w, h)
            tx, ty = (CANVAS - w * s) / 2 - x * s, (CANVAS - h * s) / 2 - y * s
            wrap = ET.Element("g", {"transform": f"translate({_fmt(tx)} {_fmt(ty)}) scale({_fmt(s)})"})
            for child in [c for c in root if c.tag != "title"]:
                root.remove(child)
                wrap.append(child)
            root.append(wrap)
        x, y, w, h = 0.0, 0.0, float(CANVAS), float(CANVAS)
    attrs = {"xmlns": SVG_NS, "viewBox": f"{_fmt(x)} {_fmt(y)} {_fmt(w)} {_fmt(h)}",
             "width": _fmt(w), "height": _fmt(h)}
    root.attrib = {**attrs, **root.attrib}
    return ET.tostring(root, encoding="unicode", short_empty_elements=True), builder.dropped


def sanitize_svg(text: str | bytes, *, normalize: bool = True) -> str:
    return sanitize_svg_with_report(text, normalize=normalize)[0]


def parse_clean(svg_text: str) -> ET.Element:
    """ElementTree root of an SVG that sanitize_svg already produced (tags
    come back namespaced; svglib.local() strips that)."""
    return defused_fromstring(svg_text.encode("utf-8"), forbid_dtd=True)
