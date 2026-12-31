"""Shared API-key authentication for the NaMo API and the memory service.

Environment variables:
- NAMO_API_KEYS: comma separated keys, optionally "key:plan".
- NAMO_API_KEY: single extra key (also used by the bots when calling the API).
- MEMORY_API_KEY: key for the memory service (falls back to the API keys above).
- NAMO_HOST / HOST: bind address. Without any key the service only starts
  when the bind address is loopback (development mode).
- NAMO_ALLOW_NO_AUTH: set to 1 to allow running without a key on a
  non-loopback bind address (not recommended).

Clients send the key in the X-API-Key header or as "Authorization: Bearer <key>".
"""

from __future__ import annotations

import hmac
import os

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
PUBLIC_PATHS = frozenset({"/health", "/v1/health", "/live", "/ready"})


def _split_keys(raw: str | None) -> list[str]:
    keys: list[str] = []
    for entry in (raw or "").split(","):
        item = entry.strip()
        if not item:
            continue
        key = item.split(":", 1)[0].strip()
        if key:
            keys.append(key)
    return keys


def configured_api_keys() -> list[str]:
    keys = _split_keys(os.getenv("NAMO_API_KEYS"))
    single = os.getenv("NAMO_API_KEY", "").strip()
    if single and single not in keys:
        keys.append(single)
    return keys


def configured_memory_keys() -> list[str]:
    keys = _split_keys(os.getenv("MEMORY_API_KEY"))
    for key in configured_api_keys():
        if key not in keys:
            keys.append(key)
    return keys


def bind_host(default: str = "127.0.0.1") -> str:
    return (os.getenv("NAMO_HOST") or os.getenv("HOST") or default).strip()


def is_loopback(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


def allow_no_auth() -> bool:
    return os.getenv("NAMO_ALLOW_NO_AUTH", "").strip() == "1"


def check_startup(service: str, keys: list[str], host: str | None = None) -> str:
    """Refuse to start without a key unless bound to loopback. Returns a mode label."""
    host = bind_host() if host is None else host
    if keys:
        return "auth"
    if is_loopback(host):
        return "dev-loopback"
    if allow_no_auth():
        return "no-auth-allowed"
    raise RuntimeError(
        f"{service}: no API key configured and bind address {host!r} is not loopback. "
        "Set NAMO_API_KEYS (or MEMORY_API_KEY for the memory service), bind to 127.0.0.1, "
        "or set NAMO_ALLOW_NO_AUTH=1 if you really want an open service."
    )


def extract_key(headers) -> str | None:
    key = headers.get("x-api-key")
    if key:
        return key.strip()
    auth = headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def key_matches(candidate: str | None, keys: list[str]) -> bool:
    if not candidate:
        return False
    ok = False
    for key in keys:
        if hmac.compare_digest(candidate.encode("utf-8"), key.encode("utf-8")):
            ok = True
    return ok


def request_allowed(headers, keys: list[str], host: str | None = None) -> bool:
    if keys:
        return key_matches(extract_key(headers), keys)
    host = bind_host() if host is None else host
    return is_loopback(host) or allow_no_auth()
