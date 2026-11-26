"""Phase 2 / M0 -- image-model trial (docs/phase2-implementation-plan.md).

Generates logo, hero and section-image candidates for a set of made-up
business briefs across one or more OpenRouter image models, then writes a
scoring page (report.html) plus per-call latency/cost data. The point is to
pick the default `image_model` and settle the prompt wording on evidence
before the real image agent (M2) is built. Nothing here is imported by the
app; the prompt builders below are the drafts M2 will move into
app/ai/image_agent.py.

Run from backend/ (same as scripts.promote_admin):

    # 1. See which OpenRouter models can output images (free, no key needed)
    python -m scripts.image_trial --list-models

    # 2. Dry run (the default): prints the plan, call count and prompts. No API calls.
    python -m scripts.image_trial --models google/gemini-3.1-flash-image,google/gemini-2.5-flash-image,openai/gpt-5-image-mini

    # 3. Small real run first (2 briefs, 1 model, logos only), then the full run
    python -m scripts.image_trial --models google/gemini-3.1-flash-image --briefs bakery,plumber --roles logo --n 2 --run
    python -m scripts.image_trial --models A,B,C --run --qc

Output: storage_data/image_trial/<run-id>/ (gitignored)
    report.html          open in a browser, score each image 1-5, "Export scores" downloads a CSV
    results.csv/.json    one row per image call: model, brief, role, latency, cost, size, checks
    response_shapes.json the raw OpenRouter response structure per model (base64 stripped) --
                         M2's response parser is written against this
    plan.json            the exact prompts used

Costs real money when run with --run: every image is one paid call. The
dry run prints the call count; check it before adding --run.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import concurrent.futures
import csv
import html
import io
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import httpx
from PIL import Image

from app.ai.errors import OpenRouterError
from app.ai.openrouter_client import chat_completion, vision_json_chat
from app.config import get_settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIEFS = Path(__file__).resolve().parent / "fixtures" / "image_trial_briefs.json"

# --- Draft prompt building (moves to app/ai/image_agent.py in M2) -----------

STYLE_CARDS: dict[str, dict[str, str]] = {
    "modern": {
        "mood": "modern, confident, clean",
        "photo": "contemporary editorial photography, crisp natural light, clean uncluttered backgrounds",
        "palette": "#2563EB, #0F172A",
    },
    "minimal": {
        "mood": "minimal, calm, quiet",
        "photo": "minimal photography, soft diffused daylight, lots of negative space, muted tones",
        "palette": "#111827, #E5E7EB",
    },
    "bold": {
        "mood": "bold, energetic, high-contrast",
        "photo": "punchy high-contrast photography, strong directional light, saturated colour accents",
        "palette": "#DC2626, #111827",
    },
    "elegant": {
        "mood": "elegant, refined, warm",
        "photo": "refined warm photography, soft golden light, shallow depth of field, tasteful styling",
        "palette": "#1F2937, #B08D57",
    },
    "playful": {
        "mood": "playful, friendly, cheerful",
        "photo": "bright cheerful photography, soft even light, colourful but tidy compositions",
        "palette": "#F97316, #22C55E",
    },
}

ROLE_ASPECT = {"logo": "1:1", "hero": "16:9", "section": "4:3"}

SAFETY_CLAUSE = (
    "Original design that does not resemble any existing brand, logo or trademark. "
    "No watermark, no signature."
)
NO_TEXT_CLAUSE = "Absolutely no text, letters, words, numbers, signage or logos anywhere in the image."
NO_PEOPLE_CLAUSE = (
    "No people, faces or hands -- show the place, objects, tools, products or environment instead."
)


def palette_for(brief: dict) -> str:
    colors = [c for c in brief.get("colors") or [] if c]
    return ", ".join(colors) if colors else STYLE_CARDS[brief["style_card"]]["palette"]


def build_style_block(brief: dict) -> str:
    card = STYLE_CARDS[brief["style_card"]]
    return f"{card['photo']}; colour accents in {palette_for(brief)}; overall mood {card['mood']}"


def build_prompt(role: str, brief: dict, *, allow_people: bool, subject: str | None = None) -> str:
    name, industry, description = brief["business_name"], brief["industry"], brief["description"]
    people = "" if allow_people else f" {NO_PEOPLE_CLAUSE}"
    if role == "logo":
        card = STYLE_CARDS[brief["style_card"]]
        return (
            f"Design an original logo symbol for \"{name}\", a {industry.lower()} business: {description} "
            f"Mood: {card['mood']}. Use at most two flat colours from this palette: {palette_for(brief)}. "
            "A simple, memorable, flat vector-style pictorial or abstract mark that still reads at favicon size. "
            "Centered, with generous empty margin on all sides, on a solid pure white (#FFFFFF) background. "
            "No text, no letters, no initials, no numbers. "
            "No shadows, no gradients, no texture, no 3D effects, no mockup, no frame. "
            f"{SAFETY_CLAUSE} Square image."
        )
    if role == "hero":
        return (
            f"A wide website hero image for \"{name}\", a {industry.lower()} business: {description} "
            f"Style: {build_style_block(brief)}. "
            "Composition: main subject on the right third, calm uncluttered space on the left for a headline overlay. "
            f"High quality, realistic, professional. {NO_TEXT_CLAUSE}{people} {SAFETY_CLAUSE} Landscape 16:9."
        )
    if role == "section":
        return (
            f"A website section image illustrating \"{subject}\" for \"{name}\", a {industry.lower()} business. "
            f"Style: {build_style_block(brief)}. "
            "One clear subject, simple background, consistent with a professional small-business website. "
            f"{NO_TEXT_CLAUSE}{people} {SAFETY_CLAUSE} Landscape 4:3."
        )
    raise ValueError(f"unknown role {role!r}")


# --- Draft quality-check prompt (moves to app/ai/image_agent.py in M2) ------

QC_SYSTEM_PROMPT = """You are checking one AI-generated image for a small-business website.
Reply with a JSON object only, exactly these keys:
{"has_text": bool, "has_watermark": bool, "has_artifacts": bool, "matches_brief": bool,
 "background_is_plain": bool, "score_1_5": int, "notes": str}
