import ipaddress
import logging

from fastapi import Request
from slowapi import Limiter

from .config import get_settings

logger = logging.getLogger(__name__)

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_trusted_networks(value: str) -> list[IPNetwork]:
    """Comma-separated CIDRs/addresses -> networks. A bad entry is skipped
    (and logged) rather than trusted."""
    networks: list[IPNetwork] = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning(
                "Ignoring invalid trusted proxy CIDR",
                extra={"event": "rate_limit.invalid_trusted_proxy_cidr", "value": item},
            )
    return networks


def _peer_is_trusted(peer: str | None, networks: list[IPNetwork]) -> bool:
    if not networks:
        return True
    if not peer:
        return False
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(address in network for network in networks)


def resolve_client_ip(
    peer: str | None,
    forwarded_for: list[str],
    trusted_hops: int,
    trusted_networks: list[IPNetwork],
) -> str | None:
    """Pure helper behind client_ip().

    `peer` is the TCP peer (request.client.host), `forwarded_for` every
    X-Forwarded-For header value in order. With trusted_hops == 0, or a peer
    outside trusted_networks, the peer is returned unchanged. Otherwise each
    trusted proxy appended one entry, so the client is the entry trusted_hops
    places from the right; entries further left were written by the client
    and are ignored. A missing, too-short or malformed header falls back to
    the peer (never to a client-written entry).
    """
    if trusted_hops <= 0 or not _peer_is_trusted(peer, trusted_networks):
        return peer
    entries = [entry.strip() for value in forwarded_for for entry in value.split(",")]
    if len(entries) < trusted_hops:
        return peer
    candidate = entries[-trusted_hops]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


def client_ip(request: Request) -> str | None:
    """The real client IP for this request, honouring X-Forwarded-For only
    as configured by trusted_proxy_hops / trusted_proxy_cidrs (config.py).
    With the defaults this is request.client.host, as before."""
    settings = get_settings()
    peer = request.client.host if request.client else None
    if settings.trusted_proxy_hops <= 0:
        # Default: headers aren't even looked at.
        return peer
    return resolve_client_ip(
        peer,
        request.headers.getlist("x-forwarded-for"),
        settings.trusted_proxy_hops,
        parse_trusted_networks(settings.trusted_proxy_cidrs),
    )


def rate_limit_key(request: Request) -> str:
    # Same fallback as slowapi's get_remote_address when there's no client.
    return client_ip(request) or "127.0.0.1"


# Shared Limiter instance -- imported by both main.py (to register it on the
# app + the RateLimitExceeded handler) and individual routers (to decorate
# endpoints), so there's a single source of truth and no circular import.
limiter = Limiter(key_func=rate_limit_key)
