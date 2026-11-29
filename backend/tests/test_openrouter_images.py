"""openrouter_client.generate_images (Phase 2, T2.1). Every HTTP call is
mocked by patching httpx.post, the same way test_openrouter_client.py does.
No real OpenRouter calls."""

import base64
import io
import threading
import time

import httpx
import pytest
from PIL import Image

import app.ai.openrouter_client as client_module
from app.ai.errors import OpenRouterError
from app.ai.openrouter_client import (
    IMAGE_GENERATION_PURPOSE,
    extract_images,
    generate_images,
)
from app.config import get_settings


@pytest.fixture(autouse=True)
def _ensure_api_key(monkeypatch):
    monkeypatch.setenv("REDOWEBS_OPENROUTER_API_KEY", "test-key")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _image_bytes(fmt: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


PNG = _image_bytes("PNG")
WEBP = _image_bytes("WEBP")
JPEG = _image_bytes("JPEG")


def _data_url(raw: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _response(payload: dict | None, status_code: int = 200, headers: dict | None = None) -> httpx.Response:
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return httpx.Response(status_code, json=payload, headers=headers or {}, request=request)


def _documented(*urls: str, content="Here is your image.", finish="stop", cost=0.039) -> dict:
    """OpenRouter's documented image response: data URLs under
    message.images[].image_url.url."""
    return {
        "choices": [
            {
                "finish_reason": finish,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "images": [{"type": "image_url", "image_url": {"url": u}} for u in urls],
                },
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 1290, "cost": cost},
    }


def _patch_post(monkeypatch, responses):
    """Returns responses in order (thread-safe); records every payload."""
    calls = []
    lock = threading.Lock()

    def fake_post(url, headers=None, json=None, timeout=None):
        with lock:
            calls.append(json)
            item = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


def _no_sleep(monkeypatch):
    monkeypatch.setattr(client_module.time, "sleep", lambda seconds: None)


# --- payload ------------------------------------------------------------------


def test_payload_has_modalities_usage_and_aspect_ratio(monkeypatch):
    calls = _patch_post(monkeypatch, [_response(_documented(_data_url(PNG, "image/png")))])

    generate_images("a bakery logo", model="google/gemini-2.5-flash-image", aspect_ratio="1:1")

    payload = calls[0]
    assert payload["model"] == "google/gemini-2.5-flash-image"
    assert payload["modalities"] == ["image", "text"]
    assert payload["usage"] == {"include": True}
    assert payload["image_config"] == {"aspect_ratio": "1:1"}
    assert payload["messages"] == [{"role": "user", "content": "a bakery logo"}]


def test_payload_omits_image_config_without_aspect_ratio(monkeypatch):
    calls = _patch_post(monkeypatch, [_response(_documented(_data_url(PNG, "image/png")))])

    generate_images("p", model="m")

    assert "image_config" not in calls[0]


def test_invalid_aspect_ratio_and_n_are_rejected_before_any_call(monkeypatch):
    calls = _patch_post(monkeypatch, [_response(_documented())])

    with pytest.raises(ValueError):
        generate_images("p", model="m", aspect_ratio="wide")
    with pytest.raises(ValueError):
        generate_images("p", model="m", n=0)
    assert calls == []


def test_reference_image_is_sent_as_image_url_content_part(monkeypatch, tmp_path):
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG)
    calls = _patch_post(monkeypatch, [_response(_documented(_data_url(PNG, "image/png")))])

    generate_images("p", model="m", reference_image=ref)

    content = calls[0]["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "p"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_purpose_label():
    assert IMAGE_GENERATION_PURPOSE == "image_generation"


# --- response shapes ----------------------------------------------------------


def test_documented_images_shape_png(monkeypatch):
    _patch_post(monkeypatch, [_response(_documented(_data_url(PNG, "image/png")))])

    result = generate_images("p", model="m")

    assert not result.refused
    assert [(i.data, i.mime_type) for i in result.images] == [(PNG, "image/png")]
    assert result.usage == {"prompt_tokens": 10, "completion_tokens": 1290, "cost": 0.039}
    assert result.finish_reasons == ["stop"]
    assert result.text_replies == ["Here is your image."]


def test_documented_images_shape_webp_and_jpg_alias(monkeypatch):
    _patch_post(
        monkeypatch,
        [_response(_documented(_data_url(WEBP, "image/webp"), _data_url(JPEG, "image/jpg")))],
    )

    result = generate_images("p", model="m", n=2)

    # Two requests x two images each, capped at n=2, in request order.
    assert [(i.data, i.mime_type) for i in result.images] == [(WEBP, "image/webp"), (JPEG, "image/jpeg")]


def test_content_parts_with_image_url():
    data = {
        "choices": [
            {
                "message": {
                    "content": [
                        {"type": "text", "text": "done"},
                        {"type": "image_url", "image_url": {"url": _data_url(PNG, "image/png")}},
                        {"type": "output_image", "url": _data_url(WEBP, "image/webp")},
                    ]
                }
            }
        ]
    }

    images = extract_images(data)

    assert [(i.data, i.mime_type) for i in images] == [(PNG, "image/png"), (WEBP, "image/webp")]


def test_data_url_inside_text_content_only_as_last_resort():
    text_only = {"choices": [{"message": {"content": f"look: {_data_url(PNG, 'image/png')} ok"}}]}
    assert [i.data for i in extract_images(text_only)] == [PNG]

    both = _documented(_data_url(WEBP, "image/webp"), content=f"also {_data_url(PNG, 'image/png')}")
    assert [i.mime_type for i in extract_images(both)] == ["image/webp"]


def test_multiple_images_in_one_response_and_across_requests(monkeypatch):
    _patch_post(
        monkeypatch,
        [
            _response(_documented(_data_url(PNG, "image/png"), _data_url(WEBP, "image/webp"))),
            _response(_documented(_data_url(JPEG, "image/jpeg"))),
            _response(_documented(_data_url(PNG, "image/png"))),
        ],
    )

    result = generate_images("p", model="m", n=3)

    assert len(result.images) == 3
    assert result.usage["prompt_tokens"] == 30
    assert result.usage["cost"] == pytest.approx(0.117)
    assert len(result.finish_reasons) == 3


def test_n_requests_one_image_each(monkeypatch):
    calls = _patch_post(monkeypatch, [_response(_documented(_data_url(PNG, "image/png")))])

    result = generate_images("p", model="m", n=3)

    assert len(calls) == 3
    assert len(result.images) == 3


def test_http_url_is_not_fetched(monkeypatch):
    calls = _patch_post(monkeypatch, [_response(_documented("https://cdn.example.com/x.png"))])

    result = generate_images("p", model="m")

    assert len(calls) == 1  # only the generation call, never a fetch
    assert result.refused
    assert result.ignored == ["remote image url not fetched"]


def test_bad_base64_is_dropped():
    images_ignored: list[str] = []
    data = _documented("data:image/png;base64,@@@not-base64@@@")

    assert extract_images(data, images_ignored) == []
    assert images_ignored == ["invalid base64"]


def test_svg_and_gif_mime_are_rejected():
    svg = _data_url(b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml")
    gif = _data_url(b"GIF89a....", "image/gif")
    ignored: list[str] = []

    assert extract_images(_documented(svg, gif), ignored) == []
    assert ignored == ["disallowed mime type image/svg+xml", "disallowed mime type image/gif"]


def test_unknown_shapes_do_not_crash():
    weird = {"choices": [None, {"message": {"images": ["x", {"image_url": None}], "content": None}}]}
    ignored: list[str] = []

    assert extract_images(weird, ignored) == []
    assert ignored == ["empty image url"]
    assert extract_images({}) == []


# --- refusal / no image -------------------------------------------------------


def test_refusal_text_with_no_image(monkeypatch):
    refusal = {
        "choices": [
            {
                "finish_reason": "content_filter",
                "message": {"content": "I can't create a logo that copies an existing brand."},
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 15, "cost": 0.0001},
    }
    _patch_post(monkeypatch, [_response(refusal)])

    result = generate_images("p", model="m")

    assert result.refused
    assert result.images == []
    assert result.finish_reasons == ["content_filter"]
    assert result.text_replies == ["I can't create a logo that copies an existing brand."]
    assert result.usage["cost"] == 0.0001
    assert result.errors == []


def test_refusal_field(monkeypatch):
    _patch_post(
        monkeypatch,
        [_response({"choices": [{"finish_reason": "stop", "message": {"content": None, "refusal": "No."}}]})],
    )

    result = generate_images("p", model="m")

    assert result.refused
    assert result.text_replies == ["No."]
    assert result.usage == {"prompt_tokens": 0, "completion_tokens": 0, "cost": None}


def test_empty_choices_is_refused_not_an_error(monkeypatch):
    _patch_post(monkeypatch, [_response({"choices": [], "usage": {}})])

    result = generate_images("p", model="m")

    assert result.refused
    assert result.finish_reasons == [None]


# --- transport: retry, deadline, partial failure ------------------------------


def test_retries_429_then_succeeds(monkeypatch):
    _no_sleep(monkeypatch)
    calls = _patch_post(
        monkeypatch, [_response(None, 429), _response(_documented(_data_url(PNG, "image/png")))]
    )

    result = generate_images("p", model="m")

    assert len(calls) == 2
    assert len(result.images) == 1


def test_raises_after_exhausting_retries_on_5xx(monkeypatch):
    _no_sleep(monkeypatch)
    calls = _patch_post(monkeypatch, [_response(None, 503)])

    with pytest.raises(OpenRouterError):
        generate_images("p", model="m")

    assert len(calls) == client_module._MAX_ATTEMPTS


def test_non_transient_4xx_not_retried(monkeypatch):
    _no_sleep(monkeypatch)
    calls = _patch_post(monkeypatch, [_response({"error": "bad"}, 400)])

    with pytest.raises(OpenRouterError):
        generate_images("p", model="m")

    assert len(calls) == 1


def test_partial_failure_keeps_successful_images(monkeypatch):
    _no_sleep(monkeypatch)
    calls = _patch_post(
        monkeypatch,
        [_response(_documented(_data_url(PNG, "image/png"))), _response({"error": "bad"}, 400)],
    )

    result = generate_images("p", model="m", n=2)

    assert len(calls) == 2
    assert len(result.images) == 1
    assert len(result.errors) == 1
    assert not result.refused


def test_hard_deadline_raises(monkeypatch):
    monkeypatch.setattr(client_module, "_HARD_TIMEOUT_MARGIN_SECONDS", 0.2)

    def hangs_forever(*args, **kwargs):
        time.sleep(30)

    monkeypatch.setattr(httpx, "post", hangs_forever)

    with pytest.raises(OpenRouterError, match="hard.*deadline"):
        generate_images("p", model="m", timeout=0.1)


def test_missing_api_key_raises(monkeypatch):
    monkeypatch.setenv("REDOWEBS_OPENROUTER_API_KEY", "")
    get_settings.cache_clear()
    calls = _patch_post(monkeypatch, [_response(_documented())])

    with pytest.raises(OpenRouterError, match="not configured"):
        generate_images("p", model="m")
    assert calls == []
