import base64
import binascii
import concurrent.futures
import io
import itertools
import json
import logging
import mimetypes
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from PIL import Image

from ..config import get_settings
from ..observability.context import submit_with_context
from .errors import OpenRouterError

logger = logging.getLogger("app.ai.openrouter")

_call_counter = itertools.count(1)

# httpx's own `timeout=` bounds the time between individual reads, not the
# request's total duration -- a connection that never goes fully silent for
# a full timeout window (a slow trickle, a stalled-but-alive proxy/provider
# connection) can hang indefinitely past it with no exception ever raised.
# Seen for real: a generation call to moonshotai/kimi-k2.6 hung for 30+
# minutes with the queue worker process alive but stuck -- never timing
# out, never erroring -- leaving the DB job stuck in "running" forever
# (2026-09-16). This margin is added on top of the network-level timeout to
# give httpx's own timeout a chance to fire first (a more specific error),
# while guaranteeing an absolute upper bound either way.
_HARD_TIMEOUT_MARGIN_SECONDS = 30.0


def _post_with_hard_deadline(url: str, headers: dict, json_payload: dict, soft_timeout: float) -> httpx.Response:
    """Runs httpx.post in a worker thread and enforces a hard wall-clock
    deadline via Future.result(timeout=...) that httpx's own `timeout=`
    can't provide (see module comment above). On expiry the abandoned
    thread is NOT forcibly killed -- Python can't do that -- it keeps
    running in the background until httpx's own `soft_timeout` eventually
    resolves it; the caller gets its OpenRouterError back immediately
    regardless, which is what actually matters (the retry/failure-counting
    loop above this can act on it instead of hanging forever)."""
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(httpx.post, url, headers=headers, json=json_payload, timeout=soft_timeout)
    hard_deadline = soft_timeout + _HARD_TIMEOUT_MARGIN_SECONDS
    try:
        return future.result(timeout=hard_deadline)
    except concurrent.futures.TimeoutError as exc:
        raise OpenRouterError(
            f"OpenRouter request exceeded the hard {hard_deadline:.0f}s deadline with no "
            f"response -- the network layer's own {soft_timeout:.0f}s timeout never fired "
            "(a stalled-but-technically-alive connection), so this deadline exists as a "
            "backstop. The abandoned request may still be running in the background."
        ) from exc
    finally:
        executor.shutdown(wait=False)


# Transient-error retry, layered on top of _post_with_hard_deadline -- this
# is HTTP-call-attempt-level resilience, not the task-level auto-retry
# CLAUDE.md deliberately excludes (an exhausted retry here still raises
# OpenRouterError exactly as before, so a failed task still fails
# immediately with no re-queue). Retrying makes a single call attempt more
# resilient to the transient 429/5xx errors that become more likely once
# multiple projects generate concurrently (see docs/concurrency-scaling-plan.md).
_RETRYABLE_STATUS_CODES = {429, 502, 503, 504}
_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS = (2.0, 4.0, 8.0)


def _post_with_retry(url: str, headers: dict, json_payload: dict, soft_timeout: float) -> httpx.Response:
    """Wraps _post_with_hard_deadline with retry/backoff for transient
    errors only. Deliberately does NOT retry the hard-deadline
    OpenRouterError (a stuck connection shouldn't be retried -- risks
    stacking hangs) or non-429 4xx (non-transient, e.g. bad request/auth) --
    those propagate on the first attempt exactly as before this existed."""
    for attempt in range(_MAX_ATTEMPTS):
        is_last_attempt = attempt == _MAX_ATTEMPTS - 1
        try:
            response = _post_with_hard_deadline(url, headers, json_payload, soft_timeout)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in _RETRYABLE_STATUS_CODES or is_last_attempt:
                raise
            delay = _BACKOFF_SECONDS[attempt]
            retry_after = exc.response.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    delay = max(delay, float(retry_after))
                except ValueError:
                    pass
            _log_retry(attempt, delay, status=exc.response.status_code)
            time.sleep(delay)
        except (httpx.ConnectError, httpx.ReadTimeout) as exc:
            if is_last_attempt:
                raise
            delay = _BACKOFF_SECONDS[attempt]
            _log_retry(attempt, delay, error_type=type(exc).__name__)
            time.sleep(delay)
    raise AssertionError("unreachable -- loop always returns or raises")  # pragma: no cover


