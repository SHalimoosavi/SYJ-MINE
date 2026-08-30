import asyncio
import base64
from pathlib import Path

from web_server import WebServer
from websocket_server import origin_allowed


async def _raw_http(port, request):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request.encode())
    await writer.drain()
    data = await reader.read()
    writer.close()
    await writer.wait_closed()
    return data


def _run(coro):
    return asyncio.run(coro)


def test_rc2_static_server_defaults_to_docs():
    server = WebServer(host="127.0.0.1", port=0)
    assert server.static_dir == (Path(__file__).resolve().parents[1] / "docs")


def test_rc2_static_path_traversal_is_rejected():
    async def scenario():
        server = WebServer(host="127.0.0.1", port=0)
        await server.start()
        try:
            request = (
                f"GET /%2e%2e/%2e%2e/web_server.py HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{server.port}\r\nConnection: close\r\n\r\n"
            )
            response = await _raw_http(server.port, request)
            assert b"404 Not Found" in response
            assert b"#!/usr/bin/env python3" not in response
        finally:
            await server.stop()

    _run(scenario())


def test_rc2_cors_does_not_emit_wildcard():
    async def scenario():
        server = WebServer(host="127.0.0.1", port=0)
        await server.start()
        try:
            request = (
                f"GET /api/v1/health HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{server.port}\r\n"
                "Origin: https://evil.example\r\nConnection: close\r\n\r\n"
            )
            response = await _raw_http(server.port, request)
            assert b"403 Forbidden" in response
            assert b"Access-Control-Allow-Origin: *" not in response
        finally:
            await server.stop()

    _run(scenario())


def test_rc2_explicit_pages_origin_is_allowlisted():
    server = WebServer(
        host="127.0.0.1",
        port=0,
        allowed_origins={"https://shalimoosavi.github.io"},
    )
    assert server._origin_is_allowed("https://shalimoosavi.github.io")
    assert not server._origin_is_allowed("https://evil.example")


def test_rc2_loopback_origin_is_allowed_for_local_operator_console():
    assert origin_allowed("http://127.0.0.1:8081", frozenset())
    assert origin_allowed("http://localhost:8081", frozenset())
    assert not origin_allowed("https://evil.example", frozenset())


def test_rc2_websocket_rejects_untrusted_origin_before_handshake():
    async def scenario():
        server = WebServer(host="127.0.0.1", port=0)
        await server.start()
        try:
            key = base64.b64encode(b"0123456789abcdef").decode()
            request = (
                "GET /ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{server.port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Origin: https://evil.example\r\n\r\n"
            )
            response = await _raw_http(server.port, request)
            assert b"403 Forbidden" in response
            assert b"101 Switching Protocols" not in response
        finally:
            await server.stop()

    _run(scenario())


def test_rc2_websocket_accepts_trusted_loopback_origin():
    async def scenario():
        server = WebServer(host="127.0.0.1", port=0)
        await server.start()
        try:
            key = base64.b64encode(b"0123456789abcdef").decode()
            request = (
                "GET /ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{server.port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Origin: http://127.0.0.1:8081\r\n\r\n"
            )
            reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.write(request.encode())
            await writer.drain()
            response = await reader.readuntil(b"\r\n\r\n")
            assert b"101 Switching Protocols" in response
            writer.close()
            await writer.wait_closed()
        finally:
            await server.stop()

    _run(scenario())


def test_rc2_frontend_uses_session_storage_only():
    source = (Path(__file__).resolve().parents[1] / "docs" / "app.js").read_text()
    assert "sessionStorage" in source
    assert "localStorage" not in source
    assert 'storage.setItem("syj.secret"' in source


def test_rc2_pages_workflow_is_locked_to_actions_deployment():
    source = (Path(__file__).resolve().parents[1] / ".github/workflows/pages.yml").read_text()
    assert "pages: write" in source
    assert "id-token: write" in source
    assert 'group: "pages"' in source
    assert "cancel-in-progress: false" in source
    assert "path: docs" in source
