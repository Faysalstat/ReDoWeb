"""SVG logo agent (Phase 2, M10, T10.4; PRD-phase2 FR-P2-62..64, FR-P2-67).

Pure library: no DB, no usage rows (the run task records them). One call
per run of the logo role when `logo_engine == "svg"`; returns the same
BatchResult shape as image_agent.run_batch so tasks_images treats both
engines alike.

Steps (each text call is capped by `max_tokens` and a per-call timeout):
1. concepts: one call, 8-12 one-sentence concepts; the model picks the n
   most different, code validates/dedupes them (also against the
   previous runs' concepts) and fills up from the rest when needed;
2. build: one call per picked concept, in parallel (a pool of n), each
   returning only an SVG symbol;
3. sanitise (sanitize_svg_with_report; SvgRejected -> failed candidate) and
   audit (audit_svg with the dropped report);
4. one revision with the findings when the audit has a FAIL or scores below
   REVISION_SCORE; sanitise + audit again, still failing -> dropped;
5. render to PNG (SvgRenderError -> failed), vision QC on the PNG composited
   on white (image_agent.qc_candidate / passes, unchanged);
6. kit for passers: symbol SVG + PNG, lockup light/dark SVG + PNG
   (build_lockup with the exact brand name and the heading font; a
   LockupError, SvgRenderError or SvgRejected keeps the symbol only),
   black/white symbol variants. A failed file write removes that
   candidate's files and drops it.

Usage: concepts + builds + revisions add up into `generation_usage` (the
run task logs it as purpose="image_generation" under the logo model, FR-P2-67),
QC into `qc_usage`. Logs carry counts, scores and costs, never prompt,
concept or brief text.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from app.ai import image_agent
from app.ai.image_agent import BatchResult, Candidate, QcResult, _add_usage, candidate_dir, logo_on_white, passes
from app.ai.logo_svg import prompts
from app.ai.logo_svg.audit import AuditResult, audit_svg
from app.ai.logo_svg.lockup import LockupError, build_lockup, symbol_variants
from app.ai.logo_svg.render import SvgRenderError, render_png
from app.ai.logo_svg.sanitize import SvgRejected, sanitize_svg_with_report
from app.ai.openrouter_client import chat_completion
from app.observability import context as log_context

logger = logging.getLogger(__name__)

# Revise when the audit has a FAIL or scores below this. 100 minus one
# FAIL (-25) is 75, and three WARNs (-24) plus a couple of INFOs land just
# under it: one or two small warnings (a near-miss angle, a stroke) aren't
# worth a paid call, a stack of them or any hard failure is. The skill's
# own release bar (~90, no FAIL) is for a hand-finished master.
REVISION_SCORE = 75
MIN_CONCEPTS = 8
MAX_CONCEPTS = 12
CALL_TIMEOUT_SECONDS = 90.0
CONCEPTS_MAX_TOKENS = 1500
SVG_MAX_TOKENS = 6000
SYMBOL_PNG_SIZE = 512
MAX_ERROR_CHARS = 300

ChatFn = Callable[..., dict]
QcFn = Callable[..., QcResult]

_FENCE_RE = re.compile(r"```(?:svg|xml|json)?\s*(.*?)```", re.S | re.I)
_SVG_RE = re.compile(r"<svg\b.*?</svg\s*>", re.S | re.I)


@dataclass
class _Outcome:
    slot: int
    concept: str
    usages: list[dict] = field(default_factory=list)  # text-model usages
    calls: int = 0
    qc_usage: dict | None = None
    qc_called: bool = False
    candidate: Candidate | None = None
    rejected: list[dict] = field(default_factory=list)


def reply_text(data: Any) -> str:
    """The assistant text of a chat-completions response ('' if none)."""
    try:
        content = data["choices"][0]["message"].get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content if isinstance(content, str) else ""


def extract_svg(text: str) -> str | None:
    """The first <svg>...</svg> in a reply (code fences or prose around it
    are ignored); None when there is none."""
    for chunk in [*_FENCE_RE.findall(text or ""), text or ""]:
        m = _SVG_RE.search(chunk)
        if m:
            return m.group(0)
    return None


def _json_object(text: str) -> Any:
    for chunk in [*_FENCE_RE.findall(text or ""), text or ""]:
        start, end = chunk.find("{"), chunk.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(chunk[start:end + 1])
            except ValueError:
                continue
    return None


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def pick_concepts(parsed: Any, n: int, previous: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Validated concepts: strings only, sanitised, deduped (also against
    `previous`), the model's picks first, filled up in order to n."""
    if not isinstance(parsed, dict) or not isinstance(parsed.get("concepts"), list):
        return []
    seen = {_norm(p) for p in previous if isinstance(p, str)}
    concepts: list[str | None] = []
    for raw in parsed["concepts"][:MAX_CONCEPTS * 2]:
        text = image_agent.sanitize_text(raw, prompts.MAX_CONCEPT_CHARS) if isinstance(raw, str) else ""
        key = _norm(text)
        if key and key not in seen:
            seen.add(key)
            concepts.append(text)
        else:
            concepts.append(None)  # keep the indexes the picks refer to
    order: list[int] = []
    for i in parsed.get("picked") if isinstance(parsed.get("picked"), list) else []:
        if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(concepts) and concepts[i] and i not in order:
            order.append(i)
    order += [i for i, c in enumerate(concepts) if c and i not in order]
    return [concepts[i] for i in order[:n]]


