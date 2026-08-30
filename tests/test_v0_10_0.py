import asyncio, base64, hashlib, json, os, socket, struct, threading, time, urllib.request

from api_auth import APIAuthenticator
from web_api import WebAPI
from web_server import WebServer
from telemetry_exporter import TelemetryExporter
from fleet_protocol import FleetController, HMACAuthenticator
from lease_manager import FencedLeaseAdapter, InMemoryLeaseAuthority


class Engine:
    def __init__(self):
        self.last_hashrate_hps = 100.0
        self.active_workers = 2
        self.last_power_w = 12.0
        self.state = "MINING"
        self.power_provider = None

    def snapshot(self):
        class S:
            pass

        s = S()
        s.last_hashrate_hps = self.last_hashrate_hps
        s.active_workers = self.active_workers
        s.state = self.state
        return s

    def set_thread_limit(self, n):
        self.active_workers = n

    def stop(self):
        self.state = "STOPPED"


class _TestServer:
    def __init__(self, api=None):
        self.server = WebServer(
            api or WebAPI(TelemetryExporter(Engine())), "127.0.0.1", 0, telemetry_interval=0.05
        )
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert self.ready.wait(2)

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def boot():
            await self.server.start()
            self.ready.set()
            await self.server.server.serve_forever()

        try:
            self.loop.run_until_complete(boot())
        except (asyncio.CancelledError, RuntimeError):
            pass

    @property
    def port(self):
        return self.server.port

    @property
    def host(self):
        return self.server.host

    def stop(self):
        fut = asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop)
        fut.result(2)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)
        self.loop.close()


def run_server(api=None):
    return _TestServer(api)


def stop_server(s):
    s.stop()


