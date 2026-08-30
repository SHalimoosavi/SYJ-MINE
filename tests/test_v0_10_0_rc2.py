import asyncio
import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.error
import urllib.request

import pytest

from api_auth import APIAuthenticator
from control_plane_adapter import ControlPlaneAdapter
from fleet_protocol import FleetController
from lease_manager import FencedLeaseAdapter, InMemoryLeaseAuthority
from miner_engine import MiningEngine, MinerState
from web_api import WebAPI
from web_server import WebServer


class RC2Server:
    def __init__(self, api):
        self.loop = asyncio.new_event_loop()
        self.server = WebServer(api, "127.0.0.1", 0, telemetry_interval=0.05)
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="rc2-test-web-loop")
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

    def stop(self):
        fut = asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop)
        fut.result(3)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(3)
        self.loop.close()


def http_json(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
        return r.status, json.loads(r.read())


def test_rc2_adapter_reads_real_engine_state_transitions():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    engine = MiningEngine(mode="termux", telemetry_interval=0.02)
    controller = FleetController("pc", lease, engine=engine, execution_authorized=True)
    adapter = ControlPlaneAdapter(engine=engine, lease=lease, fleet_controller=controller)
    assert adapter.telemetry()["operational_state"] == "STOPPED"
    assert controller.dispatch(_signed_request("miner.start"))["ok"]
    time.sleep(0.08)
    live = adapter.snapshot()
    assert live.miner["state"] == "RUNNING"
    assert live.miner["active_workers"] == 2
    assert live.miner["hashrate_hps"] is not None
    assert any(w["active"] for w in live.workers)
    engine.stop()
    stopped = adapter.telemetry()
    assert stopped["miner_state"] == "STOPPED"
    assert stopped["active_worker_threads"] == 0


def _signed_request(method, params=None):
    auth = APIAuthenticator("rc2-secret")
    return auth.verify(auth.pack(str(time.time_ns()), method, params or {}))


def test_rc2_rest_and_websocket_share_same_authoritative_snapshot():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    engine = MiningEngine(mode="termux", telemetry_interval=0.02)
    controller = FleetController("pc", lease, engine=engine, execution_authorized=True)
    api = WebAPI(
        engine=engine,
        lease=lease,
        node_id="pc",
        execution_authorized=True,
        fleet_controller=controller,
        authenticator=APIAuthenticator("rc2-secret"),
    )
    server = RC2Server(api)
    try:
        status, rest = http_json(server.port, "/api/v1/telemetry")
        assert status == 200
        assert rest["miner_state"] == "STOPPED"

        async def ws_read():
            r, w = await asyncio.open_connection("127.0.0.1", server.port)
            key = base64.b64encode(os.urandom(16)).decode()
            req = (
                f"GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            )
            w.write(req.encode())
            await w.drain()
            await r.readuntil(b"\r\n\r\n")
            await read_ws_frame(r)  # hello
            frame = json.loads((await read_ws_frame(r)).decode())
            w.close()
            await w.wait_closed()
            return frame

        frame = asyncio.run(ws_read())
        assert frame["type"] == "telemetry"
        # Dynamic timestamps/countdown naturally advance between the two reads;
        # all authoritative state fields must remain synchronized.
        for key in rest:
            if key not in {"timestamp", "lease_expires_in_seconds"}:
                assert frame["data"][key] == rest[key]
    finally:
        engine.stop()
        server.stop()


async def read_ws_frame(reader):
    h = await reader.readexactly(2)
    n = h[1] & 127
    if n == 126:
        n = struct.unpack("!H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", await reader.readexactly(8))[0]
    return await reader.readexactly(n)


def test_rc2_fail_closed_control_is_403_over_http():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    engine = MiningEngine(mode="termux", telemetry_interval=0.02)
    controller = FleetController("pc", lease, engine=engine, execution_authorized=False)
    api = WebAPI(
        engine=engine,
        lease=lease,
        node_id="pc",
        execution_authorized=False,
        fleet_controller=controller,
        authenticator=APIAuthenticator("rc2-secret"),
    )
    server = RC2Server(api)
    try:
        auth = APIAuthenticator("rc2-secret")
        body = {"threads": 1}
        envelope = auth.pack(str(time.time_ns()), "worker.throttle", body)
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/api/v1/control/throttle",
            data=json.dumps(body).encode(),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-SYJ-HMAC": auth.sign(envelope),
                "X-SYJ-Request": json.dumps(envelope),
            },
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=3)
        assert exc.value.code == 403
        payload = json.loads(exc.value.read())
        assert payload["error"] == "EXECUTION_POLICY_VIOLATION"
        assert engine.state == MinerState.STOPPED
    finally:
        engine.stop()
        server.stop()


