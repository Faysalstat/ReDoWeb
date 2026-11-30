"""T9.1a: the rate-limit key / client IP behind a reverse proxy (Railway).

X-Forwarded-For is only read when trusted_proxy_hops > 0 (and, if
trusted_proxy_cidrs is set, only from a peer inside it); the client is the
entry trusted_proxy_hops places from the right, so client-written entries
never change the key. Defaults = the TCP peer, as before.
"""

import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.requests import Request as StarletteRequest

from app import rate_limit
from app.config import Settings, get_settings
from app.rate_limit import client_ip, limiter, parse_trusted_networks, rate_limit_key, resolve_client_ip

PROXY = "100.64.0.2"
CLIENT = "203.0.113.7"


def _request(peer: str | None, *forwarded_for: str) -> StarletteRequest:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded_for]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
        "client": (peer, 12345) if peer is not None else None,
    }
    return StarletteRequest(scope)


@pytest.fixture
def proxy_settings(monkeypatch):
    def apply(hops: int = 0, cidrs: str = ""):
        settings = SimpleNamespace(trusted_proxy_hops=hops, trusted_proxy_cidrs=cidrs)
        monkeypatch.setattr(rate_limit, "get_settings", lambda: settings)

    return apply


def test_defaults_keep_todays_behaviour():
    # Code defaults (not a local .env).
    defaults = {name: field.default for name, field in Settings.model_fields.items()}
    assert defaults["trusted_proxy_hops"] == 0
    assert defaults["trusted_proxy_cidrs"] == ""
    # Existing limits unchanged.
    assert defaults["rate_limit_auth"] == "10/minute"
    assert defaults["rate_limit_submit"] == "5/minute"
    assert defaults["rate_limit_draft_upload"] == "20/minute"
    assert defaults["rate_limit_checkout"] == "10/minute"
    assert limiter._key_func is rate_limit_key


def test_direct_client_is_the_peer(proxy_settings):
    proxy_settings(hops=0)
    assert client_ip(_request(CLIENT)) == CLIENT
    assert rate_limit_key(_request(CLIENT)) == CLIENT


def test_header_ignored_when_no_proxy_is_trusted(proxy_settings):
    # Local/default: a client-sent header never changes the key.
    proxy_settings(hops=0)
    assert rate_limit_key(_request(CLIENT, "1.2.3.4")) == CLIENT


def test_no_client_falls_back_like_get_remote_address(proxy_settings):
    proxy_settings(hops=0)
    assert client_ip(_request(None)) is None
    assert rate_limit_key(_request(None)) == "127.0.0.1"


def test_one_trusted_hop_uses_the_forwarded_client(proxy_settings):
    proxy_settings(hops=1)
    assert rate_limit_key(_request(PROXY, CLIENT)) == CLIENT


def test_spoofed_entry_through_the_proxy_is_ignored(proxy_settings):
    # The client sent "X-Forwarded-For: 1.2.3.4"; the proxy appended the real IP.
    proxy_settings(hops=1)
    assert rate_limit_key(_request(PROXY, f"1.2.3.4, {CLIENT}")) == CLIENT


def test_spoofed_header_from_untrusted_peer_is_ignored(proxy_settings):
    proxy_settings(hops=1, cidrs="100.64.0.0/10")
    assert rate_limit_key(_request(CLIENT, "1.2.3.4")) == CLIENT


def test_trusted_peer_inside_cidr_is_honoured(proxy_settings):
    proxy_settings(hops=1, cidrs="10.0.0.0/8, 100.64.0.0/10")
    assert rate_limit_key(_request(PROXY, CLIENT)) == CLIENT


def test_multiple_hops(proxy_settings):
    proxy_settings(hops=2)
    # spoofed, client, first proxy (peer is the second proxy)
    assert rate_limit_key(_request(PROXY, f"9.9.9.9, {CLIENT}, 10.0.0.5")) == CLIENT
    # The same entries split over two headers.
    assert rate_limit_key(_request(PROXY, f"9.9.9.9, {CLIENT}", "10.0.0.5")) == CLIENT


@pytest.mark.parametrize(
    "header",
    ["", "   ", "not-an-ip", "1.2.3.4, garbage", "1.2.3.4,", "300.1.1.1"],
)
def test_malformed_header_falls_back_to_peer(proxy_settings, header):
    proxy_settings(hops=1)
    assert rate_limit_key(_request(PROXY, header)) == PROXY


def test_missing_or_short_header_falls_back_to_peer(proxy_settings):
    proxy_settings(hops=2)
    assert rate_limit_key(_request(PROXY)) == PROXY
    # Fewer entries than hops: never fall back to a client-written entry.
    assert rate_limit_key(_request(PROXY, CLIENT)) == PROXY


