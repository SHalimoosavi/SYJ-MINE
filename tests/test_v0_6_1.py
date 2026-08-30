import json, threading, time
import pytest

from power_provider import SoftwarePowerProvider
from miner_engine import MiningEngine, MinerState, EXECUTION_POLICY_AUTHORIZED
from randomx_worker import (
    RandomXJob,
    RandomXWorker,
    RandomXBackendUnavailable,
    decode_blob,
    pack_nonce,
    target_from_difficulty,
    meets_target,
)
from stratum_client import parse_line, parse_job, parse_stratum_url, StratumClient
from node_supervisor import NodeSupervisor, NodeState, Heartbeat, Lease
from lease_manager import InMemoryLeaseAuthority
from config import load_config, execution_authorized


def test_policy_default_false():
    assert EXECUTION_POLICY_AUTHORIZED is False


def test_config_missing_falls_back(tmp_path):
    c = load_config(tmp_path / "missing.json")
    assert c["execution_policy_authorized"] is False
    assert c["pc_threads"] == 4


def test_config_merge(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"worker_name": "x", "pc_threads": 8}))
    c = load_config(p)
    assert c["worker_name"] == "x"
    assert c["pc_threads"] == 8
    assert c["termux_threads"] == 2


def test_software_provider_lifecycle():
    p = SoftwarePowerProvider()
    p.start()
    s = p.sample()
    p.stop()
    assert s.watts > 0
    assert p.start_count == 1 and p.stop_count == 1 and p.sample_count == 1


def test_deterministic_first_power_sample():
    p = SoftwarePowerProvider()
    e = MiningEngine(mode="termux", power_provider=p, telemetry_interval=0.05)
    assert e.start()
    s = e.snapshot()
    assert s.state == "MINING"
    assert s.last_power_w is not None
    assert len(e.power_history) >= 1
    e.stop()
    assert e.active_workers == 0


def test_periodic_power_samples():
    p = SoftwarePowerProvider()
    e = MiningEngine(mode="termux", power_provider=p, telemetry_interval=0.02)
    assert e.start()
    time.sleep(0.08)
    assert len(e.power_history) >= 2
    e.stop()


def test_provider_counts():
    p = SoftwarePowerProvider()
    e = MiningEngine(mode="termux", power_provider=p, telemetry_interval=0.02)
    e.start()
    e.stop()
    assert p.start_count == 1
    assert p.sample_count >= 2
    assert p.stop_count == 1


def test_no_provider_is_valid():
    e = MiningEngine(mode="termux", power_provider=None, telemetry_interval=0.02)
    assert e.start()
    assert e.snapshot().state == "MINING"
    e.stop()


def test_termux_two_workers():
    e = MiningEngine(mode="termux", telemetry_interval=0.02)
    assert e.start()
    assert e.snapshot().active_workers == 2
    e.stop()


def test_pc_four_workers():
    e = MiningEngine(mode="pc", pc_threads=4, telemetry_interval=0.02)
    assert e.start()
    assert e.snapshot().active_workers == 4
    e.stop()


def test_pause_resume():
    e = MiningEngine(mode="termux", telemetry_interval=0.02)
    e.start()
    assert e.pause()
    assert e.snapshot().state == "PAUSED"
    assert e.resume()
    assert e.snapshot().state == "MINING"
    e.stop()


def test_clean_thread_shutdown():
    e = MiningEngine(mode="termux", telemetry_interval=0.02)
    e.start()
    time.sleep(0.03)
    e.stop()
    time.sleep(0.02)
    names = [t.name for t in threading.enumerate() if t.is_alive()]
    assert not any(n.startswith("syj-miner-") or n == "syj-telemetry" for n in names)


def test_hashrate_available():
    e = MiningEngine(mode="termux", telemetry_interval=0.01)
    e.start()
    time.sleep(0.03)
    assert e.snapshot().last_hashrate_hps is not None
    e.stop()


def test_invalid_threads():
    with pytest.raises(ValueError):
        MiningEngine(mode="pc", pc_threads=9)
    with pytest.raises(ValueError):
        MiningEngine(mode="termux", termux_threads=1)


