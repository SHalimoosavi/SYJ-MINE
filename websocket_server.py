"""WebSocket edge-security helpers for the SYJ control plane."""

from __future__ import annotations

from urllib.parse import urlsplit


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _normalise_origin(origin: str) -> str:
    parsed = urlsplit(origin.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname.lower()
    port = parsed.port
    if port is None:
        return f"{parsed.scheme}://{host}"
    return f"{parsed.scheme}://{host}:{port}"


def origin_allowed(origin: str | None, allowed_origins: set[str] | frozenset[str]) -> bool:
    """Return whether a browser Origin is trusted for a WebSocket handshake."""
    if not origin:
        # Non-browser clients do not send Origin. Authentication remains the
        # authority for control operations, so absence of Origin is allowed.
        return True

    normalised = _normalise_origin(origin)
    if not normalised:
        return False
    if normalised in allowed_origins:
        return True

    parsed = urlsplit(normalised)
    if parsed.hostname in LOOPBACK_HOSTS and parsed.scheme in {"http", "https"}:
        return True
    return False