- has_text: any letters, words, numbers or pseudo-text visible anywhere (including garbled text).
- has_watermark: any watermark, signature or stock-photo mark.
- has_artifacts: visible AI errors (warped objects, extra fingers, melted shapes, broken geometry).
- matches_brief: the image fits the role and business described.
- background_is_plain: for a logo, the background is one flat plain colour; for other roles, true.
- score_1_5: overall usefulness on a real website (1 unusable, 3 acceptable, 5 excellent).
- notes: at most one short sentence."""


def qc_user_text(role: str, brief: dict) -> str:
    return (
        f"Role: {role}. Business: {brief['business_name']} ({brief['industry']}): {brief['description']} "
        f"Requested style: {STYLE_CARDS[brief['style_card']]['mood']}."
    )


# --- OpenRouter image call ---------------------------------------------------

_DATA_URL_RE = re.compile(r"data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)")


def extract_images(data: dict) -> list[tuple[bytes, str]]:
    """Pulls every image out of a chat-completions response. Checks the
    documented `message.images[].image_url.url` shape first, then content
    parts and data URLs inside text, because models differ. M2 narrows this
    to whatever response_shapes.json shows the chosen model really returns."""
    found: list[tuple[bytes, str]] = []

    def add_data_url(url: str) -> None:
        match = _DATA_URL_RE.match(url or "")
        if not match:
            return
        try:
            found.append((base64.b64decode(re.sub(r"\s", "", match.group(2))), match.group(1)))
        except (binascii.Error, ValueError):
            pass

    for choice in data.get("choices") or []:
        message = choice.get("message") or {}
        for item in message.get("images") or []:
            url = (item.get("image_url") or {}).get("url") if isinstance(item, dict) else None
            add_data_url(url or "")
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in ("image_url", "output_image"):
                    add_data_url((part.get("image_url") or {}).get("url") or part.get("url") or "")
        elif isinstance(content, str) and not found:
            for match in _DATA_URL_RE.finditer(content):
                add_data_url(match.group(0))
    return found


def describe_shape(value, depth: int = 0):
    """The response with long strings (base64) replaced by their length, so
    the real structure can be read and committed to a doc."""
    if depth > 8:
        return "..."
    if isinstance(value, dict):
        return {k: describe_shape(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [describe_shape(v, depth + 1) for v in value[:5]]
    if isinstance(value, str) and len(value) > 160:
        return f"<str len={len(value)} starts={value[:40]!r}>"
    return value


@dataclass
class CallResult:
    model: str
    brief_id: str
    role: str
    index: int
    subject: str | None
    prompt: str
    ok: bool = False
    error: str | None = None
    finish_reason: str | None = None
    text_reply: str | None = None
    latency_s: float = 0.0
    cost_usd: float | None = None
    images_returned: int = 0
    file: str | None = None
    width: int | None = None
    height: int | None = None
    ratio_requested: str = ""
    ratio_actual: float | None = None
    mode: str | None = None
    border_white_share: float | None = None
    qc: dict = field(default_factory=dict)


def border_white_share(img: Image.Image) -> float:
    """Share of edge pixels that are near-white -- tells us whether the cheap
    threshold background removal planned for M2 will work on this model's logos."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    step = max(1, min(w, h) // 128)
    pixels = []
    for x in range(0, w, step):
        pixels += [rgb.getpixel((x, 0)), rgb.getpixel((x, h - 1))]
    for y in range(0, h, step):
        pixels += [rgb.getpixel((0, y)), rgb.getpixel((w - 1, y))]
    white = sum(1 for r, g, b in pixels if min(r, g, b) >= 240)
    return round(white / len(pixels), 3) if pixels else 0.0


