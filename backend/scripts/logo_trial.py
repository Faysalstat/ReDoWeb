"""Phase 2 / T10.8 -- SVG logo engine trial (docs/phase2-implementation-plan.md, M10).

Runs the real SVG logo engine (app/ai/logo_svg/agent.run_svg_logo_batch:
concepts -> SVG build per concept -> sanitise -> audit -> one revision ->
render -> vision QC -> lockup + variants) on the made-up businesses in
scripts/fixtures/image_trial_briefs.json, for one or more text models, and
writes a scoring page. The point is to pick the `logo_model` on evidence
before the user gate (T10.6). Nothing here is imported by the app.

Run from backend/ (same as scripts.image_trial):

    # 1. Dry run (the default): prints the plan, call estimate and two sample prompts. No API calls, no files.
    python -m scripts.logo_trial --models openai/gpt-4o-mini,anthropic/claude-sonnet-4.5

    # 2. Small real run first, then the full run (both cost money)
    python -m scripts.logo_trial --briefs bakery,plumber --n 1 --run
    python -m scripts.logo_trial --models A,B --run

Output: storage_data/logo_trial/<run-id>/ (gitignored)
    report.html        per brief x model: the picked concepts, every candidate's symbol PNG + SVG,
                       audit score + findings, revised yes/no, QC verdict, light/dark lockups,
                       cost and latency; rejected candidates with their stage. Score each
                       candidate 1-5; "Export scores" downloads a CSV.
    results.csv/.json  one row per candidate or rejected slot
    plan.json          the arguments and the briefs used
    <model>/<brief>/   the candidate files the engine wrote

Costs real money with --run: per brief x model, one concepts call, one
build call per concept (n), up to n revisions and up to n vision QC calls.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import html
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from app.ai import image_agent, openrouter_client
from app.ai.brief_blueprint import STYLE_CARDS
from app.ai.image_agent import ImageBrief, sanitize_text
from app.ai.logo_svg import agent, prompts
from app.ai.logo_svg.audit import audit_svg
from app.config import get_settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIEFS = Path(__file__).resolve().parent / "fixtures" / "image_trial_briefs.json"
DEFAULT_MODEL = "openai/gpt-4o-mini"
# Bundled heading fonts (backend/assets/fonts/) per style card, so the
# lockups in the report show more than the Inter fallback.
TRIAL_FONTS = {"modern": "Inter", "minimal": "Inter", "bold": "Montserrat",
               "elegant": "Playfair Display", "playful": "Poppins"}
# Rough per-call price range for the plan (model-dependent; the real cost is in results.csv).
TEXT_CALL_USD = (0.001, 0.03)
QC_CALL_USD = (0.001, 0.01)
SAMPLE_CONCEPT = "(one of the concepts the model picked)"


# --- Briefs ------------------------------------------------------------------


def image_brief(brief: dict) -> ImageBrief:
    """The fixture brief as the engine's ImageBrief, sanitised the same way
    image_agent.brief_from_blueprint sanitises a wizard answer."""
    card_key = brief.get("style_card") if brief.get("style_card") in STYLE_CARDS else "modern"
    card = STYLE_CARDS[card_key]
    palette = image_agent._hex_colors(list(brief.get("colors") or [])) or image_agent._hex_colors(
        list(card["palette"].values()))
    services = tuple(s for s in (sanitize_text(x, image_agent.MAX_SERVICE_CHARS)
                                 for x in (brief.get("services") or [])[:image_agent.MAX_SERVICES]) if s)
    return ImageBrief(
        name=sanitize_text(brief.get("business_name"), image_agent.MAX_NAME_CHARS) or "the business",
        industry=sanitize_text(brief.get("industry"), image_agent.MAX_INDUSTRY_CHARS),
        description=sanitize_text(brief.get("description"), image_agent.MAX_DESCRIPTION_CHARS),
        services=services,
        palette=palette,
        style_card=card_key,
        mood=card["mood"],
        allow_people=False,
        heading_font=sanitize_text(brief.get("heading_font") or TRIAL_FONTS.get(card_key, "Inter"), 80),
    )


def logo_brief(brief: dict, *, brand_name: str | None = None, idea: str | None = None) -> prompts.LogoBrief:
    return prompts.make_logo_brief(
        image_brief(brief),
        brand_name=brand_name or brief.get("business_name"),
        logo_idea=idea if idea is not None else brief.get("logo_idea"),
        category=brief.get("industry"),
        audience=brief.get("audience"),
    )


def dir_slug(text: str) -> str:
    """A path segment image_agent.candidate_dir accepts ([A-Za-z0-9_-], <= 64)."""
    return (re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_") or "x")[:64]


# --- Run ---------------------------------------------------------------------


@dataclass
class TrialResult:
    model: str
    brief_id: str
    status: str = "failed"
    error: str | None = None
    latency_s: float = 0.0
    cost_usd: float | None = None
    generation_calls: int = 0
    qc_calls: int = 0
    concepts: list[str] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)


def candidate_row(candidate: image_agent.Candidate, out_dir: Path) -> dict:
    """One passing candidate for the report. The audit score is re-computed
    offline on the saved (already sanitised) SVG."""
    variants = candidate.variants or {}
    audit = None
    svg_rel = variants.get("symbol_svg")
    if svg_rel and (out_dir / svg_rel).is_file():
        audit = audit_svg((out_dir / svg_rel).read_text(encoding="utf-8"))
    return {
        "id": candidate.id, "slot": candidate.slot, "concept": candidate.concept or "",
        "revised": candidate.attempt == 2,
        "audit_score": audit.score if audit else None, "audit_findings": audit.findings if audit else [],
        "qc": image_agent.user_safe_qc(candidate.qc),
        **{k: variants.get(k) for k in ("symbol_png", "symbol_svg", "lockup_light_png", "lockup_dark_png")},
    }


def run_one(model: str, brief: dict, out_dir: Path, *, n: int, qc_model: str, min_score: int,
            brand_name: str | None, idea: str | None, chat=None, qc=None) -> TrialResult:
    result = TrialResult(model=model, brief_id=brief["id"])
    started = time.monotonic()
    try:
        batch = agent.run_svg_logo_batch(
            logo_brief(brief, brand_name=brand_name, idea=idea), n=n, model=model, qc_model=qc_model,
            min_score=min_score, project_root=out_dir, rel_dir=f"{dir_slug(model)}/{dir_slug(brief['id'])}",
            id_prefix="t", chat=chat or openrouter_client.chat_completion, qc=qc or image_agent.qc_candidate,
        )
    except Exception as exc:  # noqa: BLE001 -- record and keep the trial going
        result.error = f"{type(exc).__name__}: {str(exc)[:300]}"
        result.latency_s = round(time.monotonic() - started, 2)
        return result
    result.latency_s = round(time.monotonic() - started, 2)
    result.status, result.error = batch.status, batch.error
    costs = [c for c in (batch.generation_usage.get("cost"), batch.qc_usage.get("cost")) if c is not None]
    result.cost_usd = round(sum(costs), 6) if costs else None
    result.generation_calls, result.qc_calls = batch.generation_calls, batch.qc_calls
    result.concepts = list(batch.concepts)
    result.candidates = [candidate_row(c, out_dir) for c in batch.candidates]
    result.rejected = [safe_rejected(r) for r in batch.rejected]
    return result


def safe_rejected(entry: dict) -> dict:
    """A rejected slot with its QC verdict reduced to the user-safe fields."""
    out = dict(entry)
    if "qc" in out:
        out["qc"] = image_agent.user_safe_qc(out["qc"])
    return out


# --- Results files -----------------------------------------------------------

CSV_COLUMNS = ["model", "brief_id", "kind", "slot", "revised", "stage", "reason", "concept", "audit_score",
               "qc_checked", "qc_score", "symbol_png", "symbol_svg", "lockup_light_png", "lockup_dark_png",
               "batch_status", "batch_latency_s", "batch_cost_usd"]
EXPORT_COLUMNS = ["id", "model", "brief", "slot", "score", "note"]


def csv_rows(results: list[TrialResult]) -> list[dict]:
    rows: list[dict] = []
    for r in results:
        batch = {"model": r.model, "brief_id": r.brief_id, "batch_status": r.status,
                 "batch_latency_s": r.latency_s, "batch_cost_usd": r.cost_usd}
        for c in r.candidates:
            rows.append({**batch, "kind": "candidate", "slot": c["slot"], "revised": c["revised"],
                         "concept": c["concept"], "audit_score": c["audit_score"],
                         "qc_checked": c["qc"].get("checked"), "qc_score": c["qc"].get("score_1_5"),
                         **{k: c.get(k) for k in ("symbol_png", "symbol_svg", "lockup_light_png", "lockup_dark_png")}})
        for x in r.rejected:
            rows.append({**batch, "kind": "rejected", "slot": x.get("slot"), "revised": x.get("attempt") == 2,
                         "stage": x.get("stage"), "reason": x.get("reason"), "audit_score": x.get("audit_score"),
                         "qc_score": (x.get("qc") or {}).get("score_1_5")})
        if not r.candidates and not r.rejected:
            rows.append({**batch, "kind": "batch", "reason": r.error})
    return [{col: row.get(col) for col in CSV_COLUMNS} for row in rows]


def write_results(out_dir: Path, results: list[TrialResult]) -> None:
    (out_dir / "results.json").write_text(json.dumps([asdict(r) for r in results], indent=2), encoding="utf-8")
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(csv_rows(results))


# --- Report ------------------------------------------------------------------

REPORT_CSS = """
:root{--bg:#f7f7f8;--card:#fff;--fg:#111;--muted:#666;--line:#e3e3e6;--accent:#6d4aff}
@media (prefers-color-scheme:dark){:root{--bg:#121316;--card:#1b1d22;--fg:#eee;--muted:#9a9aa3;--line:#2c2f36;--accent:#9b85ff}}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;padding:16px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 6px}h3{font-size:14px;margin:14px 0 6px;color:var(--muted)}
.bar{position:sticky;top:0;background:var(--bg);padding:8px 0;z-index:2;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
button{background:var(--accent);color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer}
.brief{color:var(--muted);max-width:900px}ol{margin:4px 0 8px;color:var(--muted)}
.row{display:flex;gap:10px;overflow-x:auto;padding-bottom:6px}
.cell{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px;min-width:240px;max-width:300px;flex:0 0 auto}
.cell img{width:100%;height:auto;display:block;border-radius:4px;background:repeating-conic-gradient(#ccc 0 25%,#fff 0 50%) 0 0/16px 16px}
.cell img.dark{background:#111}.meta{font-size:12px;color:var(--muted);margin:6px 0}
.bad{color:#d33}.cell select,.cell input{width:100%;margin-top:4px;box-sizing:border-box}
.err{font-size:12px;color:#d33;word-break:break-word}
"""

REPORT_JS = """
const KEY='logo-trial-scores:'+document.body.dataset.run;
function load(){try{return JSON.parse(localStorage.getItem(KEY)||'{}')}catch(e){return {}}}
function save(s){try{localStorage.setItem(KEY,JSON.stringify(s))}catch(e){}}
const scores=load();
document.querySelectorAll('[data-id]').forEach(el=>{
  const id=el.dataset.id, sel=el.querySelector('select'), note=el.querySelector('input');
  if(scores[id]){sel.value=scores[id].score||'';note.value=scores[id].note||''}
  const upd=()=>{scores[id]={score:sel.value,note:note.value};save(scores);count()};
  sel.addEventListener('change',upd);note.addEventListener('input',upd);
});
function count(){const n=Object.values(scores).filter(s=>s.score).length;document.getElementById('scored').textContent=n+' scored'}
count();
document.getElementById('export').addEventListener('click',()=>{
  const rows=[__COLUMNS__];
  document.querySelectorAll('[data-id]').forEach(el=>{const s=scores[el.dataset.id]||{};
    rows.push([el.dataset.id,el.dataset.model,el.dataset.brief,el.dataset.slot,s.score||'',(s.note||'').replace(/"/g,'""')])});
  const csv=rows.map(r=>r.map(v=>'"'+v+'"').join(',')).join('\\n');
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));
  a.download='logo-trial-scores.csv';a.click();
});
""".replace("__COLUMNS__", json.dumps(EXPORT_COLUMNS))


def _img(path: str | None, label: str, cls: str = "") -> str:
    if not path:
        return f"<div class='meta'>{html.escape(label)}: none</div>"
    p = html.escape(path)
    return f"<a href='{p}' target='_blank'><img loading='lazy' class='{cls}' src='{p}' alt='{html.escape(label)}'></a>"


def render_report(run_id: str, briefs: list[dict], models: list[str], results: list[TrialResult]) -> str:
    esc = html.escape
    by_key = {(r.brief_id, r.model): r for r in results}
    parts = [f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>Logo trial</title><style>{REPORT_CSS}</style></head><body data-run='{esc(run_id)}'>",
             f"<div class='bar'><h1>Logo trial {esc(run_id)}</h1><button id='export'>Export scores (CSV)</button><span id='scored'></span></div>",
             "<p class='brief'>Score each candidate 1–5 for real-website usefulness (3 = acceptable). Scores save in this browser. "
             "Audit scores are re-computed on the saved SVG; QC shows the user-safe verdict only.</p>",
             "<h2>Per model</h2><div class='row'>"]
    for m in models:
        rs = [r for r in results if r.model == m]
        passed = sum(len(r.candidates) for r in rs)
        cost = sum(r.cost_usd or 0 for r in rs)
        avg = sum(r.latency_s for r in rs) / len(rs) if rs else 0
        parts.append(f"<div class='cell'><b>{esc(m)}</b><div class='meta'>{passed} passed · "
                     f"{sum(len(r.rejected) for r in rs)} rejected<br>total ${cost:.3f} · avg {avg:.1f}s per brief</div></div>")
    parts.append("</div>")
    for brief in briefs:
        parts.append(f"<h2>{esc(str(brief.get('business_name', '')))} <small>({esc(str(brief['id']))})</small></h2>"
                     f"<p class='brief'>{esc(str(brief.get('industry', '')))} · style <b>{esc(str(brief.get('style_card', '')))}</b>"
                     f"<br>{esc(str(brief.get('description', '')))}</p>")
        for model in models:
            r = by_key.get((brief["id"], model))
            if r is None:
                continue
            cost = f" · ${r.cost_usd:.4f}" if r.cost_usd is not None else ""
            parts.append(f"<h3>{esc(model)} — {esc(r.status)} · {r.latency_s}s{cost} · "
                         f"{r.generation_calls} text + {r.qc_calls} QC calls</h3>")
            if r.error:
                parts.append(f"<div class='err'>✗ {esc(r.error)}</div>")
            if r.concepts:
                parts.append("<ol>" + "".join(f"<li>{esc(c)}</li>" for c in r.concepts) + "</ol>")
            parts.append("<div class='row'>")
            for c in r.candidates:
                cid = f"{dir_slug(model)}|{r.brief_id}|{c['slot']}"
                qc = c["qc"]
                parts.append(f"<div class='cell' data-id='{esc(cid)}' data-model='{esc(model)}' "
                             f"data-brief='{esc(r.brief_id)}' data-slot='{c['slot']}'>")
                parts.append(_img(c.get("symbol_png"), "symbol"))
                if c.get("symbol_svg"):
                    parts.append(f"<div class='meta'><a href='{esc(c['symbol_svg'])}' target='_blank'>symbol SVG</a></div>")
                parts.append(_img(c.get("lockup_light_png"), "lockup light"))
                parts.append(_img(c.get("lockup_dark_png"), "lockup dark", "dark"))
                verdict = "QC " + (f"{qc.get('score_1_5')}/5" if qc.get("checked") else "not checked")
                flags = [k.replace("has_", "QC: ") for k in ("has_text", "has_watermark", "has_artifacts") if qc.get(k)]
                parts.append(f"<div class='meta'>{esc(c['concept'])}<br>audit {c['audit_score']} · "
                             f"{'revised' if c['revised'] else 'first try'} · {esc(verdict)}"
                             + "".join(f"<br><span class=bad>⚠ {esc(f)}</span>" for f in flags + c["audit_findings"])
                             + "</div>")
                parts.append("<select><option value=''>score…</option>" + "".join(f"<option>{i}</option>" for i in range(1, 6))
                             + "</select><input placeholder='note'></div>")
            for x in r.rejected:
                detail = f"slot {x.get('slot')} · attempt {x.get('attempt')} · stage {x.get('stage')}"
                parts.append(f"<div class='cell'><div class='err'>✗ {esc(detail)}<br>{esc(str(x.get('reason', '')))}</div></div>")
            parts.append("</div>")
    parts.append(f"<script>{REPORT_JS}</script></body></html>")
    return "".join(parts)


# --- Plan / main ---------------------------------------------------------------


def print_plan(briefs: list[dict], models: list[str], n: int, qc_model: str, brand_name: str | None,
               idea: str | None) -> None:
    pairs = len(models) * len(briefs)
    text_min, text_max = pairs * (1 + n), pairs * (1 + 2 * n)
    qc_max = pairs * n
    low = text_min * TEXT_CALL_USD[0]
    high = text_max * TEXT_CALL_USD[1] + qc_max * QC_CALL_USD[1]
    print(f"Plan: {len(models)} model(s) {models} x {len(briefs)} brief(s), n={n}, QC model {qc_model}")
    print(f"Calls: {text_min}-{text_max} text calls (1 concepts + {n} builds + up to {n} revisions per brief x model)"
          f" + up to {qc_max} vision QC calls")
    print(f"Rough cost: ${low:.3f}-${high:.2f} (model-dependent; real cost per batch lands in results.csv)")
    sample = logo_brief(briefs[0], brand_name=brand_name, idea=idea)
    for title, messages in (("concepts prompt", prompts.concepts_messages(sample, n)),
                            ("build prompt", prompts.build_messages(sample, SAMPLE_CONCEPT))):
        print(f"\n[{briefs[0]['id']} / {title}]")
        for message in messages:
            print(f"--- {message['role']} ---\n{message['content']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 T10.8 SVG logo trial (dry run unless --run).")
    parser.add_argument("--models", default="", help=f"comma-separated logo text models (default: --tier's logo model, else {DEFAULT_MODEL})")
    parser.add_argument("--tier", default=None, help="use this tier's configured logo model as the default (reads the DB)")
    parser.add_argument("--qc-model", default=None, help="vision QC model (default: config image_qc_model, else vision_model)")
    parser.add_argument("--briefs", default="all", help="comma-separated brief ids from the fixture, or 'all'")
    parser.add_argument("--briefs-file", default=str(DEFAULT_BRIEFS))
    parser.add_argument("--n", type=int, default=3, help="concepts / candidates per brief (default 3)")
    parser.add_argument("--min-score", type=int, default=None, help="QC pass score 1-5 (default: config)")
    parser.add_argument("--brand-name-override", default=None, help="draw this brand name for every brief")
    parser.add_argument("--idea", default=None, help="owner's logo idea for every brief")
    parser.add_argument("--concurrency", type=int, default=2, help="brief x model batches in parallel (each runs n builds)")
    parser.add_argument("--run", action="store_true", help="actually call the API (costs money)")
    args = parser.parse_args(argv)

    if args.n < 1:
        parser.error("--n must be at least 1")
    settings = get_settings()
    min_score = args.min_score or settings.image_qc_min_score_default
    if not 1 <= min_score <= 5:
        parser.error("--min-score must be 1-5")
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if not models:
        if args.tier:
            from app.services import model_config_service
            models = [model_config_service.get_logo_model(args.tier)]
        else:
            models = [DEFAULT_MODEL]
    qc_model = args.qc_model or settings.image_qc_model or settings.vision_model

    all_briefs = json.loads(Path(args.briefs_file).read_text(encoding="utf-8"))["briefs"]
    if args.briefs == "all":
        briefs = all_briefs
    else:
        wanted = [b.strip() for b in args.briefs.split(",") if b.strip()]
        known = {b["id"]: b for b in all_briefs}
        missing = [w for w in wanted if w not in known]
        if missing:
            parser.error(f"unknown brief ids: {', '.join(missing)} (known: {', '.join(known)})")
        briefs = [known[w] for w in wanted]
    if not briefs:
        parser.error("no briefs selected")

    print_plan(briefs, models, args.n, qc_model, args.brand_name_override, args.idea)
    if not args.run:
        print("\nDry run only. Add --run to call the API (costs money).")
        return 0

    if not settings.openrouter_api_key:
        print("REDOWEBS_OPENROUTER_API_KEY is not set in backend/.env", file=sys.stderr)
        return 1
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = (BACKEND_ROOT / settings.storage_root / "logo_trial" / run_id).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "plan.json").write_text(json.dumps({"args": vars(args), "models": models, "qc_model": qc_model,
                                                   "briefs": briefs}, indent=2), encoding="utf-8")
    print(f"\nWriting to {out_dir}")

    jobs = [(m, b) for m in models for b in briefs]
    results: list[TrialResult] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futures = [pool.submit(run_one, m, b, out_dir, n=args.n, qc_model=qc_model, min_score=min_score,
                               brand_name=args.brand_name_override, idea=args.idea) for m, b in jobs]
        for done, future in enumerate(concurrent.futures.as_completed(futures), start=1):
            r = future.result()
            results.append(r)
            print(f"  [{done}/{len(jobs)}] {r.model} {r.brief_id} {r.latency_s}s {r.status}: "
                  f"{len(r.candidates)} passed, {len(r.rejected)} rejected")
    order = {(m, b["id"]): i for i, (m, b) in enumerate(jobs)}
    results.sort(key=lambda r: order[(r.model, r.brief_id)])
    write_results(out_dir, results)
    (out_dir / "report.html").write_text(render_report(run_id, briefs, models, results), encoding="utf-8")
    cost = sum(r.cost_usd or 0 for r in results)
    print(f"\nDone: {sum(len(r.candidates) for r in results)} candidates, reported cost ${cost:.3f}. "
          f"Open {out_dir / 'report.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
