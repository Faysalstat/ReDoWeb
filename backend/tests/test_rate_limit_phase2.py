"""T9.1: rate limits on the Phase 2 signed-in routes and the user_or_ip key.

The new limits are keyed per user (`user:{id}` from a verified bearer
token, no DB lookup) and fall back to the T9.1a client-IP key (`ip:{addr}`)
without a valid token. The routes' own lookups are faked to 404 at once:
slowapi counts the request before the endpoint body runs, so each limit
still answers 429 at N+1. No AI or HTTP calls.
"""

import types
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from starlette.requests import Request as StarletteRequest

from app import rate_limit
from app.auth.dependencies import get_current_user
from app.auth.jwt import create_access_token, decode_access_token
from app.config import Settings, get_settings
from app.db.session import get_db
from app.main import app
from app.rate_limit import limiter, rate_limit_key, user_or_ip
from app.routers import auth as auth_router
from app.routers import billing as billing_router
from app.routers import brand_images as brand_images_router
from app.routers import drafts as drafts_router
from app.routers import projects as projects_router
from app.services import draft_service

PROJECT = "abcdef12-3456-4789-8abc-def123456789"
DRAFT = "bcdef123-4567-489a-9bcd-ef1234567890"
BASE = f"/api/v1/projects/{PROJECT}/tiers/pro/brand-images"


def _request(headers: dict[str, str] | None = None, peer: str = "203.0.113.7") -> StarletteRequest:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": (peer, 12345),
    }
    return StarletteRequest(scope)