def _log_retry(attempt: int, delay: float, **fields) -> None:
    reason = fields.get("status") or fields.get("error_type")
    logger.warning(
        "OpenRouter %s on attempt %d/%d, retrying in %.0fs",
        reason,
        attempt + 1,
        _MAX_ATTEMPTS,
        delay,
        extra={"event": "ai.call.retry", "attempt": attempt + 1, "delay_s": delay, **fields},
    )


def _log_call_finished(
    call_type: str,
    call_num: int,
    model: str | None,
    started: float,
    data: dict | None,
    error: Exception | None = None,
    **fields,
) -> None:
    """One line per OpenRouter call: model, tokens, cost, latency and
    finish_reason on success; error type/message on failure. WARNING (not
    ERROR) on failure because the caller decides whether it's fatal -- e.g.
    the vision meta call degrades to heuristics. Prompt text is never logged
    at INFO; the agent loop's _debug_trace.json keeps the full conversation."""
    duration_ms = round((time.monotonic() - started) * 1000)
    if error is not None:
        logger.warning(
            "%s #%d failed after %d ms: %s",
            call_type,
            call_num,
            duration_ms,
            type(error).__name__,
            extra={
                "event": "ai.call.failed",
                "call_type": call_type,
                "model": model,
                "duration_ms": duration_ms,
                "error_type": type(error).__name__,
                "error": str(error)[:500],
                **fields,
            },
        )
        return
    usage = (data or {}).get("usage") or {}
    choices = (data or {}).get("choices") or [{}]
    first_choice = choices[0] if isinstance(choices[0], dict) else {}
    finish_reason = first_choice.get("finish_reason")
    logger.info(
        "%s #%d %s ok in %d ms (%s in / %s out tokens, finish=%s)",
        call_type,
        call_num,
        model,
        duration_ms,
        usage.get("prompt_tokens"),
        usage.get("completion_tokens"),
        finish_reason,
        extra={
            "event": "ai.call.completed",
            "call_type": call_type,
            "model": model,
            "duration_ms": duration_ms,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "cost_usd": usage.get("cost"),
            "finish_reason": finish_reason,
            **fields,
        },
    )