def generate_one(job: CallResult, out_dir: Path, *, use_image_config: bool, timeout: float, shapes: dict) -> CallResult:
    payload: dict = {
        "model": job.model,
        "messages": [{"role": "user", "content": job.prompt}],
        "modalities": ["image", "text"],
        "usage": {"include": True},
    }
    if use_image_config:
        payload["image_config"] = {"aspect_ratio": job.ratio_requested}

    started = time.monotonic()
    try:
        data = chat_completion(payload, timeout=timeout)
    except OpenRouterError as exc:
        job.latency_s = round(time.monotonic() - started, 2)
        job.error = str(exc)[:500]
        return job
    job.latency_s = round(time.monotonic() - started, 2)

    shapes.setdefault(job.model, describe_shape(data))
    usage = data.get("usage") or {}
    job.cost_usd = usage.get("cost")
    choice = (data.get("choices") or [{}])[0]
    job.finish_reason = choice.get("finish_reason")
    content = (choice.get("message") or {}).get("content")
    if isinstance(content, str) and content.strip():
        job.text_reply = content.strip()[:300]

    images = extract_images(data)
    job.images_returned = len(images)
    if not images:
        job.error = "no image in response (refusal, filter, or unexpected shape -- see response_shapes.json)"
        return job

    raw, mime = images[0]
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            job.width, job.height, job.mode = img.width, img.height, img.mode
            job.ratio_actual = round(img.width / img.height, 3) if img.height else None
            if job.role == "logo":
                job.border_white_share = border_white_share(img)
    except Exception as exc:  # noqa: BLE001 -- record any decode failure, keep the run going
        job.error = f"image could not be decoded: {exc}"
        return job

    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime, "png")
    rel = Path(safe_name(job.model)) / job.brief_id / f"{job.role}-{job.index}.{ext}"
    (out_dir / rel).parent.mkdir(parents=True, exist_ok=True)
    (out_dir / rel).write_bytes(raw)
    job.file = rel.as_posix()
    job.ok = True
    return job


def run_qc(job: CallResult, out_dir: Path, brief: dict, qc_model: str) -> CallResult:
    try:
        parsed, usage = vision_json_chat(QC_SYSTEM_PROMPT, qc_user_text(job.role, brief), [out_dir / job.file], model=qc_model)
        job.qc = {k: parsed.get(k) for k in ("has_text", "has_watermark", "has_artifacts", "matches_brief", "background_is_plain", "score_1_5", "notes")}
        job.qc["cost_usd"] = usage.get("cost")
    except OpenRouterError as exc:
        job.qc = {"error": str(exc)[:300]}
    return job


def safe_name(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model)


# --- Plan --------------------------------------------------------------------