def test_provider_failure_fails_closed():
    class Bad:
        def start(self):
            raise RuntimeError("boom")

        def sample(self):
            raise RuntimeError("boom")

        def stop(self):
            pass

    e = MiningEngine(mode="termux", power_provider=Bad())
    assert not e.start()
    assert e.state == MinerState.ERROR
    assert e.active_workers == 0


def test_sample_failure_fails_closed():
    class Bad:
        def start(self):
            pass

        def sample(self):
            raise RuntimeError("boom")

        def stop(self):
            pass

    e = MiningEngine(mode="termux", power_provider=Bad(), telemetry_interval=0.01)
    assert not e.start()
    assert e.state == MinerState.ERROR


def test_decode_blob():
    assert decode_blob("00ff") == bytes.fromhex("00ff")


def test_pack_nonce():
    b = bytes(8)
    assert pack_nonce(b, 0x12345678)[-4:] == bytes.fromhex("78563412")


def test_pack_nonce_rejects_range():
    with pytest.raises(ValueError):
        pack_nonce(bytes(8), 0x100000000)


def test_target_difficulty():
    assert target_from_difficulty(1) == 1 << 256


def test_target_invalid():
    with pytest.raises(ValueError):
        target_from_difficulty(0)


def test_meets_target_true():
    assert meets_target((1).to_bytes(32, "little"), 2)


def test_meets_target_false():
    assert not meets_target((3).to_bytes(32, "little"), 2)


def test_randomx_worker_fail_closed():
    w = RandomXWorker()
    j = RandomXJob("j", b"0" * 43, b"", 10)
    with pytest.raises(RandomXBackendUnavailable):
        w.scan(j)


def test_randomx_prepare():
    w = RandomXWorker()
    j = RandomXJob("j", b"0" * 43, b"", 10)
    assert w.prepare_job(j) == j


def test_randomx_stop():
    w = RandomXWorker()
    w.stop()
    assert w._stopped


def test_stratum_url_tcp():
    assert parse_stratum_url("stratum+tcp://example.com:3333") == (
        "stratum+tcp",
        "example.com",
        3333,
    )


def test_stratum_url_ssl():
    assert parse_stratum_url("stratum+ssl://example.com:443")[0] == "stratum+ssl"


def test_stratum_url_invalid():
    with pytest.raises(ValueError):
        parse_stratum_url("http://example.com:80")


def test_parse_line():
    assert parse_line('{"id":1,"result":true}')["id"] == 1


def test_parse_job():
    j = parse_job({"method": "mining.notify", "params": ["abc", "00ff"]})
    assert j.job_id == "abc" and j.blob == "00ff"


def test_client_counters():
    c = StratumClient("stratum+tcp://x:1", "wallet")
    c.handle_message({"method": "mining.notify", "params": ["j", "00"]})
    assert c.stats.jobs_received == 1


def test_client_difficulty():
    c = StratumClient("stratum+tcp://x:1", "wallet")
    assert c.handle_message({"method": "mining.set_difficulty", "params": [100]}) == (
        "difficulty",
        100,
    )


def test_client_target():
    c = StratumClient("stratum+tcp://x:1", "wallet")
    assert c.handle_message({"method": "mining.set_target", "params": ["ff"]}) == ("target", 255)


def test_client_accepted_share():
    c = StratumClient("stratum+tcp://x:1", "wallet")
    assert c.handle_message({"id": 1, "result": True}) == ("share", True)
    assert c.stats.accepted_shares == 1


def test_client_rejected_share():
    c = StratumClient("stratum+tcp://x:1", "wallet")
    assert c.handle_message({"id": 1, "error": [1, "bad", None]}) == ("share", False)
    assert c.stats.rejected_shares == 1


def test_lease_exclusion():
    l = Lease()
    assert l.acquire("pc", 1)
    assert not l.acquire("termux", 2)
    assert l.release("pc")
    assert l.acquire("termux", 2)


def test_lease_generation_replay():
    l = Lease()
    assert l.acquire("pc", 5)
    assert l.release("pc")
    assert not l.acquire("termux", 4)
    assert l.acquire("termux", 5)