def _content_preview(content, limit: int = 300) -> str:
    """Flattens a message's `content` (plain string, or the list-of-blocks
    shape used for cache_control text blocks / vision image_url blocks)
    down to a short single-line preview for console logging.
    """
    if isinstance(content, list):
        text = " ".join(
            block.get("text", "") for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
        image_count = sum(1 for block in content if isinstance(block, dict) and block.get("type") == "image_url")
        if image_count:
            text += f" [+{image_count} image(s)]"
    else:
        text = content or ""
    text = " ".join(text.split())
    return text[:limit] + ("..." if len(text) > limit else "")


def _message_preview(message: dict, limit: int = 300) -> str:
    role = message.get("role", "?")
    parts = []
    content_preview = _content_preview(message.get("content"), limit)
    if content_preview:
        parts.append(content_preview)
    tool_calls = message.get("tool_calls") or []
    if tool_calls:
        names = [tc.get("function", {}).get("name") for tc in tool_calls]
        parts.append(f"[tool_calls: {', '.join(names)}]")
    return f"({role}) " + (" | ".join(parts) if parts else "(empty)")


def _image_to_data_url(path: Path, max_dimension: int | None = None) -> str:
    """Encodes an image as a base64 data URL, downscaling it first (long
    edge capped at max_dimension) so vision-token cost doesn't scale with
    the original source photo's resolution -- the blueprint extractor only
    needs enough detail to guess colors/fonts/tone, not pixel-level fidelity.
    """
    mime_type, _ = mimetypes.guess_type(path.name)
    mime_type = mime_type or "application/octet-stream"

    if max_dimension is not None:
        try:
            with Image.open(path) as img:
                if max(img.size) > max_dimension:
                    img = img.convert("RGB") if img.mode not in ("RGB", "RGBA") else img
                    img.thumbnail((max_dimension, max_dimension), Image.LANCZOS)
                    buffer = io.BytesIO()
                    save_format = "JPEG" if img.mode == "RGB" else "PNG"
                    img.save(buffer, format=save_format)
                    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
                    mime_type = "image/jpeg" if save_format == "JPEG" else "image/png"
                    return f"data:{mime_type};base64,{encoded}"
        except Exception:
            pass  # fall through to sending the original bytes unresized

    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def vision_json_chat(
    system_prompt: str, user_text: str, image_paths: list[Path], model: str | None = None
) -> tuple[dict, dict]:
    """Calls the configured OpenRouter vision-capable model with a text
    prompt plus one or more local images, expecting a strict JSON object
    response (via response_format=json_object). Returns (parsed_json, usage).

    Images are inlined as base64 data URLs since they live on local disk,
    not at a publicly reachable URL.

    `model` lets a caller override which model id is used (real callers
    resolve this from the DB-backed model_config_service.get_vision_model()
    once, up front, and thread it down -- see blueprint_pipeline.py); this
    function stays DB-free and falls back to config.py's static
    vision_model default when omitted.
    """
    settings = get_settings()
    if not settings.openrouter_api_key:
        raise OpenRouterError(
            "REDOWEBS_OPENROUTER_API_KEY is not configured (set it in backend/.env)"
        )

    content: list[dict] = [{"type": "text", "text": user_text}]
    for path in image_paths:
        url = _image_to_data_url(path, max_dimension=settings.vision_max_image_dimension)
        content.append({"type": "image_url", "image_url": {"url": url}})

    vision_model = model or settings.vision_model
    payload = {
        "model": vision_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": settings.vision_max_tokens,
    }

    call_num = next(_call_counter)
    call_fields = {"images": len(image_paths)}
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(
            "vision_json_chat #%d -> %s | images=%d\n    system: %s\n    user:   %s",
            call_num,
            vision_model,
            len(image_paths),
            _content_preview(system_prompt, 200),
            _content_preview(user_text, 300),
            extra={"event": "ai.call.started"},
        )

    started = time.monotonic()
    try:
        response = _post_with_retry(
            f"{settings.openrouter_base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.openrouter_api_key}",
                "HTTP-Referer": settings.openrouter_app_url,
                "X-Title": settings.openrouter_app_name,
            },
            json_payload=payload,
            soft_timeout=60.0,
        )
    except httpx.HTTPStatusError as exc:
        _log_call_finished(
            "vision_json_chat", call_num, vision_model, started, None, exc,
            status=exc.response.status_code, **call_fields,
        )
        raise OpenRouterError(
            f"OpenRouter request failed: {exc} | body: {exc.response.text}"
        ) from exc
    except (httpx.HTTPError, OpenRouterError) as exc:
        _log_call_finished("vision_json_chat", call_num, vision_model, started, None, exc, **call_fields)
        if isinstance(exc, OpenRouterError):
            raise
        raise OpenRouterError(f"OpenRouter request failed: {exc}") from exc

    data = response.json()
    _log_call_finished("vision_json_chat", call_num, vision_model, started, data, **call_fields)
    try:
        choice = data["choices"][0]
        message_content = choice["message"]["content"]
    except (KeyError, IndexError) as exc:
        raise OpenRouterError(f"Unexpected OpenRouter response shape: {data}") from exc

    if not isinstance(message_content, str) or not message_content:
        # Some models return content=None (or an empty string) instead of
        # JSON text -- e.g. a refusal, a content filter, or a
        # reasoning-heavy model that put its actual output in a different
        # field and left `content` empty. json.loads(None) raises
        # TypeError, not JSONDecodeError, so this needs its own check
        # rather than falling through to the except below. Surfacing
        # finish_reason is diagnostic here the same way it already is for
        # the generation loop (see site_generator.py's truncation handling).
        raise OpenRouterError(
            f"Model returned no content (finish_reason={choice.get('finish_reason')!r}): {data}"
        )

    try:
        parsed = json.loads(message_content)
    except json.JSONDecodeError as exc:
        raise OpenRouterError(f"Model did not return valid JSON: {message_content}") from exc

    return parsed, data.get("usage", {})


