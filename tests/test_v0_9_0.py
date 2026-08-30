import json
import socket
import ssl
import threading
import time
from urllib.request import urlopen

import pytest

from fleet_protocol import (
    HMACAuthenticator,
    FleetController,
    FleetServer,
    AuthenticationError,
    AuthorizationError,
    ReplayError,
)
from lease_manager import InMemoryLeaseAuthority, FencedLeaseAdapter
from metrics_server import MetricsServer
from stratum_pool_harness import (
    PoolEndpoint,
    StratumPoolHarness,
    TLSConfigurationError,
    KeepaliveTimeout,
)
from telemetry_exporter import TelemetryExporter
from power_provider import SoftwarePowerProvider


class FakeEngine:
    def __init__(self):
        self.last_hashrate_hps = 123.4
        self.last_power_w = 7.5
        self.power_provider = None
        self.stopped = False
        self.limit = 2

    def snapshot(self):
        class S:
            last_hashrate_hps = 123.4
            active_workers = 2
            state = "MINING"

        return S()

    def set_thread_limit(self, n):
        self.limit = n

    def stop(self):
        self.stopped = True


def test_telemetry_snapshot_exposes_required_fields():
    engine = FakeEngine()

    class Stats:
        accepted_shares = 7
        rejected_shares = 2
        reconnects = 3
        connection_errors = 1

    class Client:
        stats = Stats()
        last_socket_latency_ms = 12.5
        state = "READY"

    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    s = TelemetryExporter(engine, Client(), lease).snapshot().to_dict()
    for key in (
        "hashrate_hps",
        "active_worker_threads",
        "accepted_shares",
        "rejected_shares",
        "socket_latency_ms",
        "voltage_v",
        "current_a",
        "wattage_w",
        "active_lease",
    ):
        assert key in s
    assert s["active_lease"] is True and s["lease_owner"] == "pc"


def test_telemetry_power_values_are_exported():
    engine = FakeEngine()
    engine.power_provider = SoftwarePowerProvider()
    engine.power_provider.start()
    engine.power_provider.sample()
    s = TelemetryExporter(engine).snapshot()
    assert s.voltage_v == 5.0 and s.current_a is not None and s.wattage_w is not None
    engine.power_provider.stop()


def test_prometheus_export_has_required_metrics():
    text = TelemetryExporter(FakeEngine()).prometheus()
    assert "syj_hashrate_hps" in text
    assert "syj_active_worker_threads" in text
    assert "syj_accepted_shares" in text
    assert "syj_rejected_shares" in text
    assert "syj_socket_latency_ms" in text
    assert "syj_voltage_volts" in text
    assert "syj_current_amps" in text
    assert "syj_wattage_watts" in text
    assert "syj_active_lease" in text


def test_metrics_server_json_and_prometheus_shutdown():
    server = MetricsServer(TelemetryExporter(FakeEngine()), port=0)
    port = server.start()
    with urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2) as r:
        assert r.status == 200 and b"syj_hashrate_hps" in r.read()
    with urlopen(f"http://127.0.0.1:{port}/metrics.json", timeout=2) as r:
        assert json.loads(r.read())["active_worker_threads"] == 2
    server.stop()
    assert not server.running
    assert not any(t.is_alive() and t.name == "syj-metrics-server" for t in threading.enumerate())


def test_metrics_server_health_and_404():
    server = MetricsServer(TelemetryExporter(FakeEngine()), port=0)
    port = server.start()
    with urlopen(f"http://127.0.0.1:{port}/health") as r:
        assert json.loads(r.read())["status"] == "ok"
    with pytest.raises(Exception):
        urlopen(f"http://127.0.0.1:{port}/missing")
    server.stop()


def test_pool_priority_failover():
    calls = []

    class C:
        connected = True

        def connect(self):
            calls.append(self.url)

        def close(self):
            pass

        def _request(self, *a):
            pass

    def factory(url):
        c = C()
        c.url = url

        def connect():
            calls.append(url)
            if "primary" in url:
                raise ConnectionError("primary down")

        c.connect = connect
        return c

    h = StratumPoolHarness(
        [
            PoolEndpoint("stratum+tcp://primary:3333", "primary", 0),
            PoolEndpoint("stratum+tcp://backup:3333", "backup", 1),
        ],
        factory,
    )
    c = h.run_once()
    assert c is not None and h.active_pool.name == "backup" and h.failover_count == 1


def test_pool_exponential_backoff_caps():
    h = StratumPoolHarness(
        ["stratum+tcp://p:1"], lambda _: None, reconnect_initial=1, reconnect_max=4
    )
    assert h.reconnect_initial == 1 and h.reconnect_max == 4


def test_tls_requires_hostname_verification():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    with pytest.raises(TLSConfigurationError):
        from stratum_pool_harness import validate_tls_sni

        validate_tls_sni("stratum+ssl://example.com:443", ctx)