def test_ipv6_entry_is_normalised():
    assert resolve_client_ip(PROXY, ["2001:DB8::1"], 1, []) == "2001:db8::1"


def test_invalid_cidr_entries_are_skipped():
    networks = parse_trusted_networks("10.0.0.0/8, nonsense, ,fd00::/8")
    assert [str(n) for n in networks] == ["10.0.0.0/8", "fd00::/8"]


def test_non_ip_peer_is_untrusted_when_cidrs_set():
    networks = parse_trusted_networks("10.0.0.0/8")
    assert resolve_client_ip("testclient", [CLIENT], 1, networks) == "testclient"


def test_submitted_ip_uses_the_same_helper(proxy_settings):
    from app.routers.projects import _client_ip

    proxy_settings(hops=0)
    assert _client_ip(_request(CLIENT, "1.2.3.4")) == CLIENT
    proxy_settings(hops=1)
    assert _client_ip(_request(PROXY, CLIENT)) == CLIENT


def _limited_app() -> FastAPI:
    test_limiter = Limiter(key_func=rate_limit_key)
    app = FastAPI()
    app.state.limiter = test_limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    @app.get("/limited")
    @test_limiter.limit("1/minute")
    def limited(request: Request):
        return {"ok": True}

    return app


def test_clients_behind_the_proxy_get_separate_buckets(proxy_settings):
    proxy_settings(hops=1)
    client = TestClient(_limited_app())
    assert client.get("/limited", headers={"X-Forwarded-For": "198.51.100.1"}).status_code == 200
    assert client.get("/limited", headers={"X-Forwarded-For": "198.51.100.2"}).status_code == 200
    assert client.get("/limited", headers={"X-Forwarded-For": "198.51.100.1"}).status_code == 429


def test_without_trusted_hops_spoofing_does_not_dodge_the_limit(proxy_settings):
    proxy_settings(hops=0)
    client = TestClient(_limited_app())
    assert client.get("/limited", headers={"X-Forwarded-For": "198.51.100.1"}).status_code == 200
    assert client.get("/limited", headers={"X-Forwarded-For": "198.51.100.2"}).status_code == 429


def test_real_settings_are_read(monkeypatch):
    monkeypatch.setenv("REDOWEBS_TRUSTED_PROXY_HOPS", "1")
    get_settings.cache_clear()
    try:
        assert rate_limit_key(_request(PROXY, CLIENT)) == CLIENT
    finally:
        monkeypatch.delenv("REDOWEBS_TRUSTED_PROXY_HOPS")
        get_settings.cache_clear()


# --- POST /crawl records the same client IP (T9.3a, from the T9.1a review) ---


class _CrawlSession:
    def __init__(self):
        self.added: list = []

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        for obj in self.added:
            if getattr(obj, "id", "") is None:
                obj.id = uuid.uuid4()

    def commit(self):
        pass


def _post_crawl(monkeypatch, peer_headers: dict) -> _CrawlSession:
    from app.crawler.errors import CrawlError
    from app.db.session import get_db
    from app.main import app
    from app.models import Project, SubmissionLog
    from app.routers import crawl as crawl_router

    session = _CrawlSession()

    def fail_crawl(project_id, url):
        raise CrawlError("stop here")

    monkeypatch.setattr(crawl_router, "run_crawl", fail_crawl)

    def _get_db():
        yield session

    app.dependency_overrides[get_db] = _get_db
    try:
        response = TestClient(app, client=(CLIENT if not peer_headers else PROXY, 5000)).post(
            "/api/v1/crawl", json={"url": "https://example.com/", "tos_accepted": True}, headers=peer_headers
        )
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 422
    session.project = next(obj for obj in session.added if isinstance(obj, Project))
    session.log = next(obj for obj in session.added if isinstance(obj, SubmissionLog))
    return session


def test_crawl_records_the_peer_ip_by_default(monkeypatch, proxy_settings):
    proxy_settings(hops=0)
    session = _post_crawl(monkeypatch, {})
    assert session.project.submitted_ip == CLIENT
    assert session.log.ip == CLIENT


def test_crawl_ignores_forwarded_for_by_default(monkeypatch, proxy_settings):
    proxy_settings(hops=0)
    session = _post_crawl(monkeypatch, {"X-Forwarded-For": "1.2.3.4"})
    assert session.project.submitted_ip == PROXY
    assert session.log.ip == PROXY


def test_crawl_uses_the_trusted_client_ip_behind_a_proxy(monkeypatch, proxy_settings):
    proxy_settings(hops=1)
    session = _post_crawl(monkeypatch, {"X-Forwarded-For": CLIENT})
    assert session.project.submitted_ip == CLIENT
    assert session.log.ip == CLIENT