def chat_completion(payload: dict, timeout: float = 120.0) -> dict:
    """Low-level OpenRouter chat-completions call -- returns the raw parsed
    JSON response. Used for the manual tool-calling agent loop, where the
    caller needs to inspect `choices[0].message` for tool_calls itself
    rather than expecting a single JSON object back.
    """
    settings = get_settings()
    if not settings.openrouter_api_key:
        raise OpenRouterError(
            "REDOWEBS_OPENROUTER_API_KEY is not configured (set it in backend/.env)"
        )

    messages = payload.get("messages") or []
    system_message = next((m for m in messages if m.get("role") == "system"), None)
    latest_message = messages[-1] if messages else None

    model = payload.get("model")
    call_fields = {"messages_in_context": len(messages), "tools": len(payload.get("tools") or [])}

    call_num = next(_call_counter)
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(
            "chat_completion #%d -> %s | messages_in_context=%d | tools=%d\n    system: %s\n    latest: %s",
            call_num,
            model,
            call_fields["messages_in_context"],
            call_fields["tools"],
            _content_preview(system_message.get("content"), 200) if system_message else "",
            _message_preview(latest_message, 300) if latest_message else "",
            extra={"event": "ai.call.started"},
        )

    started = time.monotonic()
    try:
        response = _post_with_retry(
            f"{settings.openrouter_base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.openrouter_api_key}",
                "HTTP-Referer": settings.openrouter_app_url,
                "X-Title": settings.openrouter_app_name,
            },
            json_payload=payload,
            soft_timeout=timeout,
        )
    except httpx.HTTPStatusError as exc:
        _log_call_finished(
            "chat_completion", call_num, model, started, None, exc,
            status=exc.response.status_code, **call_fields,
        )
        raise OpenRouterError(
            f"OpenRouter request failed: {exc} | body: {exc.response.text}"
        ) from exc
    except (httpx.HTTPError, OpenRouterError) as exc:
        _log_call_finished("chat_completion", call_num, model, started, None, exc, **call_fields)
        if isinstance(exc, OpenRouterError):
            raise
        raise OpenRouterError(f"OpenRouter request failed: {exc}") from exc

    data = response.json()
    _log_call_finished("chat_completion", call_num, model, started, data, **call_fields)
    return data


# --- Image generation (Phase 2, FR-P2-26) ------------------------------------

# The TokenUsageLog purpose for every image call. Logging usage is the
# caller's job (same as chat_completion / vision_json_chat); this constant
# keeps the label in one place. cost_estimation_service only calibrates on
# purpose == "generation", so image spend stays out of the cost gate
# (FR-P2-40).
IMAGE_GENERATION_PURPOSE = "image_generation"

# Only raster formats Pillow re-encodes safely. SVG is never accepted
# (it would be served from the app's origin via /preview), GIF neither.
ALLOWED_IMAGE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
_MIME_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg"}

# Per-request network timeout; _post_with_hard_deadline adds its 30 s margin
# on top, so one attempt is capped at ~2 min. _post_with_retry can make up to
# 3 attempts with backoff (longer if the provider sends Retry-After), so one
# request's worst case is ~6 min. generate_images runs its requests in
# parallel (IMAGE_MAX_CONCURRENCY), so a call with n <= that cap has the same
# worst case; pass a smaller `timeout` to bound it further.
DEFAULT_IMAGE_TIMEOUT_SECONDS = 90.0
# One image per request (as the trial script does); n requests run in
# parallel, at most this many at once.
IMAGE_MAX_CONCURRENCY = 4

_ASPECT_RATIO_RE = re.compile(r"^\d{1,2}:\d{1,2}$")
_DATA_URL_RE = re.compile(r"^data:([a-zA-Z0-9.+/-]+);base64,(.*)$", re.DOTALL)
_DATA_URL_IN_TEXT_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+")


@dataclass
class GeneratedImage:
    data: bytes
    mime_type: str


