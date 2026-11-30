"""T10.3: the SVG allow-list sanitiser refuses or strips every hostile construct."""

import re

import pytest

from app.ai.logo_svg import sanitize as san
from app.ai.logo_svg.sanitize import SvgRejected, sanitize_svg, sanitize_svg_with_report

NS = 'xmlns="http://www.w3.org/2000/svg"'
SHAPE = '<circle cx="128" cy="128" r="80" fill="#0f7c80"/>'


def wrap(body: str, attrs: str = "") -> str:
    return f'<svg {NS} viewBox="0 0 256 256"{attrs}>{body}{SHAPE}</svg>'


def assert_clean(out: str) -> None:
    low = out.lower().replace('xmlns="http://www.w3.org/2000/svg"', "", 1)
    for bad in ("<script", "onload", "onclick", "href", "<image", "<text", "<foreignobject", "<style",
                "style=", "<filter", "<mask", "javascript:", "data:", "http:", "https:", "@import", "<use"):
        assert bad not in low, bad
    assert "<circle" in out


@pytest.mark.parametrize("svg", [
    wrap("<script>alert(1)</script>"),
    wrap('<script type="text/javascript"><![CDATA[alert(1)]]></script>'),
    wrap("", ' onload="alert(1)"'),
    wrap('<g onclick="alert(1)"><rect width="10" height="10"/></g>'),
    wrap('<a xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="http://evil.test"><rect width="9" height="9"/></a>'),
    wrap('<use xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="http://evil.test/x.svg#a"/>'),
    wrap('<image href="data:image/png;base64,AAAA" width="10" height="10"/>'),
    wrap('<image href="file:///etc/passwd" width="10" height="10"/>'),
    wrap("<text x=\"10\" y=\"20\">Brand</text>"),
    wrap('<foreignObject width="10" height="10"><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>'),
    wrap("<style>@import url(http://evil.test/x.css); circle{fill:red}</style>"),
    wrap('<rect width="10" height="10" style="fill:url(http://evil.test/p.svg#g)"/>'),
    wrap('<rect width="10" height="10" fill="url(http://evil.test/p.svg#g)"/>'),
    wrap('<rect width="10" height="10" style="fill:red;background:url(javascript:alert(1))"/>'),
    wrap('<defs><filter id="f"><feGaussianBlur stdDeviation="3"/></filter></defs><rect width="9" height="9" filter="url(#f)"/>'),
    wrap('<defs><mask id="m"><rect width="9" height="9" fill="#fff"/></mask></defs><rect width="9" height="9" mask="url(#m)"/>'),
    wrap('<rect width="10" height="10" fill="javascript:alert(1)"/>'),
    wrap('<path d="M0 0 L10 10" transform="javascript:alert(1)"/>'),
    wrap('<linearGradient id="g" href="http://evil.test/g.svg#x"><stop offset="0" stop-color="#000"/></linearGradient>'),
])
def test_hostile_constructs_are_stripped(svg):
    out = sanitize_svg(svg)
    assert_clean(out)
    sanitize_svg(out)  # the output is itself valid input


def test_style_attribute_keeps_only_safe_presentation_properties():
    out = sanitize_svg(wrap('<rect width="10" height="10" style="fill: #ff0000; stroke-width: 2; position: absolute"/>'))
    assert 'fill="#ff0000"' in out and 'stroke-width="2"' in out
    assert "style" not in out and "position" not in out


@pytest.mark.parametrize("svg", [
    # XXE: external entity.
    f'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg {NS}><title>&xxe;</title>{SHAPE}</svg>',
    # Billion laughs.
    f'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>'
    f"<svg {NS}><title>&lol2;</title>{SHAPE}</svg>",
    # Any DTD at all.
    f'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd"><svg {NS}>{SHAPE}</svg>',
    "<svg " + NS + ">" + SHAPE,  # malformed
    "<html><body>hi</body></html>",  # not svg
    f"<svg {NS}><text>only text</text></svg>",  # nothing left to draw
    "",
])
def test_unsafe_or_useless_documents_are_rejected(svg):
    with pytest.raises(SvgRejected):
        sanitize_svg(svg)