def build_jobs(briefs: list[dict], models: list[str], roles: list[str], n: int, sections: int, allow_people: bool) -> list[CallResult]:
    jobs: list[CallResult] = []
    for model in models:
        for brief in briefs:
            for role in roles:
                if role == "section":
                    for i, subject in enumerate((brief.get("services") or [])[:sections], start=1):
                        jobs.append(CallResult(model, brief["id"], role, i, subject,
                                               build_prompt(role, brief, allow_people=allow_people, subject=subject),
                                               ratio_requested=ROLE_ASPECT[role]))
                else:
                    prompt = build_prompt(role, brief, allow_people=allow_people)
                    for i in range(1, n + 1):
                        jobs.append(CallResult(model, brief["id"], role, i, None, prompt, ratio_requested=ROLE_ASPECT[role]))
    return jobs


def list_image_models() -> None:
    settings = get_settings()
    response = httpx.get(f"{settings.openrouter_base_url}/models", timeout=30)
    response.raise_for_status()
    rows = []
    for model in response.json().get("data", []):
        outputs = (model.get("architecture") or {}).get("output_modalities") or []
        if "image" in outputs:
            pricing = model.get("pricing") or {}
            rows.append((model["id"], pricing.get("image", "?"), pricing.get("completion", "?")))
    if not rows:
        print("No image-output models found (the /models response shape may have changed).")
        return
    # Per-token list prices only; the real cost of one generated image is in
    # the trial's results.csv (usage.cost reported per call).
    print(f"{'model id':55} {'img-in/token':>14} {'out/token':>14}")
    for model_id, image_price, completion in sorted(rows):
        print(f"{model_id:55} {image_price!s:>14} {completion!s:>14}")


# --- Report ------------------------------------------------------------------

REPORT_CSS = """
:root{--bg:#f7f7f8;--card:#fff;--fg:#111;--muted:#666;--line:#e3e3e6;--accent:#6d4aff}
@media (prefers-color-scheme:dark){:root{--bg:#121316;--card:#1b1d22;--fg:#eee;--muted:#9a9aa3;--line:#2c2f36;--accent:#9b85ff}}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;padding:16px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 6px}h3{font-size:14px;margin:14px 0 6px;color:var(--muted)}
.bar{position:sticky;top:0;background:var(--bg);padding:8px 0;z-index:2;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
button{background:var(--accent);color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer}
.brief{color:var(--muted);max-width:900px}
.row{display:flex;gap:10px;overflow-x:auto;padding-bottom:6px}
.cell{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px;min-width:220px;max-width:260px;flex:0 0 auto}
.cell img{width:100%;height:auto;display:block;border-radius:4px;background:repeating-conic-gradient(#ccc 0 25%,#fff 0 50%) 0 0/16px 16px}
.meta{font-size:12px;color:var(--muted);margin:6px 0}
.bad{color:#d33}.cell select,.cell input{width:100%;margin-top:4px;box-sizing:border-box}
.err{font-size:12px;color:#d33;word-break:break-word}
"""

REPORT_JS = """
const KEY='image-trial-scores:'+document.body.dataset.run;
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
  const rows=[['id','model','brief','role','index','score','note']];
  document.querySelectorAll('[data-id]').forEach(el=>{const s=scores[el.dataset.id]||{};
    rows.push([el.dataset.id,el.dataset.model,el.dataset.brief,el.dataset.role,el.dataset.index,s.score||'',(s.note||'').replace(/"/g,'""')])});
  const csv=rows.map(r=>r.map(v=>'"'+v+'"').join(',')).join('\\n');
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));
  a.download='image-trial-scores.csv';a.click();
});
"""