def http(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as r:
        return r.status, r.read()


def test_web_api_health():
    a = WebAPI()
    out = a.get("/api/v1/health")
    assert out["status"] == "ok" and out["version"] == "0.11.0-RC2"


def test_web_api_telemetry_shape():
    e = Engine()
    a = WebAPI(TelemetryExporter(e))
    out = a.get("/api/v1/telemetry")
    assert out["hashrate_hps"] == 100.0 and "wattage_w" in out and "active_lease" in out


def test_web_api_fleet_shape():
    out = WebAPI().get("/api/v1/fleet")
    assert out["nodes"][0]["node_id"] == "pc"


def test_web_api_pool_without_harness_is_safe():
    out = WebAPI().get("/api/v1/pool")
    assert out["active_pool"] is None and out["running"] is False


def test_web_api_lease_without_authority_is_safe():
    out = WebAPI().get("/api/v1/lease")
    assert out["active"] is False


def test_web_api_audit_is_bounded_and_serializable():
    a = WebAPI()
    a.audit("TEST", value=1)
    assert a.get("/api/v1/audit")["events"][0]["event"] == "TEST"
    json.dumps(a.get("/api/v1/audit"))


def test_api_auth_rejects_empty_secret():
    import pytest

    with pytest.raises(ValueError):
        APIAuthenticator("")


def test_api_auth_hmac_sha256_roundtrip():
    a = APIAuthenticator("secret")
    req = {"method": "fleet.status", "params": {}}
    sig = a.sign(req)
    assert a.constant_time_equal(sig, a.sign(req)) and len(sig) == 64


def test_web_server_static_dashboard():
    s = run_server()
    try:
        status, body = http(s.port, "/")
        assert status == 200 and b"SYJ" in body and b"Network" in body
    finally:
        stop_server(s)


def test_web_server_health_route():
    s = run_server()
    try:
        status, body = http(s.port, "/api/v1/health")
        assert status == 200 and json.loads(body)["status"] == "ok"
    finally:
        stop_server(s)


def test_web_server_telemetry_route():
    s = run_server()
    try:
        status, body = http(s.port, "/api/v1/telemetry")
        assert status == 200 and json.loads(body)["hashrate_hps"] == 100.0
    finally:
        stop_server(s)


def test_web_server_404():
    import pytest

    s = run_server()
    try:
        with pytest.raises(Exception):
            http(s.port, "/not-found")
    finally:
        stop_server(s)


def test_web_server_shutdown_cancels_tasks():
    s = run_server()
    assert s.server is not None
    stop_server(s)
    assert s.server is not None and s.server.server.is_serving() is False


def test_websocket_upgrade_and_telemetry_frame():
    async def scenario():
        s = WebServer(WebAPI(TelemetryExporter(Engine())), "127.0.0.1", 0, telemetry_interval=0.05)
        await s.start()
        r, w = await asyncio.open_connection("127.0.0.1", s.port)
        key = base64.b64encode(os.urandom(16)).decode()
        w.write(
            (
                "GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "
                + key
                + "\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        await w.drain()
        head = await r.readuntil(b"\r\n\r\n")
        assert b"101 Switching Protocols" in head
        first = await asyncio.wait_for(read_frame(r), 1)
        assert b"hello" in first
        second = await asyncio.wait_for(read_frame(r), 1)
        assert b"telemetry" in second
        w.close()
        await w.wait_closed()
        await s.stop()

    asyncio.run(scenario())


async def read_frame(reader):
    h = await reader.readexactly(2)
    n = h[1] & 127
    if n == 126:
        n = struct.unpack("!H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", await reader.readexactly(8))[0]
    return await reader.readexactly(n)


def test_websocket_is_server_to_client_unmasked():
    async def scenario():
        s = WebServer(WebAPI(), "127.0.0.1", 0, telemetry_interval=0.05)
        await s.start()
        r, w = await asyncio.open_connection("127.0.0.1", s.port)
        key = base64.b64encode(os.urandom(16)).decode()
        w.write(
            (
                "GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "
                + key
                + "\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        await w.drain()
        await r.readuntil(b"\r\n\r\n")
        h = await r.readexactly(2)
        assert not (h[1] & 128)
        w.close()
        await w.wait_closed()
        await s.stop()

    asyncio.run(scenario())


def test_web_api_fail_closed_control_without_auth():
    import pytest

    a = WebAPI(execution_authorized=False)
    with pytest.raises(PermissionError):
        a.post_control("/api/v1/control/throttle", {"threads": 1}, False)


def test_web_api_fail_closed_control_with_missing_controller():
    import pytest

    a = WebAPI(execution_authorized=True)
    with pytest.raises(RuntimeError):
        a.post_control("/api/v1/control/throttle", {"threads": 1}, True)


def test_web_api_lease_preserves_single_active_lease():
    authority = InMemoryLeaseAuthority()
    lease = FencedLeaseAdapter(authority)
    assert lease.acquire("pc", 1)
    a = WebAPI(lease=lease)
    out = a.get("/api/v1/lease")
    assert out["active"] and out["owner"] == "pc"
    assert authority.snapshot()[0] == "pc"


def test_web_api_execution_policy_defaults_false():
    assert WebAPI().execution_authorized is False


def test_web_server_default_bind_is_local():
    s = run_server()
    try:
        assert s.host == "127.0.0.1"
    finally:
        stop_server(s)


def test_dashboard_has_required_operations_views():
    from pathlib import Path

    html = Path(__file__).parents[1].joinpath("docs", "index.html").read_text()
    app = Path(__file__).parents[1].joinpath("docs", "app.js").read_text()
    for term in [
        "Network Overview",
        "Node Matrix",
        "Pool Monitor",
        "Lease Inspector",
        "Event Stream",
        "WebSocket",
        "telemetry",
    ]:
        assert term.lower() in (html + app).lower()


def test_no_node_runtime_dependency():
    from pathlib import Path

    root = Path(__file__).parents[1]
    assert not (root / "package.json").exists()
    assert (root / "docs" / "index.html").exists()