@dataclass
class ImageGenerationResult:
    """What generate_images returns. `images` may be shorter than
    `requested` (or empty): `refused` is True when no request produced an
    image even though at least one request completed, i.e. the model
    answered with text only / a content filter / an unexpected shape. That
    is a model outcome, not a transport error (those raise OpenRouterError
    when every request failed), and callers map it to "refused, not
    charged" (FR-P2-35)."""

    model: str
    requested: int
    images: list[GeneratedImage] = field(default_factory=list)
    # Summed over completed requests: prompt_tokens, completion_tokens and
    # cost (USD as reported by OpenRouter; None if no response carried it).
    usage: dict = field(default_factory=dict)
    finish_reasons: list = field(default_factory=list)
    # Text the model returned instead of / alongside the image (refusals),
    # truncated. Never shown to the user verbatim.
    text_replies: list[str] = field(default_factory=list)
    # Images in the response that were dropped (http URL, bad base64,
    # disallowed mime), with the reason. For logs/debugging.
    ignored: list[str] = field(default_factory=list)
    # Per-request transport errors when some (not all) requests failed.
    errors: list[str] = field(default_factory=list)

    @property
    def refused(self) -> bool:
        return not self.images


def _decode_image_url(url, ignored: list[str]) -> GeneratedImage | None:
    """Decodes one base64 `data:` URL. Anything else is dropped and noted in
    `ignored`. Remote http(s) URLs are never fetched: the URL comes from a
    model response, and fetching it from the server would be an SSRF
    vector, so it counts as "no image"."""
    if not isinstance(url, str) or not url:
        ignored.append("empty image url")
        return None
    if url.startswith(("http://", "https://")):
        ignored.append("remote image url not fetched")
        return None
    match = _DATA_URL_RE.match(url.strip())
    if not match:
        ignored.append("not a base64 data url")
        return None
    mime = match.group(1).lower()
    mime = _MIME_ALIASES.get(mime, mime)
    if mime not in ALLOWED_IMAGE_MIME_TYPES:
        ignored.append(f"disallowed mime type {mime[:40]}")
        return None
    try:
        raw = base64.b64decode(re.sub(r"\s", "", match.group(2)), validate=True)
    except (binascii.Error, ValueError):
        ignored.append("invalid base64")
        return None
    if not raw:
        ignored.append("empty image data")
        return None
    return GeneratedImage(data=raw, mime_type=mime)


def extract_images(data: dict, ignored: list[str] | None = None) -> list[GeneratedImage]:
    """Pulls every image out of one chat-completions response. Checks the
    documented `message.images[].image_url.url` shape first, then content
    parts carrying an image_url (some providers), then data URLs embedded in
    a text reply (only when nothing else was found). Tolerant on purpose:
    the M0 trial's response_shapes.json can only add cases here."""
    ignored = ignored if ignored is not None else []
    found: list[GeneratedImage] = []

    def add(url) -> None:
        image = _decode_image_url(url, ignored)
        if image is not None:
            found.append(image)

    for choice in (data or {}).get("choices") or []:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message") or {}
        for item in message.get("images") or []:
            if isinstance(item, dict):
                image_url = item.get("image_url")
                add(image_url.get("url") if isinstance(image_url, dict) else image_url)
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in ("image_url", "output_image"):
                    image_url = part.get("image_url")
                    add(image_url.get("url") if isinstance(image_url, dict) else (image_url or part.get("url")))
        elif isinstance(content, str) and not found:
            for match in _DATA_URL_IN_TEXT_RE.finditer(content):
                add(match.group(0))
    return found


def _text_reply(data: dict) -> str | None:
    choices = (data or {}).get("choices") or []
    message = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
    parts = []
    refusal = message.get("refusal")
    if isinstance(refusal, str) and refusal.strip():
        parts.append(refusal.strip())
    content = message.get("content")
    if isinstance(content, str):
        text = _DATA_URL_IN_TEXT_RE.sub("[image]", content).strip()
        if text:
            parts.append(text)
    elif isinstance(content, list):
        text = " ".join(
            p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
        ).strip()
        if text:
            parts.append(text)
    return " | ".join(parts)[:300] if parts else None


def _build_image_payload(
    prompt: str, model: str, aspect_ratio: str | None, reference_image: Path | None
) -> dict:
    if reference_image is not None:
        # Same content-part shape vision_json_chat uses for input images.
        # Not exercised by the M0 trial; check it there before relying on it.
        settings = get_settings()
        url = _image_to_data_url(reference_image, max_dimension=settings.vision_max_image_dimension)
        content: str | list = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": url}},
        ]
    else:
        content = prompt
    payload: dict = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "modalities": ["image", "text"],
        "usage": {"include": True},
    }
    if aspect_ratio:
        payload["image_config"] = {"aspect_ratio": aspect_ratio}
    return payload