def write_report(out_dir: Path, run_id: str, briefs: list[dict], models: list[str], roles: list[str], results: list[CallResult]) -> None:
    esc = html.escape
    by_key: dict[tuple, list[CallResult]] = {}
    for r in results:
        by_key.setdefault((r.brief_id, r.role, r.model), []).append(r)

    parts = [f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>Image trial</title><style>{REPORT_CSS}</style></head><body data-run='{esc(run_id)}'>",
             f"<div class='bar'><h1>Image trial {esc(run_id)}</h1><button id='export'>Export scores (CSV)</button><span id='scored'></span></div>",
             "<p class='brief'>Score each image 1–5 for real-website usefulness (3 = acceptable). Scores save in this browser. "
             "Logos are shown on a checkerboard so a white background is visible. ⚠ marks show automatic checks.</p>"]
    totals = {m: {"ok": 0, "fail": 0, "cost": 0.0, "lat": []} for m in models}
    for r in results:
        t = totals[r.model]
        t["ok" if r.ok else "fail"] += 1
        t["cost"] += r.cost_usd or 0.0
        t["lat"].append(r.latency_s)
    parts.append("<h2>Per model</h2><div class='row'>")
    for m, t in totals.items():
        avg = sum(t["lat"]) / len(t["lat"]) if t["lat"] else 0
        parts.append(f"<div class='cell'><b>{esc(m)}</b><div class='meta'>{t['ok']} ok · {t['fail']} failed<br>"
                     f"total ${t['cost']:.3f} · avg {avg:.1f}s</div></div>")
    parts.append("</div>")

    for brief in briefs:
        parts.append(f"<h2>{esc(brief['business_name'])} <small>({esc(brief['id'])})</small></h2>"
                     f"<p class='brief'>{esc(brief['industry'])} · style <b>{esc(brief['style_card'])}</b> · colours {esc(palette_for(brief))}<br>{esc(brief['description'])}</p>")
        for role in roles:
            for model in models:
                items = by_key.get((brief["id"], role, model), [])
                if not items:
                    continue
                parts.append(f"<h3>{esc(role)} — {esc(model)}</h3><div class='row'>")
                for r in items:
                    rid = f"{safe_name(r.model)}|{r.brief_id}|{r.role}|{r.index}"
                    parts.append(f"<div class='cell' data-id='{esc(rid)}' data-model='{esc(r.model)}' data-brief='{esc(r.brief_id)}' data-role='{esc(r.role)}' data-index='{r.index}'>")
                    if r.ok:
                        parts.append(f"<a href='{esc(r.file)}' target='_blank'><img loading='lazy' src='{esc(r.file)}' alt='{esc(role)} {r.index}'></a>")
                        flags = []
                        if r.ratio_actual and abs(r.ratio_actual - _ratio(r.ratio_requested)) > 0.05:
                            flags.append(f"ratio {r.ratio_actual} ≠ {r.ratio_requested}")
                        if r.role == "logo" and r.border_white_share is not None and r.border_white_share < 0.9:
                            flags.append(f"edges only {int(r.border_white_share * 100)}% white")
                        for k in ("has_text", "has_watermark", "has_artifacts"):
                            if r.qc.get(k):
                                flags.append(k.replace("has_", "QC: "))
                        meta = f"{r.width}×{r.height} · {r.latency_s}s" + (f" · ${r.cost_usd:.4f}" if r.cost_usd is not None else "")
                        if r.qc.get("score_1_5") is not None:
                            meta += f" · QC {r.qc['score_1_5']}/5"
                        parts.append(f"<div class='meta'>{esc(meta)}{''.join(f'<br><span class=bad>⚠ {esc(f)}</span>' for f in flags)}"
                                     f"{'<br>' + esc(r.subject) if r.subject else ''}</div>")
                    else:
                        parts.append(f"<div class='err'>✗ {esc(r.error or 'failed')}{('<br>reply: ' + esc(r.text_reply)) if r.text_reply else ''}</div>")
                    parts.append("<select><option value=''>score…</option>" + "".join(f"<option>{i}</option>" for i in range(1, 6)) +
                                 "</select><input placeholder='note'></div>")
                parts.append("</div>")
    parts.append(f"<script>{REPORT_JS}</script></body></html>")
    (out_dir / "report.html").write_text("".join(parts), encoding="utf-8")


def _ratio(text: str) -> float:
    a, b = text.split(":")
    return int(a) / int(b)


