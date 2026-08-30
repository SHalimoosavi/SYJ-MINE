import math, time
from pathlib import Path
import pytest
from power_provider import SoftwarePowerProvider
from miner_engine import MinerState, MiningEngine, EXPECTED_SHA256, EXPECTED_SIZE_BYTES
from node_supervisor import NodeSupervisor, NodeState, Heartbeat


class FakeClock:
    def __init__(self):
        self.v = 0.0

    def __call__(self):
        return self.v

    def advance(self, x):
        self.v += x


def test_software_power_provider_curve():
    c = FakeClock()
    p = SoftwarePowerProvider(4, 6, 10, 5, clock=c)
    p.start()
    s0 = p.sample()
    c.advance(2.5)
    s1 = p.sample()
    c.advance(2.5)
    s2 = p.sample()
    assert all(s.watts >= 4 for s in (s0, s1, s2))
    assert max(s.watts for s in (s0, s1, s2)) <= 10
    assert s0.provider == "software" and math.isclose(s1.current_a, s1.watts / 5)


def test_power_provider_requires_start():
    with pytest.raises(RuntimeError):
        SoftwarePowerProvider().sample()


def test_artifact_constants_pinned():
    assert len(EXPECTED_SHA256) == 64 and EXPECTED_SIZE_BYTES == 1311248


def test_engine_thread_modes(tmp_path):
    e = MiningEngine(tmp_path / "x", mode="pc", pc_threads=4, termux_threads=2)
    assert (
        e.threads == 4
        and "--threads" in e.command()
        and e.command()[e.command().index("--threads") + 1] == "4"
    )
    e.mode = e.mode.TERMUX
    assert e.threads == 2


def test_engine_initial_state(tmp_path):
    e = MiningEngine(tmp_path / "x")
    assert e.state == MinerState.STOPPED
    snap = e.snapshot()
    assert snap.uptime_seconds == 0 and snap.error is None


def test_termux_failover():
    c = FakeClock()
    s = NodeSupervisor("termux", "termux", heartbeat_timeout=30, now=c)
    s.receive_heartbeat(Heartbeat("pc", time.time()))
    assert s.state == NodeState.FALLBACK_STANDBY
    c.advance(30.1)
    assert s.tick() == NodeState.FALLBACK_ACTIVE
    assert "AUTOMATIC_FAILOVER" in s.events


def test_heartbeat_prevents_failover():
    c = FakeClock()
    s = NodeSupervisor("termux", "termux", heartbeat_timeout=30, now=c)
    s.receive_heartbeat(Heartbeat("pc", time.time()))
    c.advance(20)
    s.receive_heartbeat(Heartbeat("pc", time.time()))
    c.advance(20)
    assert s.tick() == NodeState.FALLBACK_STANDBY


def test_single_command_resume_handoff():
    pc = NodeSupervisor("pc", "pc")
    term = NodeSupervisor("termux", "termux")
    msg = pc.notify_resume()
    assert pc.state == NodeState.HANDOFF_IN_PROGRESS
    term.receive_resume(msg)
    assert term.state == NodeState.FALLBACK_STANDBY
    pc.complete_primary_handoff()
    assert pc.state == NodeState.PRIMARY_ACTIVE


def test_resume_only_pc():
    with pytest.raises(RuntimeError):
        NodeSupervisor("termux", "termux").notify_resume()


def test_engine_telemetry_with_software_power(tmp_path):
    from power_provider import SoftwarePowerProvider

    e = MiningEngine(tmp_path / "x", power_provider=SoftwarePowerProvider())
    assert e.power_history == [] and e.thermal_history == []


def test_termux_no_heartbeat_fails_over():
    c = FakeClock()
    s = NodeSupervisor("termux", "termux", heartbeat_timeout=30, now=c)
    c.advance(30.01)
    assert s.tick() == NodeState.FALLBACK_ACTIVE


def test_control_message_signature():
    import node_supervisor

    pc = NodeSupervisor("pc", "pc")
    term = NodeSupervisor("termux", "termux")
    server = node_supervisor.ControlServer(term, "secret", port=0)
    port = server.start()
    client = node_supervisor.ControlClient("127.0.0.1", port, "secret")
    client.send_resume(1)
    time.sleep(0.05)
    assert term.state == NodeState.FALLBACK_STANDBY
    server.stop()