def test_rc2_control_start_stop_uses_fleet_controller_and_lease():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    engine = MiningEngine(mode="termux", telemetry_interval=0.02)
    controller = FleetController("pc", lease, engine=engine, execution_authorized=True)
    api = WebAPI(
        engine=engine,
        lease=lease,
        node_id="pc",
        execution_authorized=True,
        fleet_controller=controller,
        authenticator=APIAuthenticator("rc2-secret"),
    )
    start = api.post_control("/api/v1/control/start", {}, True)
    assert start["ok"] and engine.state == MinerState.MINING
    stop = api.post_control("/api/v1/control/stop", {}, True)
    assert stop["ok"] and engine.state == MinerState.STOPPED


def test_rc2_shutdown_leaves_no_web_or_mining_threads():
    before = {t.name for t in threading.enumerate() if t.is_alive()}
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    engine = MiningEngine(mode="termux", telemetry_interval=0.02)
    controller = FleetController("pc", lease, engine=engine, execution_authorized=True)
    api = WebAPI(
        engine=engine,
        lease=lease,
        node_id="pc",
        execution_authorized=True,
        fleet_controller=controller,
        authenticator=APIAuthenticator("rc2-secret"),
    )
    server = RC2Server(api)
    api.post_control("/api/v1/control/start", {}, True)
    time.sleep(0.05)
    server.stop()
    engine.stop()
    time.sleep(0.05)
    after = {t.name for t in threading.enumerate() if t.is_alive()}
    leaked = after - before
    assert not any(
        name.startswith("syj-miner-")
        or name in {"syj-telemetry", "syj-stratum", "rc2-test-web-loop"}
        for name in leaked
    )


def test_rc2_hmac_canonical_contract_matches_server():
    auth = APIAuthenticator("rc2-secret")
    envelope = auth.pack("1", "worker.throttle", {"threads": 2}, nonce="abc")
    # The browser sends the recursively sorted envelope as JSON. The server's
    # authenticator canonicalizes the object before signing/verifying it.
    assert auth.sign(envelope) == auth.sign(
        json.loads(json.dumps(envelope, sort_keys=True, separators=(",", ":")))
    )


def test_rc2_authenticated_http_start_and_stop_execute_real_engine():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    engine = MiningEngine(mode="termux", telemetry_interval=0.02)
    auth = APIAuthenticator("rc2-secret")
    controller = FleetController("pc", lease, engine=engine, execution_authorized=True)
    api = WebAPI(
        engine=engine,
        lease=lease,
        node_id="pc",
        execution_authorized=True,
        fleet_controller=controller,
        authenticator=auth,
    )
    server = RC2Server(api)
    try:
        for path, method in (
            ("/api/v1/control/start", "miner.start"),
            ("/api/v1/control/stop", "miner.stop"),
        ):
            body = {}
            envelope = auth.pack(str(time.time_ns()), method, body)
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.port}{path}",
                data=b"{}",
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-SYJ-HMAC": auth.sign(envelope),
                    "X-SYJ-Request": json.dumps(envelope),
                },
            )
            with urllib.request.urlopen(request, timeout=3) as response:
                assert response.status == 200
                result = json.loads(response.read())
                assert result["ok"] is True
        assert engine.state == MinerState.STOPPED
    finally:
        engine.stop()
        server.stop()