# --- Main --------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 M0 image-model trial (dry run unless --run).")
    parser.add_argument("--list-models", action="store_true", help="list OpenRouter models that output images, then exit")
    parser.add_argument("--models", default="", help="comma-separated OpenRouter model ids")
    parser.add_argument("--briefs", default="all", help="comma-separated brief ids from the fixture, or 'all'")
    parser.add_argument("--briefs-file", default=str(DEFAULT_BRIEFS))
    parser.add_argument("--roles", default="logo,hero,section", help="any of logo,hero,section")
    parser.add_argument("--n", type=int, default=4, help="candidates per logo/hero (default 4)")
    parser.add_argument("--sections", type=int, default=2, help="section images per brief (default 2)")
    parser.add_argument("--allow-people", action="store_true", help="drop the no-people clause (to compare)")
    parser.add_argument("--no-image-config", action="store_true", help="don't send image_config.aspect_ratio")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=120.0, help="per-call soft timeout in seconds")
    parser.add_argument("--qc", action="store_true", help="also run the draft quality check on every image")
    parser.add_argument("--qc-model", default=None, help="vision model for --qc (default: config vision_model)")
    parser.add_argument("--run", action="store_true", help="actually call the API (costs money)")
    args = parser.parse_args(argv)

    if args.list_models:
        list_image_models()
        return 0

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if not models:
        parser.error("--models is required (see --list-models)")
    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    unknown = set(roles) - set(ROLE_ASPECT)
    if unknown:
        parser.error(f"unknown roles: {', '.join(sorted(unknown))}")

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

    jobs = build_jobs(briefs, models, roles, args.n, args.sections, args.allow_people)
    print(f"Plan: {len(models)} model(s) x {len(briefs)} brief(s), roles {roles} -> {len(jobs)} image calls"
          + (f" + {len(jobs)} QC calls" if args.qc else ""))
    print("Rough cost at $0.03-0.05 per image: "
          f"${len(jobs) * 0.03:.2f}-${len(jobs) * 0.05:.2f} (check the model's real price with --list-models)")
    seen = set()
    for job in jobs:
        key = (job.brief_id, job.role, job.subject)
        if key in seen or job.model != models[0]:
            continue
        seen.add(key)
        print(f"\n[{job.brief_id} / {job.role}{' / ' + job.subject if job.subject else ''}]\n{job.prompt}")

    if not args.run:
        print("\nDry run only. Add --run to call the API.")
        return 0

    settings = get_settings()
    if not settings.openrouter_api_key:
        print("REDOWEBS_OPENROUTER_API_KEY is not set in backend/.env", file=sys.stderr)
        return 1

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = (BACKEND_ROOT / settings.storage_root / "image_trial" / run_id).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "plan.json").write_text(json.dumps({"args": vars(args), "jobs": [
        {"model": j.model, "brief": j.brief_id, "role": j.role, "index": j.index, "subject": j.subject, "prompt": j.prompt}
        for j in jobs]}, indent=2), encoding="utf-8")
    print(f"\nWriting to {out_dir}")

    shapes: dict = {}
    briefs_by_id = {b["id"]: b for b in briefs}
    qc_model = args.qc_model or settings.vision_model
    done = 0
    results: list[CallResult] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futures = [pool.submit(generate_one, j, out_dir, use_image_config=not args.no_image_config,
                               timeout=args.timeout, shapes=shapes) for j in jobs]
        for future in concurrent.futures.as_completed(futures):
            r = future.result()
            if r.ok and args.qc:
                r = run_qc(r, out_dir, briefs_by_id[r.brief_id], qc_model)
            results.append(r)
            done += 1
            status = "ok" if r.ok else f"FAIL: {r.error}"
            print(f"  [{done}/{len(jobs)}] {r.model} {r.brief_id} {r.role}-{r.index} {r.latency_s}s {status}")

    order = {(j.model, j.brief_id, j.role, j.index): i for i, j in enumerate(jobs)}
    results.sort(key=lambda r: order[(r.model, r.brief_id, r.role, r.index)])

    (out_dir / "response_shapes.json").write_text(json.dumps(shapes, indent=2), encoding="utf-8")
    (out_dir / "results.json").write_text(json.dumps([asdict(r) for r in results], indent=2), encoding="utf-8")
    columns = ["model", "brief_id", "role", "index", "subject", "ok", "error", "finish_reason", "latency_s", "cost_usd",
               "images_returned", "width", "height", "ratio_requested", "ratio_actual", "mode", "border_white_share", "file"]
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns + ["qc_score", "qc_has_text", "qc_has_artifacts", "qc_notes"])
        for r in results:
            row = asdict(r)
            writer.writerow([row[c] for c in columns] + [r.qc.get("score_1_5"), r.qc.get("has_text"), r.qc.get("has_artifacts"), r.qc.get("notes")])
    write_report(out_dir, run_id, briefs, models, roles, results)

    ok = sum(r.ok for r in results)
    cost = sum(r.cost_usd or 0 for r in results)
    print(f"\nDone: {ok}/{len(results)} images, reported cost ${cost:.3f}. Open {out_dir / 'report.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