def _call(chat: ChatFn, model: str, messages: list[dict], max_tokens: int, out: _Outcome | None, *,
          json_mode: bool = False) -> tuple[str, dict]:
    payload: dict = {"model": model, "messages": messages, "max_tokens": max_tokens, "usage": {"include": True}}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    data = chat(payload, timeout=CALL_TIMEOUT_SECONDS)
    usage = data.get("usage") if isinstance(data, dict) and isinstance(data.get("usage"), dict) else {}
    if out is not None:
        out.calls += 1
        out.usages.append(usage)
    return reply_text(data), usage


def _needs_revision(audit: AuditResult) -> bool:
    return audit.hard_fail or audit.score < REVISION_SCORE


def _clean_and_audit(reply: str) -> tuple[str, AuditResult]:
    svg = extract_svg(reply)
    if svg is None:
        raise SvgRejected("The reply contained no SVG.")
    clean, dropped = sanitize_svg_with_report(svg)
    return clean, audit_svg(clean, dropped)


def _write(out_dir: Path, name: str, data: bytes | str) -> None:
    target = (out_dir / name).resolve()
    if target.parent != out_dir:  # server-built names; belt and braces
        raise ValueError("candidate path escapes the candidate dir")
    target.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


def _build_one(slot: int, concept: str, brief: prompts.LogoBrief, **kw) -> _Outcome:
    """One concept's slot in a pool thread. Never raises, so the other
    slots' paid calls are always counted."""
    out = _Outcome(slot=slot, concept=concept)
    try:
        _build_steps(out, brief, **kw)
    except Exception as exc:
        logger.warning("svg logo slot failed unexpectedly", exc_info=True,
                       extra={"event": "image_gen.svg_slot_failed", "role": "logo", "slot": slot})
        out.candidate = None
        out.rejected.append({"slot": slot, "attempt": 0, "stage": "internal", "reason": type(exc).__name__})
    return out


