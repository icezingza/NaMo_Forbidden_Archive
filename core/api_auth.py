"""Shared API-key authentication for the NaMo API and the memory service.

Environment variables:
- NAMO_API_KEYS: comma separated keys, optionally "key:plan".
- NAMO_API_KEY: single extra key (also used by the bots when calling the API).
- MEMORY_API_KEY: key for the memory service (falls back to the API keys above).
- NAMO_HOST / HOST: bind address. Without any key the service only starts
  when the bind address is loopback (development mode).
- Only a loopback bind address may run without a key. The bind address is
  taken from the command line (--host), then NAMO_HOST / HOST.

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


def cli_bind_host(argv: list[str] | None = None) -> str | None:
    """Bind address passed on the command line (uvicorn --host ...), if any."""
    import sys

    args = list(sys.argv if argv is None else argv)
    found = None
    for i, arg in enumerate(args):
        if arg == "--host" and i + 1 < len(args):
            found = args[i + 1]
        elif arg.startswith("--host="):
            found = arg.split("=", 1)[1]
    return found.strip() if found and found.strip() else None


def bind_host(default: str = "127.0.0.1") -> str:
    """Actual bind address: the command-line --host wins, then NAMO_HOST/HOST."""
    cli = cli_bind_host()
    if cli:
        return cli
    return (
        os.getenv("NAMO_HOST") or os.getenv("HOST") or os.getenv("UVICORN_HOST") or default
    ).strip()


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
    raise RuntimeError(
        f"{service}: no API key configured and bind address {host!r} is not loopback. "
        "Set NAMO_API_KEYS (or MEMORY_API_KEY for the memory service), bind to 127.0.0.1, "
        "Only a loopback bind address may run without a key."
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
    # Only loopback may serve requests without a key.
    return is_loopback(host)


def media_token(path: str, keys: list[str]) -> str:
    """Token that lets a browser load one media file without sending a header."""
    secret = ("namo-media:" + "|".join(keys)).encode("utf-8")
    return hmac.new(secret, path.encode("utf-8"), "sha256").hexdigest()[:32]


def media_token_valid(path: str, token: str | None, keys: list[str]) -> bool:
    if not token or not keys:
        return False
    return hmac.compare_digest(media_token(path, keys), token)