def generate_images(
    prompt: str,
    *,
    model: str,
    n: int = 1,
    aspect_ratio: str | None = None,
    timeout: float = DEFAULT_IMAGE_TIMEOUT_SECONDS,
    reference_image: Path | None = None,
) -> ImageGenerationResult:
    """Generates up to `n` images for one prompt through OpenRouter's
    chat-completions endpoint (`modalities: ["image","text"]`).

    Each image is its own request through chat_completion, so the existing
    retry/backoff, hard deadline and ai.call.* logging apply unchanged.
    OpenRouter's image output has no reliable `n` parameter across models
    (the M0 trial also does one image per call); the n requests run in
    parallel, capped at IMAGE_MAX_CONCURRENCY. If one response carries
    several images, all are kept, up to n in total.

    `aspect_ratio` (e.g. "1:1", "16:9") goes in `image_config.aspect_ratio`.
    `model` is passed in by the caller (model_config_service.get_image_model);
    nothing here reads the DB. Usage is returned, not logged to the DB: the
    caller records it with purpose=IMAGE_GENERATION_PURPOSE.

    Raises OpenRouterError only when every request failed in transport
    (missing key, HTTP error after retries, deadline). A completed request
    with no usable image is a refusal (`result.refused`), not an error."""
    if n < 1:
        raise ValueError("n must be at least 1")
    if aspect_ratio is not None and not _ASPECT_RATIO_RE.match(aspect_ratio):
        raise ValueError(f"Invalid aspect_ratio {aspect_ratio!r}, expected e.g. '16:9'")

    payload = _build_image_payload(prompt, model, aspect_ratio, reference_image)
    result = ImageGenerationResult(model=model, requested=n)
    started = time.monotonic()

    responses: list[dict] = []
    failures: list[Exception] = []
    workers = min(n, IMAGE_MAX_CONCURRENCY)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        # submit_with_context: the ai.call.* lines keep project_id / tier /
        # run_number / role (docs/LOGGING.md, thread pools).
        futures = [submit_with_context(pool, chat_completion, payload, timeout) for _ in range(n)]
        for future in futures:
            try:
                responses.append(future.result())
            except OpenRouterError as exc:
                failures.append(exc)
            except ValueError as exc:  # response body wasn't JSON
                failures.append(OpenRouterError(f"OpenRouter returned a non-JSON body: {exc}"))

    if not responses:
        logger.warning(
            "generate_images: all %d request(s) failed (%s)",
            n,
            model,
            extra={
                "event": "image_gen.call_failed",
                "model": model,
                "requested": n,
                "error": str(failures[0])[:500] if failures else None,
            },
        )
        raise failures[0]

    prompt_tokens = completion_tokens = 0
    cost: float | None = None
    for data in responses:
        usage = (data or {}).get("usage") or {}
        prompt_tokens += usage.get("prompt_tokens") or 0
        completion_tokens += usage.get("completion_tokens") or 0
        if isinstance(usage.get("cost"), (int, float)):
            cost = (cost or 0.0) + usage["cost"]
        choices = (data or {}).get("choices") or []
        first = choices[0] if choices and isinstance(choices[0], dict) else {}
        result.finish_reasons.append(first.get("finish_reason"))
        reply = _text_reply(data)
        if reply:
            result.text_replies.append(reply)
        result.images.extend(extract_images(data, result.ignored))
    result.images = result.images[:n]
    result.usage = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "cost": cost}
    result.errors = [str(exc)[:500] for exc in failures]

    if result.ignored:
        logger.warning(
            "generate_images: dropped %d image(s) from the response",
            len(result.ignored),
            extra={"event": "image_gen.image_ignored", "model": model, "reasons": result.ignored[:10]},
        )
    logger.info(
        "generate_images %s: %d/%d image(s) in %d ms%s",
        model,
        len(result.images),
        n,
        round((time.monotonic() - started) * 1000),
        " (refused/no image)" if result.refused else "",
        extra={
            "event": "image_gen.call_completed",
            "model": model,
            "requested": n,
            "returned": len(result.images),
            "refused": result.refused,
            "failed_requests": len(failures),
            "finish_reasons": result.finish_reasons,
            "cost_usd": cost,
            "aspect_ratio": aspect_ratio,
        },
    )
    return result