def _build_steps(out: _Outcome, brief: prompts.LogoBrief, *, model: str, qc_model: str, min_score: int,
                 out_dir: Path, rel_base: str, id_prefix: str, chat: ChatFn, qc: QcFn) -> None:
    slot, concept = out.slot, out.concept

    def reject(attempt: int, stage: str, reason: str, extra: dict | None = None) -> None:
        out.rejected.append({"slot": slot, "attempt": attempt, "stage": stage,
                             "reason": reason[:MAX_ERROR_CHARS], **(extra or {})})

    try:
        reply, _ = _call(chat, model, prompts.build_messages(brief, concept), SVG_MAX_TOKENS, out)
    except Exception as exc:  # OpenRouterError or anything else: this slot fails, the others go on
        return reject(1, "generate", f"svg request failed ({type(exc).__name__})")
    attempt = 1
    try:
        clean, audit = _clean_and_audit(reply)
    except SvgRejected as exc:
        clean, audit = None, None
        first_problem = [f"FAIL [rejected] {exc}"]
    else:
        first_problem = audit.findings
    if clean is None or _needs_revision(audit):
        attempt = 2
        previous_svg = clean or (extract_svg(reply) or "")[:4000]
        try:
            reply, _ = _call(chat, model, prompts.revision_messages(brief, concept, previous_svg, first_problem),
                             SVG_MAX_TOKENS, out)
            clean, audit = _clean_and_audit(reply)
        except SvgRejected as exc:
            return reject(2, "sanitize", str(exc))
        except Exception as exc:
            return reject(2, "generate", f"revision request failed ({type(exc).__name__})")
        if _needs_revision(audit):
            return reject(2, "audit", f"audit score {audit.score} after the revision",
                          {"audit_score": audit.score, "hard_fail": audit.hard_fail})
    try:
        png = render_png(clean, SYMBOL_PNG_SIZE)
    except (SvgRenderError, SvgRejected) as exc:
        return reject(attempt, "render", str(exc))

    out.qc_called = True
    verdict = qc(logo_on_white(png), "logo", brief.image, model=qc_model, mime="image/png")
    out.qc_usage = getattr(verdict, "usage", None)
    qc_dict = verdict.to_dict() if isinstance(verdict, QcResult) else {}
    if not passes(verdict if isinstance(verdict, QcResult) else None, "logo", min_score=min_score):
        return reject(attempt, "qc", "did not pass the quality check", {"qc": qc_dict})

    cid = f"{id_prefix}-logo-{slot}{'ab'[attempt - 1]}-{uuid.uuid4().hex[:12]}"
    files: dict[str, bytes | str] = {f"{cid}.png": png, f"{cid}.svg": clean}
    variants = {"symbol_png": f"{cid}.png", "symbol_svg": f"{cid}.svg"}
    try:
        for theme in ("light", "dark"):
            svg_text, lockup_png = build_lockup(clean, brief.brand_name, brief.image.heading_font or None, theme=theme)
            files[f"{cid}-lockup-{theme}.svg"], files[f"{cid}-lockup-{theme}.png"] = svg_text, lockup_png
            variants[f"lockup_{theme}_svg"] = f"{cid}-lockup-{theme}.svg"
            variants[f"lockup_{theme}_png"] = f"{cid}-lockup-{theme}.png"
    except (LockupError, SvgRenderError, SvgRejected, ValueError) as exc:
        # Empty name or a glyph no bundled font has, or the lockup didn't
        # sanitise / render (T10.7b): keep the symbol only. The message can
        # name the missing characters (brief text): never logged.
        for key in [k for k in variants if k.startswith("lockup_")]:
            files.pop(variants.pop(key), None)
        logger.warning("svg logo kept symbol-only: lockup could not be built",
                       extra={"event": "image_gen.lockup_skipped", "role": "logo", "slot": slot,
                              "reason": type(exc).__name__})
    try:
        mono = {f"{cid}-{name}.svg": (f"{name}_svg", svg_text) for name, svg_text in symbol_variants(clean).items()}
    except (SvgRejected, ValueError) as exc:
        mono = {}  # the black / white variants are extras: the candidate stays
        logger.warning("svg logo variants skipped", extra={"event": "image_gen.variants_skipped", "role": "logo",
                                                           "slot": slot, "reason": type(exc).__name__})
    for filename, (key, svg_text) in mono.items():
        files[filename] = svg_text
        variants[key] = filename
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            _write(out_dir, name, data)
    except (OSError, ValueError) as exc:
        # A write failed mid-candidate: remove this candidate's files (also
        # a half-written one), so no orphan kit is left behind.
        for name in files:
            try:
                (out_dir / name).unlink(missing_ok=True)
            except OSError:
                pass
        return reject(attempt, "write", f"candidate files could not be written ({type(exc).__name__})")
    out.candidate = Candidate(
        id=cid, role="logo", path=f"{rel_base}/{cid}.png", slot=slot, attempt=attempt, qc=qc_dict,
        variants={k: f"{rel_base}/{v}" for k, v in variants.items()}, concept=concept,
    )


