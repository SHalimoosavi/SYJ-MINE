import asyncio, json, os, threading, urllib.request
from pathlib import Path
from web_api import WebAPI
from web_server import WebServer
from fleet_protocol import FleetController, HMACAuthenticator
from lease_manager import InMemoryLeaseAuthority, FencedLeaseAdapter


def test_dashboard_has_interactive_control_surface():
    root = Path(__file__).parents[1]
    html = (root / "docs" / "index.html").read_text()
    app = (root / "docs" / "app.js").read_text()
    for term in ["THROTTLE", "HANDOFF", "sessionStorage", "WebSocket", "crypto.subtle"]:
        assert term.lower() in (html + app).lower()


def test_policy_route_is_explicitly_fail_closed():
    out = WebAPI().get("/api/v1/control/policy")
    assert out["fail_closed"] is True
    assert out["controls_available"] is False


def test_options_preflight_is_supported():
    async def scenario():
        s = WebServer(WebAPI(), "127.0.0.1", 0)
        await s.start()
        r, w = await asyncio.open_connection("127.0.0.1", s.port)
        w.write(b"OPTIONS /api/v1/control/throttle HTTP/1.1\r\nHost: localhost\r\n\r\n")
        await w.drain()
        head = await r.readuntil(b"\r\n\r\n")
        assert b"204 No Content" in head and b"X-SYJ-HMAC" in head
        w.close()
        await w.wait_closed()
        await s.stop()

    asyncio.run(scenario())


def test_control_route_rejects_without_authentication():
    import pytest

    with pytest.raises(PermissionError, match="AUTHENTICATION_REQUIRED"):
        WebAPI().post_control("/api/v1/control/throttle", {"threads": 2}, False)


def test_hmac_browser_envelope_is_server_verifiable():
    secret = "control-secret"
    auth = HMACAuthenticator(secret)
    envelope = auth.pack("1", "worker.throttle", {"threads": 2})
    assert auth.verify(envelope).method == "worker.throttle"
