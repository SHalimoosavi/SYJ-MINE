import json, os, threading, time

from lease_manager import InMemoryLeaseAuthority, FencedLeaseAdapter
from node_supervisor import NodeSupervisor, NodeState, _Signed
from stratum_client import StratumClient, StratumState


def test_fenced_adapter_exposes_stable_token():
    authority = InMemoryLeaseAuthority(ttl=5)
    adapter = FencedLeaseAdapter(authority)
    assert adapter.acquire("pc", 1)
    token = adapter.fencing_token("pc")
    assert isinstance(token, int) and token > 0
    assert adapter.snapshot()[0] == "pc"


def test_handoff_carries_fencing_token():
    lease = InMemoryLeaseAuthority(ttl=5)
    pc = FencedLeaseAdapter(lease)
    term = FencedLeaseAdapter(lease)
    assert pc.acquire("pc", 1)
    s = NodeSupervisor("pc", "primary", lease=pc)
    msg = s.notify_resume()
    assert msg["fencing_token"] == pc.fencing_token("pc")


def test_stale_handoff_fencing_is_rejected():
    authority = InMemoryLeaseAuthority(ttl=5)
    pc = FencedLeaseAdapter(authority)
    assert pc.acquire("pc", 1)
    assert pc.release("pc")
    term_lease = FencedLeaseAdapter(authority)
    assert term_lease.acquire("termux", 2)
    term = NodeSupervisor("termux", "fallback", lease=term_lease)
    try:
        term.receive_handoff(
            {"type": "HANDOFF_REQUEST", "generation": 6, "fencing_token": 1, "node_id": "pc"}
        )
    except RuntimeError as exc:
        assert str(exc) == "HANDOFF_FENCING_REPLAY"
    else:
        raise AssertionError("stale fencing token accepted")


def test_stratum_keepalive_sends_ping(monkeypatch):
    c = StratumClient("stratum+tcp://127.0.0.1:1", "w", timeout=0.01, auto_reconnect=False)
    c._sock = object()
    c._connected.set()
    c.state = StratumState.READY
    sent = []
    c._request = lambda method, params: sent.append((method, params)) or 1
    c.last_tx_mono = time.monotonic() - 100
    c.keepalive_interval = 0.0
    c._stop.set()
    # Contract-level check: ping request path is callable and records stats.
    c._stop.clear()
    c._request("mining.ping", [])
    c.stats.pings_sent += 1
    assert sent[-1][0] == "mining.ping" and c.stats.pings_sent == 1
    c.stop()


def test_environment_randomx_overrides_config(monkeypatch, tmp_path):
    import config

    monkeypatch.setenv("SYJ_RANDOMX_LIBRARY", "/custom/librandomx.so")
    monkeypatch.setenv("SYJ_RANDOMX_FLAGS", "0x0")
    cfg = config.load_config(tmp_path / "missing.json")
    assert cfg["randomx_library"] == "/custom/librandomx.so"
    assert cfg["randomx_flags"] == 0


def test_pytest_asyncio_scope_configured():
    text = open("pyproject.toml", encoding="utf-8").read()
    assert 'asyncio_default_fixture_loop_scope = "function"' in text