def run_svg_logo_batch(
    brief: prompts.LogoBrief,
    *,
    n: int = 3,
    model: str,
    qc_model: str,
    min_score: int,
    project_root: Path,
    rel_dir: str,
    id_prefix: str = "c",
    previous_concepts: list[str] | tuple[str, ...] = (),
    chat: ChatFn = chat_completion,
    qc: QcFn = image_agent.qc_candidate,
) -> BatchResult:
    """Up to n passing SVG logo candidates. Same path/id rules as
    image_agent.run_batch (rel_dir = "brand_candidates/{tier}/{run}").
    `path` is the transparent symbol PNG (what today's swap applies);
    `variants` holds every kit file. Never raises for model or content
    failures; raises ValueError for bad arguments."""
    if not isinstance(n, int) or n < 1:
        raise ValueError("n must be at least 1")
    if not isinstance(min_score, int) or not 1 <= min_score <= 5:
        raise ValueError("min_score must be 1-5")
    if not image_agent._ID_PREFIX_RE.match(id_prefix or ""):
        raise ValueError(f"invalid id_prefix {id_prefix!r}")
    out_dir = candidate_dir(project_root, rel_dir)
    rel_base = "/".join(PurePosixPath(rel_dir).parts)
    result = BatchResult(role="logo", requested=n)

    concepts: list[str] = []
    result.generation_calls += 1
    try:
        reply, usage = _call(chat, model, prompts.concepts_messages(brief, n, previous_concepts),
                             CONCEPTS_MAX_TOKENS, None, json_mode=True)
        _add_usage(result.generation_usage, usage)
        concepts = pick_concepts(_json_object(reply), n, previous_concepts)
        if not concepts:
            result.error = "the concepts reply had no usable concept"
    except Exception as exc:  # OpenRouterError or anything else
        result.error = f"concepts request failed ({type(exc).__name__})"
    result.concepts = concepts

    if concepts:
        common = dict(brief=brief, model=model, qc_model=qc_model, min_score=min_score, out_dir=out_dir,
                      rel_base=rel_base, id_prefix=id_prefix, chat=chat, qc=qc)
        with ThreadPoolExecutor(max_workers=len(concepts)) as pool:
            futures = [log_context.submit_with_context(pool, _build_one, slot, concept, **common)
                       for slot, concept in enumerate(concepts)]
        for future in futures:
            outcome = future.result()
            result.generation_calls += outcome.calls
            for usage in outcome.usages:
                _add_usage(result.generation_usage, usage)
            if outcome.qc_called:
                result.qc_calls += 1
                _add_usage(result.qc_usage, outcome.qc_usage)
            result.rejected += outcome.rejected
            if outcome.candidate is not None:
                result.candidates.append(outcome.candidate)

    result.candidates.sort(key=lambda c: c.slot)
    if result.candidates:
        result.status, result.error = "succeeded", None
    elif concepts:
        result.error = "no candidate passed the checks"

    logger.info(
        "svg logo batch: %d/%d passed (%s)", result.passed_count, n, result.status,
        extra={
            "event": "image_gen.batch_completed", "role": "logo", "engine": "svg", "model": model,
            "requested": n, "concepts": len(concepts), "passed": result.passed_count, "status": result.status,
            "rejected": len(result.rejected), "generation_calls": result.generation_calls,
            "qc_calls": result.qc_calls, "cost_usd": result.generation_usage["cost"],
        },
    )
    return result
