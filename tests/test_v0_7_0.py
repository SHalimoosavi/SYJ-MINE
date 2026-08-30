import json, socket, threading, time
import pytest

from config import load_config, validate_config
from randomx_worker import (
    RandomXJob,
    RandomXWorker,
    RandomXResult,
    RandomXBackendUnavailable,
    meets_target,
)
from stratum_client import StratumClient, parse_job
from miner_engine import MiningEngine
from node_supervisor import NodeSupervisor, NodeState, Lease


def test_config_v07_schema(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "pool_url": "stratum+tcp://x:3333",
                "wallet_address": "w",
                "worker_name": "syj",
                "pc_threads": 8,
                "termux_threads": 2,
                "psk_secret": "s",
                "tls_enabled": False,
            }
        )
    )
    c = load_config(p)
    assert c["pc_threads"] == 8 and c["tls_enabled"] is False
    with pytest.raises(ValueError):
        validate_config({**c, "pc_threads": 9})


def test_stratum_job_full_monero_shape():
    seed = "11" * 32
    m = {"method": "mining.notify", "params": ["j", "00" * 43, "ff" * 32, 123, seed, "rx/0", True]}
    j = parse_job(m)
    assert (
        j.job_id == "j" and j.height == 123 and j.seed_hash == seed and j.target == (1 << 256) - 1
    )


def test_stratum_mock_session_and_share():
    ready = threading.Event()
    portbox = []

    def server():
        ls = socket.socket()
        ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ls.bind(("127.0.0.1", 0))
        ls.listen(1)
        portbox.append(ls.getsockname()[1])
        ready.set()
        c, _ = ls.accept()
        f = c.makefile("rwb")
        while True:
            line = f.readline()
            if not line:
                break
            x = json.loads(line)
            if x["method"] == "mining.subscribe":
                f.write(
                    (
                        json.dumps({"id": x["id"], "result": [[], "sid"], "error": None}) + "\n"
                    ).encode()
                )
                f.flush()
            elif x["method"] == "mining.authorize":
                f.write(
                    (json.dumps({"id": x["id"], "result": True, "error": None}) + "\n").encode()
                )
                f.write(
                    (
                        json.dumps({"method": "mining.set_target", "params": ["ff" * 32]}) + "\n"
                    ).encode()
                )
                f.write(
                    (
                        json.dumps(
                            {
                                "method": "mining.notify",
                                "params": ["j", "00" * 43, "ff" * 32, 1, "11" * 32, "rx/0", True],
                            }
                        )
                        + "\n"
                    ).encode()
                )
                f.flush()
            elif x["method"] == "mining.submit":
                assert x["params"][1] == "j"
                f.write(
                    (
                        json.dumps({"id": x["id"], "result": {"status": "OK"}, "error": None})
                        + "\n"
                    ).encode()
                )
                f.flush()
                break
        c.close()
        ls.close()

    threading.Thread(target=server, daemon=True).start()
    ready.wait(2)
    jobs = []
    c = StratumClient(
        f"stratum+tcp://127.0.0.1:{portbox[0]}",
        "wallet",
        "worker",
        timeout=2,
        on_job=jobs.append,
        auto_reconnect=False,
    )
    assert c.session() is True
    c.recv_message()  # set_target
    kind, job = c.recv_message()
    assert kind == "job" and jobs and jobs[0].job_id == "j"
    rid = c.submit("j", 1, b"\\x00" * 32)
    kind, ok = c.recv_message()
    assert (
        kind == "share"
        and ok is True
        and c.stats.shares_submitted == 1
        and c.stats.accepted_shares == 1
    )
    c.close()


class FakeNative:
    def __init__(self):
        self.calls = 0
        self.cancelled = False

    def prepare(self, job):
        return 1

    def scan(self, job, worker_id=0, max_nonces=1, stop=None):
        for n in range(job.nonce_start, min(job.nonce_end, job.nonce_start + max_nonces - 1) + 1):
            if stop and stop():
                return
            self.calls += 1
            h = (1).to_bytes(32, "little")
            yield RandomXResult(job.job_id, n, h, meets_target(h, job.target), "fake-test")

    def cancel(self):
        self.cancelled = True

    def stop(self):
        self.cancel()


def test_randomx_worker_queue_scan_and_cancel():
    b = FakeNative()
    w = RandomXWorker(b)
    j = RandomXJob("j", b"0" * 43, b"1" * 32, 2, 10, 20)
    assert w.prepare_job(j) == j
    out = list(w.scan(j, max_nonces=3, worker_id=2))
    assert len(out) == 3 and out[0].nonce == 10
    w.stop()
    assert b.cancelled


class FakeClient:
    def __init__(self):
        self.hashes = 0
        self.submits = []

    def mark_hashes(self, n):
        self.hashes += n

    def mark_stale(self):
        pass

    def submit(self, *args):
        self.submits.append(args)
        return 1


def test_live_engine_streaming_and_shutdown():
    native = FakeNative()
    worker = RandomXWorker(native)
    client = FakeClient()
    from miner_engine import StratumMiningBackend

    backend = StratumMiningBackend(client, worker, chunk_size=4, lease_checker=lambda: True)
    e = MiningEngine(
        mode="termux", execution_policy_authorized=True, backend=backend, telemetry_interval=0.01
    )
    # Direct backend mode is live-equivalent for test injection.
    e.start()

    class J:
        pass

    j = J()
    j.job_id = "j"
    j.blob = "00" * 43
    j.seed_hash = "22" * 32
    j.target = (1 << 256) - 1
    j.algo = "rx/0"
    j.height = 1
    backend.push_job(j)
    time.sleep(0.05)
    e.stop()
    assert client.hashes > 0 and client.submits and e.active_workers == 0
    assert not any(
        t.is_alive() and t.name.startswith("syj-")
        for t in threading.enumerate()
        if t.name in {"syj-stratum", "syj-telemetry"} or t.name.startswith("syj-miner-")
    )


def test_dual_node_lease_handoff_with_engine():
    class E:
        def __init__(self):
            self.starts = 0
            self.stops = 0

        def start(self):
            self.starts += 1
            return True

        def stop(self):
            self.stops += 1

    l = Lease()
    pc = NodeSupervisor("pc", "primary", lease=l)
    term = NodeSupervisor("termux", "fallback", lease=l, engine=E())
    l.release("pc")
    l.acquire("termux", 1)
    term.state = NodeState.FALLBACK_ACTIVE
    msg = pc.notify_resume()
    ack = term.receive_handoff(msg)
    term.complete_fallback_stop()
    pc.complete_primary_handoff()
    assert ack["type"] == "HANDOFF_ACK" and term.state == NodeState.FALLBACK_STANDBY
    assert pc.state == NodeState.PRIMARY_ACTIVE and l.snapshot()[0] == "pc"
