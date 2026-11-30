"""T10.3: the audit (adapted from the skill's svg_audit) flags each case and
scores a clean mark high. No library-percentile checks."""

import pytest

from app.ai.logo_svg import audit as audit_mod
from app.ai.logo_svg.audit import audit_svg
from app.ai.logo_svg.sanitize import sanitize_svg_with_report

NS = 'xmlns="http://www.w3.org/2000/svg"'
CLEAN = (f'<svg {NS} viewBox="0 0 256 256"><title>Harbour</title>'
         '<path d="M48 48 H208 V208 H48 Z M96 96 V160 H160 V96 Z" fill="#0f7c80" fill-rule="evenodd"/></svg>')


def run(svg: str):
    clean, dropped = sanitize_svg_with_report(svg)
    return audit_svg(clean, dropped)


def codes(result) -> set[str]:
    return {f.split("[", 1)[1].split("]", 1)[0] for f in result.findings}


def test_clean_mark_scores_high_with_no_findings():
    result = run(CLEAN)
    assert result.findings == []
    assert result.score == 100
    assert result.hard_fail is False
    assert result.colors == ["#0f7c80"]


@pytest.mark.parametrize("body,code,hard", [
    ('<text x="10" y="20">Acme</text>', "live-text", True),
    ('<image href="x.png" width="9" height="9"/>', "raster-image", True),
    ('<foreignObject width="9" height="9"/>', "foreign-object", True),
    ("<script>alert(1)</script>", "script", True),
    ('<filter id="f"/>', "filter", False),
    ('<mask id="m"/>', "mask", False),
    ("<style>path{fill:red}</style>", "style-block", False),
])
def test_forbidden_constructs_the_model_used_are_reported(body, code, hard):
    result = run(CLEAN.replace("</svg>", body + "</svg>"))
    assert code in codes(result)
    assert result.hard_fail is hard
    assert result.score < 100


def test_event_handler_is_a_hard_fail():
    result = run(CLEAN.replace("<svg ", '<svg onload="x()" ', 1))
    assert "event-handler" in codes(result) and result.hard_fail


def test_more_than_four_colours():
    rects = "".join(f'<rect x="{40 + i * 30}" y="40" width="20" height="176" fill="{c}"/>'
                    for i, c in enumerate(["#f00", "#0f0", "#00f", "#ff0", "#0ff"]))
    result = run(f'<svg {NS} viewBox="0 0 256 256"><title>t</title>{rects}</svg>')
    assert "many-colors" in codes(result)


def test_gradients_strokes_and_transparency_are_noted():
    svg = (f'<svg {NS} viewBox="0 0 256 256"><title>t</title><defs><linearGradient id="g">'
           '<stop offset="0" stop-color="#000"/><stop offset="1" stop-color="#333"/></linearGradient></defs>'
           '<rect x="48" y="48" width="160" height="160" fill="url(#g)" stroke="#000" stroke-width="4" opacity="0.8"/></svg>')
    found = codes(run(svg))
    assert {"gradient", "strokes", "transparency"} <= found


def test_near_miss_angle():
    # 128,40 -> 130,216 is about 0.65 deg off vertical.
    svg = f'<svg {NS} viewBox="0 0 256 256"><title>t</title><polygon points="40,40 128,40 130,216 40,216"/></svg>'
    assert "near-miss-angle" in codes(run(svg))
    # Exactly vertical/horizontal edges are fine.
    assert "near-miss-angle" not in codes(run(CLEAN))


def test_tiny_detail():
    svg = CLEAN.replace("</svg>", '<circle cx="128" cy="30" r="2"/></svg>')
    assert "tiny-detail" in codes(run(svg))


def test_off_centre_and_small_in_canvas():
    svg = f'<svg {NS} viewBox="0 0 256 256"><title>t</title><rect x="10" y="10" width="60" height="60"/></svg>'
    found = codes(run(svg))
    assert {"off-centre-x", "off-centre-y", "small-in-canvas"} <= found


def test_overflow_and_missing_title():
    svg = f'<svg {NS} viewBox="0 0 256 256"><rect x="-40" y="0" width="300" height="256"/></svg>'
    found = codes(run(svg))
    assert {"overflow", "no-title"} <= found


def test_scoring_matches_the_skill_weights():
    svg = CLEAN.replace("</svg>", '<text x="1" y="1">A</text></svg>')
    result = run(svg)
    expected = 100 - sum(audit_mod._LEVEL_COST[f.split(" ", 1)[0]] for f in result.findings)
    assert result.score == expected


def test_no_library_percentile_checks():
    # A very complex but otherwise clean mark gets no complexity finding:
    # that check compared anchors against the excluded reference library.
    points = " ".join(f"{128 + 80 * ((i % 2) * 0.5 + 0.5) * (1 if i % 4 < 2 else -1):.0f},{48 + i}" for i in range(160))
    result = run(f'<svg {NS} viewBox="0 0 256 256"><title>t</title><polygon points="{points}"/></svg>')
    assert not {"complex", "complexity"} & codes(result)
    assert not hasattr(audit_mod, "load_stats")