def test_tls_sni_uses_hostname(monkeypatch):
    from stratum_pool_harness import open_tls_socket

    seen = {}

    class Raw:
        def close(self):
            pass

    class Ctx:
        check_hostname = True
        verify_mode = ssl.CERT_REQUIRED

        def wrap_socket(self, raw, server_hostname):
            seen["host"] = server_hostname
            return raw

    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout: Raw())
    s = open_tls_socket("stratum+ssl://pool.example:443", context=Ctx())
    assert seen["host"] == "pool.example"
    s.close()


def test_keepalive_timeout_closes_client():
    class C:
        connected = True

        def _request(self, *a):
            pass

        def close(self):
            self.closed = True
            self.connected = False

    h = StratumPoolHarness(
        ["stratum+tcp://p:1"], lambda _: C(), keepalive_interval=1, pong_timeout=0.1
    )
    h._client = C()
    h.active_pool = PoolEndpoint("stratum+tcp://p:1", "p")
    h._ping_outstanding = True
    h.last_ping_mono = time.monotonic() - 1
    with pytest.raises(KeepaliveTimeout):
        h.enforce_keepalive()
    assert getattr(h._client, "closed", False)


def test_fleet_hmac_signature_and_replay_protection():
    auth = HMACAuthenticator("secret")
    msg = auth.pack(1, "fleet.status")
    req = auth.verify(msg)
    assert req.method == "fleet.status"
    controller = FleetController(
        "pc", FencedLeaseAdapter(InMemoryLeaseAuthority()), execution_authorized=False
    )
    assert controller.dispatch(req)["ok"]
    with pytest.raises(ReplayError):
        controller.dispatch(req)


def test_fleet_rejects_tampered_signature():
    auth = HMACAuthenticator("secret")
    msg = auth.pack(1, "fleet.status")
    msg["params"] = {"tampered": True}
    with pytest.raises(AuthenticationError):
        auth.verify(msg)


def test_fleet_mutation_is_fail_closed_by_default():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    c = FleetController("pc", lease, engine=FakeEngine())
    with pytest.raises(AuthorizationError):
        c.dispatch(auth_req("worker.throttle", {"threads": 1}))


def auth_req(method, params):
    return HMACAuthenticator("secret").verify(
        HMACAuthenticator("secret").pack(1, method, params, nonce=str(time.time_ns()))
    )


def test_fleet_worker_throttle_requires_authorization_and_lease():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("pc", 1)
    e = FakeEngine()
    c = FleetController("pc", lease, e, execution_authorized=True)
    result = c.dispatch(auth_req("worker.throttle", {"threads": 1}))
    assert result["result"]["threads"] == 1 and e.limit == 1


def test_fleet_worker_throttle_rejects_non_owner():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    assert lease.acquire("termux", 1)
    c = FleetController("pc", lease, FakeEngine(), execution_authorized=True)
    with pytest.raises(Exception):
        c.dispatch(auth_req("worker.throttle", {"threads": 1}))


def test_fleet_atomic_handoff_preserves_single_owner():
    authority = InMemoryLeaseAuthority()
    lease = FencedLeaseAdapter(authority)
    assert lease.acquire("pc", 1)
    c = FleetController("pc", lease, FakeEngine(), execution_authorized=True)
    result = c.dispatch(auth_req("lease.handoff", {"target_node": "termux", "generation": 2}))
    assert result["result"]["transferred"] is True
    owner = authority.snapshot()[0]
    assert owner == "termux"
    assert not lease.release("pc")


def test_fleet_status_is_read_only_when_execution_disabled():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    c = FleetController("pc", lease, execution_authorized=False)
    result = c.dispatch(auth_req("fleet.status", {}))
    assert result["result"]["execution_policy_authorized"] is False


def test_fleet_server_round_trip():
    lease = FencedLeaseAdapter(InMemoryLeaseAuthority())
    auth = HMACAuthenticator("secret")
    controller = FleetController("pc", lease, execution_authorized=False)
    server = FleetServer(controller, auth, port=0)
    port = server.start()
    from fleet_protocol import FleetClient

    assert FleetClient("127.0.0.1", port, auth).call("fleet.status")["node_id"] == "pc"
    server.stop()
    assert not any(t.is_alive() and t.name.startswith("syj-fleet") for t in threading.enumerate())


def test_engine_thread_limit_is_bounded():
    from miner_engine import MiningEngine

    e = MiningEngine(mode="pc", pc_threads=2, termux_threads=2)
    assert e.thread_limit == 2
    with pytest.raises(ValueError):
        e.set_thread_limit(3)


def test_pool_stop_has_no_harness_thread_leak():
    h = StratumPoolHarness(
        ["stratum+tcp://127.0.0.1:1"], lambda _: None, reconnect_initial=0.01, reconnect_max=0.02
    )
    h.start()
    time.sleep(0.03)
    h.stop()
    assert not h.running
    assert not any(t.is_alive() and t.name == "syj-pool-harness" for t in threading.enumerate())


def test_fleet_auth_secret_must_exist():
    with pytest.raises(ValueError):
        HMACAuthenticator("")