def test_primary_initial_state():
    l = Lease()
    s = NodeSupervisor("pc", "primary", lease=l)
    assert s.state == NodeState.PRIMARY_ACTIVE
    assert l.snapshot()[0] == "pc"


def test_termux_initial_state():
    s = NodeSupervisor("termux", "fallback", lease=Lease())
    assert s.state == NodeState.FALLBACK_STANDBY


def test_heartbeat_boundary():
    class C:
        def __init__(self):
            self.t = 0

        def __call__(self):
            return self.t

        def advance(self, x):
            self.t += x

    c = C()
    l = Lease()
    s = NodeSupervisor("termux", "fallback", now=c, lease=l)
    s.receive_heartbeat(Heartbeat("pc", 0, 1, None))
    c.advance(29.99)
    assert s.tick() == NodeState.FALLBACK_STANDBY
    c.advance(0.02)
    assert s.tick() == NodeState.FALLBACK_ACTIVE


def test_failover_denied_when_lease_held():
    class C:
        def __init__(self):
            self.t = 0

        def __call__(self):
            return self.t

        def advance(self, x):
            self.t += x

    c = C()
    l = Lease()
    l.acquire("pc", 1)
    s = NodeSupervisor("termux", "fallback", now=c, lease=l)
    s.receive_heartbeat(Heartbeat("pc", 0, 1, "pc"))
    c.advance(31)
    assert s.tick() == NodeState.FALLBACK_STANDBY
    assert "FAILOVER_LEASE_DENIED" in s.events


def test_handoff_active():
    l = Lease()
    pc = NodeSupervisor("pc", "primary", lease=l)
    term = NodeSupervisor("termux", "fallback", lease=l)
    l.release("pc")
    l.acquire("termux", 1)
    term.state = NodeState.FALLBACK_ACTIVE
    msg = pc.notify_resume()
    ack = term.receive_handoff(msg)
    assert ack["type"] == "HANDOFF_ACK"
    term.complete_fallback_stop()
    pc.complete_primary_handoff()
    assert pc.state == NodeState.PRIMARY_ACTIVE
    assert l.snapshot()[0] == "pc"


def test_handoff_standby_idempotent():
    l = Lease()
    pc = NodeSupervisor("pc", "primary", lease=l)
    term = NodeSupervisor("termux", "fallback", lease=l)
    # Model the real recovery condition: Termux is already standby and
    # the primary has not yet transferred/released its own lease.
    l.release("pc")
    msg = pc.notify_resume()
    ack = term.receive_handoff(msg)
    assert ack["type"] == "HANDOFF_ACK"
    assert term.state == NodeState.FALLBACK_STANDBY
    assert l.snapshot()[0] is None


def test_standby_handoff_rejects_other_owner_release():
    l = Lease()
    l.acquire("other", 1)
    term = NodeSupervisor("termux", "fallback", lease=l)
    with pytest.raises(RuntimeError):
        term.receive_handoff({"type": "HANDOFF_REQUEST", "generation": 1, "node_id": "pc"})


def test_signed_heartbeat_roundtrip():
    from node_supervisor import _Signed

    s = _Signed("secret")
    pkt = json.loads(s.pack({"type": "HEARTBEAT", "node_id": "pc"}))
    assert s.verify(pkt)
    pkt["node_id"] = "evil"
    assert not s.verify(pkt)


def test_authoritative_lease_tokens():
    a = InMemoryLeaseAuthority(ttl=10)
    t = a.acquire("pc", 1)
    assert t and t.fencing_token == 1
    assert a.acquire("termux", 2) is None
    assert a.renew(t).fencing_token == t.fencing_token
    assert a.release(t)
    t2 = a.acquire("termux", 2)
    assert t2.fencing_token > t.fencing_token


def test_authoritative_expiry():
    now = [0.0]
    a = InMemoryLeaseAuthority(ttl=5, clock=lambda: now[0])
    t = a.acquire("pc", 1)
    assert a.acquire("termux", 2) is None
    now[0] = 6
    assert a.acquire("termux", 2) is not None