def test_huge_input_is_rejected():
    body = '<rect width="1" height="1"/>' * 10_000
    assert len(body) > san.MAX_INPUT_BYTES
    with pytest.raises(SvgRejected, match="too large"):
        sanitize_svg(wrap(body))


def test_too_many_nodes_is_rejected():
    body = '<rect width="1" height="1"/>' * (san.MAX_NODES + 1)
    with pytest.raises(SvgRejected, match="too many"):
        sanitize_svg(wrap(body))


def test_deeply_nested_is_rejected():
    depth = san.MAX_DEPTH + 5
    with pytest.raises(SvgRejected, match="nested"):
        sanitize_svg(wrap("<g>" * depth + "<rect width='1' height='1'/>" + "</g>" * depth))


def test_numeric_sanity_drops_absurd_or_malformed_values():
    out = sanitize_svg(wrap('<rect x="1e9" y="abc" width="10" height="10"/><path d="M0 0 L1e400 5"/>'))
    assert 'x="1e9"' not in out and 'y="abc"' not in out
    assert "1e400" not in out


def test_regexes_do_not_backtrack_on_hostile_values():
    # Long digit runs that fail to match must stay fast (linear patterns).
    evil = "1" * 5000 + "x"
    out = sanitize_svg(wrap(f'<rect width="10" height="10" fill="rgb({evil},1,1)" transform="scale({evil})"/>'))
    assert evil not in out


def test_clean_logo_keeps_its_meaning():
    svg = (f'<svg {NS} viewBox="0 0 256 256"><title>Harbour</title>'
           '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0f7c80"/>'
           '<stop offset="1" stop-color="#003344"/></linearGradient>'
           '<clipPath id="c"><rect width="200" height="200"/></clipPath></defs>'
           '<g transform="translate(8 8)" fill-rule="evenodd"><path d="M28 28 H228 V228 H28 Z M78 78 V178 H178 V78 Z" '
           'fill="url(#g)" clip-path="url(#c)"/><polygon points="128,40 200,200 56,200" fill="#003344" opacity="0.5"/></g></svg>')
    out, dropped = sanitize_svg_with_report(svg)
    assert dropped == []
    for keep in ('<title>Harbour</title>', 'fill="url(#g)"', 'clip-path="url(#c)"', 'stop-color="#0f7c80"',
                 'd="M28 28 H228 V228 H28 Z M78 78 V178 H178 V78 Z"', 'points="128,40 200,200 56,200"',
                 'transform="translate(8 8)"', 'fill-rule="evenodd"', 'opacity="0.5"'):
        assert keep in out, keep
    assert 'viewBox="0 0 256 256"' in out and 'width="256"' in out and 'height="256"' in out


def test_dangling_local_references_are_dropped():
    out = sanitize_svg(wrap('<rect width="10" height="10" fill="url(#nope)" clip-path="url(#nope)"/>'))
    assert "url(" not in out


def test_other_viewbox_is_normalised_to_256():
    out = sanitize_svg(f'<svg {NS} viewBox="0 0 100 50"><rect width="100" height="50"/></svg>')
    assert 'viewBox="0 0 256 256"' in out
    assert re.search(r'<g transform="translate\(0 64\) scale\(2\.56\)">', out)


@pytest.mark.parametrize("view_box", ["0 0 0.00001 100", "0 0 100 0.00001", "0 0 1e-320 1e-320", "0 0 0.0004 5"])
@pytest.mark.parametrize("normalize", [True, False])
def test_tiny_viewbox_side_is_rejected(view_box, normalize):
    with pytest.raises(SvgRejected, match="viewBox"):
        sanitize_svg(f'<svg {NS} viewBox="{view_box}"><rect width="5" height="5"/></svg>', normalize=normalize)


def test_tiny_width_height_without_viewbox_falls_back_to_the_canvas():
    out = sanitize_svg(f'<svg {NS} width="0.00001" height="1e-320"><rect width="5" height="5"/></svg>', normalize=False)
    assert 'viewBox="0 0 256 256"' in out


def test_unnamespaced_svg_is_accepted_and_report_lists_drops():
    out, dropped = sanitize_svg_with_report('<svg viewBox="0 0 256 256" onload="x()"><script/><rect width="9" height="9"/></svg>')
    assert out.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert "attribute onload" in dropped and "element script" in dropped
