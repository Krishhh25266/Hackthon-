"""Only public http(s) URLs are researched.

Firecrawl fetches pages on its own servers, but we still refuse URLs that point
at private, loopback, link-local or internal hosts: they can't be legitimate
public competitor information, and refusing them keeps the backend safe if a
self-hosted extractor is ever used.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

_BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".intranet", ".lan", ".home.arpa")


def is_public_http_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    if parts.username or parts.password:
        return False
    if port not in (None, 80, 443):
        return False
    host = parts.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES) or "." not in host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True  # a public-looking hostname
    return ip.is_global and not ip.is_multicast


def hostname(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower().removeprefix("www.") if host else None