def _bearer(user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


# --- the key function -------------------------------------------------------------


def test_defaults_and_existing_limits_unchanged():
    defaults = {name: field.default for name, field in Settings.model_fields.items()}
    assert defaults["rate_limit_image_run"] == "5/minute;30/day"
    assert defaults["rate_limit_image_select"] == "60/minute"
    assert defaults["rate_limit_image_serve"] == "240/minute"
    assert defaults["rate_limit_draft_save"] == "60/minute"
    assert defaults["rate_limit_auth"] == "10/minute"
    assert defaults["rate_limit_submit"] == "5/minute"
    assert defaults["rate_limit_draft_upload"] == "20/minute"
    assert defaults["rate_limit_checkout"] == "10/minute"
    assert limiter._key_func is rate_limit_key


def test_valid_token_keys_by_user():
    user_id = uuid.uuid4()
    assert user_or_ip(_request(_bearer(user_id))) == f"user:{user_id}"
    # Scheme is case-insensitive, like HTTPBearer.
    token = create_access_token(user_id)
    assert user_or_ip(_request({"Authorization": f"bearer {token}"})) == f"user:{user_id}"


def test_two_users_behind_one_ip_get_different_keys():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert user_or_ip(_request(_bearer(a))) != user_or_ip(_request(_bearer(b)))


def test_no_token_keys_by_the_client_ip():
    assert user_or_ip(_request()) == "ip:203.0.113.7"


@pytest.mark.parametrize(
    "header",
    [
        "Bearer not-a-jwt",
        "Bearer ",
        "Basic dXNlcjpwYXNz",
        "Token abc",
        "",
    ],
)
def test_bad_or_other_auth_headers_fall_back_to_ip(header):
    assert user_or_ip(_request({"Authorization": header})) == "ip:203.0.113.7"


def test_wrong_signature_and_expired_tokens_fall_back_to_ip():
    settings = get_settings()
    user_id = str(uuid.uuid4())
    forged = jwt.encode(
        {"sub": user_id, "exp": datetime.now(timezone.utc) + timedelta(days=1)}, "someone-elses-key", algorithm="HS256"
    )
    expired = jwt.encode(
        {"sub": user_id, "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    for token in (forged, expired):
        assert user_or_ip(_request({"Authorization": f"Bearer {token}"})) == "ip:203.0.113.7"


def test_ip_fallback_uses_the_trusted_proxy_key(monkeypatch):
    settings = types.SimpleNamespace(trusted_proxy_hops=1, trusted_proxy_cidrs="")
    monkeypatch.setattr(rate_limit, "get_settings", lambda: settings)
    request = _request({"X-Forwarded-For": "1.2.3.4, 198.51.100.9"}, peer="100.64.0.2")
    assert user_or_ip(request) == "ip:198.51.100.9"


def test_user_and_ip_keys_cannot_collide():
    user_id = uuid.uuid4()
    assert user_or_ip(_request(_bearer(user_id))).startswith("user:")
    # Even a "peer" that looks like a user id stays in the ip: space.
    assert user_or_ip(_request(peer=str(user_id))) == f"ip:{user_id}"


def _limits(func) -> list:
    return limiter._route_limits[f"{func.__module__}.{func.__name__}"]


def test_new_routes_use_user_or_ip_and_existing_routes_keep_the_ip_key():
    for func in (
        brand_images_router.start_brand_image_run,
        brand_images_router.select_brand_image,
        brand_images_router.serve_brand_image,
        brand_images_router.get_logo_brief,
        brand_images_router.put_logo_brief,
        drafts_router.patch_draft,
        drafts_router.serve_draft_image,
    ):
        assert [lim.key_func for lim in _limits(func)] and all(lim.key_func is user_or_ip for lim in _limits(func))
    for func in (
        auth_router.__dict__[name]
        for name in dir(auth_router)
        if f"{auth_router.__name__}.{name}" in limiter._route_limits
    ):
        assert all(lim.key_func is rate_limit_key for lim in _limits(func))
    for func in (
        projects_router.submit_project,
        projects_router.submit_project_with_brand_assets,
        projects_router.submit_new_site,
        drafts_router.upload_image,
        drafts_router.clear_image,
    ):
        assert all(lim.key_func is rate_limit_key for lim in _limits(func))
    billing_limited = [
        name for name in dir(billing_router) if f"{billing_router.__name__}.{name}" in limiter._route_limits
    ]
    assert billing_limited
    for name in billing_limited:
        assert all(lim.key_func is rate_limit_key for lim in _limits(getattr(billing_router, name)))


# --- the routes over HTTP ---------------------------------------------------------


@pytest.fixture
def client(monkeypatch):
    def _user_from_token(request: Request):
        header = request.headers.get("authorization", "")
        return types.SimpleNamespace(id=decode_access_token(header.partition(" ")[2]), is_admin=False)

    def _no_db():
        yield None

    def _missing_draft(*args, **kwargs):
        raise draft_service.DraftNotFoundError()

    monkeypatch.setattr(brand_images_router, "_fetch_project", lambda db, pid: None)
    monkeypatch.setattr(draft_service, "get_owned_draft", _missing_draft)
    app.dependency_overrides[get_current_user] = _user_from_token
    app.dependency_overrides[get_db] = _no_db
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    try:
        yield TestClient(app)
    finally:
        limiter.reset()
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)


ROUTES = [
    # (method, path, json body, limit N)
    ("post", BASE, None, 5),
    ("post", f"{BASE}/select", {"role": "logo", "candidate_id": "logo1a"}, 60),
    ("get", f"{BASE}/logo1a", None, 240),
    ("get", f"/api/v1/drafts/{DRAFT}/images/abc", None, 240),
    ("patch", f"/api/v1/drafts/{DRAFT}", {"answers": {}}, 60),
    # T10.2: the logo brief uses the select limit on both methods.
    ("get", f"/api/v1/projects/{PROJECT}/logo-brief", None, 60),
    ("put", f"/api/v1/projects/{PROJECT}/logo-brief", {"brand_name": "Acme"}, 60),
]


@pytest.mark.parametrize("method, path, body, limit", ROUTES)
def test_each_new_limit_answers_429_at_n_plus_one_and_only_for_that_user(client, method, path, body, limit):
    me, other = uuid.uuid4(), uuid.uuid4()

    def call(user_id):
        kwargs = {"headers": _bearer(user_id)}
        if body is not None:
            kwargs["json"] = body
        return getattr(client, method)(path, **kwargs).status_code

    codes = [call(me) for _ in range(limit + 1)]
    assert codes[:limit] == [404] * limit
    assert codes[limit] == 429
    # Same IP (TestClient), different user: own bucket.
    assert call(other) == 404


def test_image_run_day_limit(client, monkeypatch):
    """5/minute;30/day: with the minute window moved on every 5 calls, the
    31st call of the day is still refused."""
    import limits.storage.memory as memory_storage

    clock = types.SimpleNamespace(now=1_000_000.0)
    monkeypatch.setattr(memory_storage, "time", types.SimpleNamespace(time=lambda: clock.now))
    limiter.reset()
    me = uuid.uuid4()
    codes = []
    for i in range(31):
        if i and i % 5 == 0:
            clock.now += 61
        codes.append(client.post(BASE, headers=_bearer(me)).status_code)
    assert codes[:30] == [404] * 30
    assert codes[30] == 429


def test_without_a_token_the_new_limits_key_by_ip(client):
    # No bearer: the key is the IP (the route then 401s/404s on its own);
    # here the auth override is replaced by a fixed user so the request
    # reaches the limiter.
    token_user = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id=uuid.uuid4(), is_admin=False)
    codes = [client.post(BASE).status_code for _ in range(6)]
    assert codes[:5] == [404] * 5 and codes[5] == 429
    # A signed-in user on the same IP is not affected by the IP bucket.
    app.dependency_overrides[get_current_user] = token_user
    assert client.post(BASE, headers=_bearer(uuid.uuid4())).status_code == 404
