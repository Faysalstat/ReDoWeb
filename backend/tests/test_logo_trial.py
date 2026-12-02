"""Phase 2 T10.8: scripts/logo_trial.py. No AI or HTTP calls: the dry run is
checked with every call path patched to raise, and the run path only with
fake chat/QC functions (the SVG library itself is real)."""

import csv
import json

import pytest

from app.ai import image_agent, openrouter_client
from app.ai.logo_svg import agent
from scripts import logo_trial
from tests.test_image_batch import FakeQc
from tests.test_logo_svg_agent import CONCEPTS, GOOD, _reply


def _boom(*args, **kwargs):
    raise AssertionError("no API call is allowed in a dry run")


@pytest.fixture
def no_calls(monkeypatch, tmp_path):
    for target, name in ((openrouter_client, "chat_completion"), (openrouter_client, "vision_json_chat"),
                         (agent, "chat_completion"), (agent, "run_svg_logo_batch"),
                         (image_agent, "qc_candidate"), (logo_trial, "run_one")):
        monkeypatch.setattr(target, name, _boom)
    monkeypatch.setattr(logo_trial, "BACKEND_ROOT", tmp_path)
    return tmp_path


def test_dry_run_prints_plan_and_makes_no_calls(no_calls, capsys):
    assert logo_trial.main(["--briefs", "bakery", "--n", "1"]) == 0
    out = capsys.readouterr().out
    assert "Plan: 1 model(s) ['openai/gpt-4o-mini'] x 1 brief(s), n=1" in out
    assert "2-3 text calls" in out and "up to 1 vision QC calls" in out
    assert "Rough cost" in out
    assert "[bakery / concepts prompt]" in out and "[bakery / build prompt]" in out
    assert "Crumb & Kettle" in out
    assert "Dry run only" in out
    assert list(no_calls.iterdir()) == []  # no files or folders written


def test_dry_run_all_briefs_and_models(no_calls, capsys):
    assert logo_trial.main(["--models", "a/x,b/y", "--n", "3", "--idea", "a kettle"]) == 0
    out = capsys.readouterr().out
    assert "2 model(s) ['a/x', 'b/y'] x 10 brief(s), n=3" in out
    assert "80-140 text calls" in out and "up to 60 vision QC calls" in out
    assert "variation on the owner's logo idea" in out


def test_unknown_brief_is_an_error(no_calls):
    with pytest.raises(SystemExit):
        logo_trial.main(["--briefs", "nope"])


def test_logo_brief_is_sanitised():
    brief = {"id": "x", "business_name": 'Evil "Co"\n<script>', "industry": "Bakery", "style_card": "bogus",
             "colors": ["red", "#123456"], "services": ["A\tB"], "description": "d"}
    lb = logo_trial.logo_brief(brief)
    assert '"' not in lb.brand_name and "\n" not in lb.brand_name
    assert lb.image.palette == ("#123456",) and lb.image.style_card == "modern"
    assert lb.image.services == ("A B",)
    assert logo_trial.dir_slug("openai/gpt-4o.mini") == "openai_gpt-4o_mini"


def _fake_chat(payload, timeout=None):
    if "JSON object only" in payload["messages"][0]["content"]:
        return _reply(json.dumps({"concepts": CONCEPTS, "picked": [0, 3]}), cost=0.002)
    return _reply(GOOD)


def test_run_one_with_fakes_writes_inside_out_dir(tmp_path):
    brief = json.loads(logo_trial.DEFAULT_BRIEFS.read_text(encoding="utf-8"))["briefs"][0]
    r = logo_trial.run_one("openai/gpt-4o-mini", brief, tmp_path, n=2, qc_model="qc", min_score=3,
                           brand_name=None, idea=None, chat=_fake_chat, qc=FakeQc(True, False))
    assert r.status == "succeeded" and len(r.candidates) == 1 and len(r.rejected) == 1
    c = r.candidates[0]
    assert c["symbol_png"].startswith("openai_gpt-4o-mini/bakery/")
    assert (tmp_path / c["symbol_svg"]).is_file() and (tmp_path / c["lockup_dark_png"]).is_file()
    assert isinstance(c["audit_score"], int) and c["revised"] is False
    assert "notes" not in c["qc"] and "notes" not in r.rejected[0]["qc"]  # user-safe only
    assert r.rejected[0]["stage"] == "qc"
    assert r.cost_usd == pytest.approx(0.002 + 0.01 * 2 + 0.001 * 2)


def _results():
    xss = "<script>alert(1)</script>"
    return [logo_trial.TrialResult(
        model="m/one", brief_id="bakery", status="succeeded", latency_s=1.5, cost_usd=0.01,
        generation_calls=3, qc_calls=2, concepts=[f"concept {xss}"],
        candidates=[{"id": "t-1", "slot": 0, "concept": xss, "revised": True, "audit_score": 88,
                     "audit_findings": ["WARN [x] small"], "qc": {"checked": True, "score_1_5": 4},
                     "symbol_png": "m_one/bakery/t-1.png", "symbol_svg": "m_one/bakery/t-1.svg",
                     "lockup_light_png": "m_one/bakery/t-1-lockup-light.png", "lockup_dark_png": None}],
        rejected=[{"slot": 1, "attempt": 2, "stage": "audit", "reason": "audit score 40", "audit_score": 40}],
    )]


def test_report_has_sections_and_escapes_brief_text():
    briefs = [{"id": "bakery", "business_name": "<script>alert('b')</script>", "industry": "Bakery",
               "style_card": "elegant", "description": "<img src=x onerror=alert(1)>"}]
    page = logo_trial.render_report("20261202-000000", briefs, ["m/one"], _results())
    assert "<script>alert" not in page and "<img src=x" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    for expected in ("Export scores (CSV)", "Per model", "m/one", "symbol SVG", "audit 88", "revised",
                     "QC 4/5", "lockup dark: none", "stage audit", "m_one/bakery/t-1-lockup-light.png",
                     json.dumps(logo_trial.EXPORT_COLUMNS)):
        assert expected in page
    assert page.count("<script>") == 1  # only the report's own script


def test_csv_columns_and_rows(tmp_path):
    logo_trial.write_results(tmp_path, _results())
    with open(tmp_path / "results.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0]) == logo_trial.CSV_COLUMNS
    assert [r["kind"] for r in rows] == ["candidate", "rejected"]
    assert rows[0]["audit_score"] == "88" and rows[0]["qc_score"] == "4" and rows[0]["revised"] == "True"
    assert rows[1]["stage"] == "audit" and rows[1]["audit_score"] == "40"
    assert json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))[0]["model"] == "m/one"
    assert logo_trial.EXPORT_COLUMNS == ["id", "model", "brief", "slot", "score", "note"]
