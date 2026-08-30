import threading, time, hashlib
import pytest
from miner_engine import MiningEngine, MinerState, ContinuousHashBackend
from power_provider import SoftwarePowerProvider
from node_supervisor import NodeSupervisor, NodeState, Lease


class Clock:
    def __init__(self):
        self.t = 0

    def __call__(self):
        return self.t

    def advance(self, x):
        self.t += x


def test_engine_initial_state(tmp_path):
    assert MiningEngine(tmp_path / "x").state == MinerState.STOPPED


def test_pc_threads(tmp_path):
    assert MiningEngine(tmp_path / "x", mode="pc", pc_threads=8).threads == 8


def test_termux_threads(tmp_path):
    assert MiningEngine(tmp_path / "x", mode="termux").threads == 2


def test_invalid_threads(tmp_path):
    with pytest.raises(ValueError):
        MiningEngine(tmp_path / "x", pc_threads=9)


def test_artifact_constants():
    from miner_engine import EXPECTED_SHA256, EXPECTED_SIZE_BYTES

    assert len(EXPECTED_SHA256) == 64 and EXPECTED_SIZE_BYTES == 1311248


def test_engine_continuous_runtime(tmp_path):
    e = MiningEngine(None, mode="termux", telemetry_interval=0.05)
    assert e.start()
    time.sleep(0.15)
    assert e.state == MinerState.MINING and e.active_workers == 2 and e.jobs_completed > 0
    e.stop()
    assert e.state == MinerState.STOPPED and e.active_workers == 0


def test_duplicate_start(tmp_path):
    e = MiningEngine(None, telemetry_interval=0.1)
    assert e.start()
    assert not e.start()
    e.stop()


def test_pause_resume(tmp_path):
    e = MiningEngine(None, telemetry_interval=0.05)
    e.start()
    e.pause()
    assert e.state == MinerState.PAUSED
    e.resume()
    assert e.state == MinerState.MINING
    e.stop()


def test_clean_shutdown_no_thread_leak(tmp_path):
    e = MiningEngine(None, telemetry_interval=0.02)
    e.start()
    time.sleep(0.05)
    e.stop()
    assert e.active_workers == 0 and e._telemetry_thread is None


def test_power_provider():
    p = SoftwarePowerProvider()
    with pytest.raises(RuntimeError):
        p.sample()
    p.start()
    s = p.sample()
    assert s.provider == "software" and s.watts >= 3.5
    p.stop()


def test_telemetry_stream(tmp_path):
    e = MiningEngine(None, telemetry_interval=0.02, power_provider=SoftwarePowerProvider())
    e.start()
    time.sleep(0.12)
    e.stop()
    assert e.hashrate_history and e.power_history


def test_heartbeat_timeout():
    c = Clock()
    s = NodeSupervisor("termux", "fallback", heartbeat_timeout=30, now=c, lease=Lease())
    s.receive_heartbeat(
        s.heartbeat()
        if False
        else __import__("node_supervisor").Heartbeat("pc", time.time(), 0, None)
    )
    c.advance(30.01)
    assert s.tick() == NodeState.FALLBACK_ACTIVE


def test_heartbeat_under_threshold():
    c = Clock()
    l = Lease()
    s = NodeSupervisor("termux", "fallback", heartbeat_timeout=30, now=c, lease=l)
    s.receive_heartbeat(__import__("node_supervisor").Heartbeat("pc", time.time(), 0, None))
    c.advance(29.9)
    assert s.tick() == NodeState.FALLBACK_STANDBY


def test_lease_mutual_exclusion():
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


def test_failover_lease_denied():
    c = Clock()
    l = Lease()
    l.acquire("pc", 1)
    s = NodeSupervisor("termux", "fallback", heartbeat_timeout=30, now=c, lease=l)
    s.receive_heartbeat(__import__("node_supervisor").Heartbeat("pc", time.time(), 1, "pc"))
    c.advance(31)
    assert s.tick() == NodeState.FALLBACK_STANDBY
    assert "FAILOVER_LEASE_DENIED" in s.events


def test_handoff_sequence():
    l = Lease()
    pc = NodeSupervisor("pc", "primary", lease=l)
    term = NodeSupervisor("termux", "fallback", lease=l)
    l.release("pc")
    l.acquire("termux", 1)
    term.state = NodeState.FALLBACK_ACTIVE
    msg = pc.notify_resume()
    ack = term.receive_handoff(msg)
    term.complete_fallback_stop()
    assert term.state == NodeState.FALLBACK_STANDBY and l.snapshot()[0] is None
    assert ack["type"] == "HANDOFF_ACK"
    pc.complete_primary_handoff()
    assert pc.state == NodeState.PRIMARY_ACTIVE and l.snapshot()[0] == "pc"


def test_handoff_from_standby_is_idempotent():
    l = Lease()
    pc = NodeSupervisor("pc", "primary", lease=l)
    s = NodeSupervisor("termux", "fallback", lease=l)
    msg = pc.notify_resume()
    ack = s.receive_handoff(msg)
    assert ack["type"] == "HANDOFF_ACK" and s.state == NodeState.FALLBACK_STANDBY


def test_pc_only_resume():
    with pytest.raises(RuntimeError):
        NodeSupervisor("termux", "fallback").notify_resume()


def test_invalid_transition():
    s = NodeSupervisor("pc", "primary")
    with pytest.raises(RuntimeError):
        s._transition(NodeState.FALLBACK_ACTIVE)


def test_policy_disabled():
    from miner_engine import EXECUTION_POLICY_AUTHORIZED

    assert EXECUTION_POLICY_AUTHORIZED is False
