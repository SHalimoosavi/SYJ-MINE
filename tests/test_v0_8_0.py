import json, threading, time
import pytest
from randomx_worker import RandomXJob, RandomXWorker, RandomXResult, meets_target, pack_nonce
from randomx_worker import RandomXDatasetManager
from stratum_client import StratumClient, parse_job
from stratum_test_server import MockStratumServer
from miner_engine import MiningEngine, StratumMiningBackend
from node_supervisor import NodeSupervisor, NodeState, Lease, _Signed
from lease_manager import InMemoryLeaseAuthority


class FakeAPI:
    def __init__(self):
        self.alloc_c = self.alloc_d = self.init_c = self.init_d = self.released = 0
        self.vms = 0

    def alloc_cache(self):
        self.alloc_c += 1
        return self.alloc_c

    def init_cache(self, c, s):
        self.init_c += 1

    def alloc_dataset(self):
        self.alloc_d += 1
        return self.alloc_d

    def init_dataset(self, d, c):
        self.init_d += 1

    def release(self, c, d):
        self.released += 1

    def create_vm(self, c, d):
        self.vms += 1
        return self.vms

    def destroy_vm(self, v):
        self.vms -= 1

    def hash(self, vm, payload):
        return b"\x01" * 32


def test_dataset_cache_reused_and_evicted():
    api = FakeAPI()
    m = RandomXDatasetManager(api)
    c1, d1 = m.ensure(b"1" * 32)
    c2, d2 = m.ensure(b"1" * 32)
    assert (c1, d1) == (c2, d2)
    m.ensure(b"2" * 32)
    assert api.released == 1
    m.teardown()
    assert api.released == 2


def test_nonce_offset_is_protocol_correct_and_range_safe():
    blob = bytearray(43)
    packed = pack_nonce(blob, 0x12345678, 39)
    assert packed[39:43] == bytes.fromhex("78563412")


def test_randomx_cancel_does_not_emit_after_stop():
    class B:
        def prepare(self, j):
            pass

        def scan(self, j, worker_id=0, max_nonces=1, stop=None):
            for n in range(j.nonce_start, j.nonce_end + 1):
                if stop and stop():
                    return
                yield RandomXResult(j.job_id, n, b"\x01" * 32, True, "test")

        def cancel(self):
            pass

    w = RandomXWorker(B())
    j = RandomXJob("j", b"0" * 43, b"1" * 32, 2, 0, 100)
    w.prepare_job(j)
    w.stop()
    assert list(w.scan(j, max_nonces=2)) == []


def test_mock_stratum_full_lifecycle():
    seed = "11" * 32
    job = {
        "method": "mining.notify",
        "params": ["j", "00" * 43, "ff" * 32, 100, seed, "rx/0", True],
    }
    srv = MockStratumServer([job])
    port = srv.start()
    got = []
    c = StratumClient(
        f"stratum+tcp://127.0.0.1:{port}",
        "wallet",
        "worker",
        timeout=2,
        auto_reconnect=False,
        on_job=got.append,
    )
    assert c.session() is True
    kind, j = c.recv_message()
    assert kind == "difficulty"
    kind, j = c.recv_message()
    assert kind == "job" and got[0].job_id == "j"
    c.submit("j", 1, b"\x01" * 32)
    kind, ok = c.recv_message()
    assert kind == "share" and ok
    assert srv.wait_for_method("mining.submit")
    c.close()
    srv.stop()


def test_stratum_reconnect_counter():
    srv = MockStratumServer([])
    port = srv.start()
    c = StratumClient(f"stratum+tcp://127.0.0.1:{port}", "w", timeout=0.2, max_backoff=0.05)
    t = threading.Thread(target=c.run, daemon=True)
    t.start()
    time.sleep(0.15)
    srv.stop()
    time.sleep(0.15)
    c.stop()
    t.join(1)
    assert c.stats.reconnects >= 1


def test_live_engine_requires_fencing_and_stops_cleanly():
    class B:
        def prepare(self, j):
            pass

        def scan(self, j, worker_id=0, max_nonces=1, stop=None):
            for n in range(j.nonce_start, j.nonce_start + max_nonces):
                if stop and stop():
                    return
                yield RandomXResult(j.job_id, n, b"\x01" * 32, True, "test")

        def cancel(self):
            pass

    class C:
        def __init__(self):
            self.hashes = 0
            self.submits = []

        def mark_hashes(self, n):
            self.hashes += n

        def mark_stale(self):
            pass

        def submit(self, *x):
            self.submits.append(x)

    cl = C()
    w = RandomXWorker(B())
    backend = StratumMiningBackend(cl, w, chunk_size=2, lease_checker=lambda: True)
    e = MiningEngine(
        mode="termux", backend=backend, execution_policy_authorized=True, telemetry_interval=0.01
    )
    e.start()

    class J:
        pass

    j = J()
    j.job_id = "j"
    j.blob = "00" * 43
    j.seed_hash = "22" * 32
    j.target = 2**255
    j.algo = "rx/0"
    j.height = 1
    j.nonce_offset = 39
    backend.push_job(j)
    time.sleep(0.06)
    e.stop()
    assert cl.hashes > 0 and cl.submits and e.active_workers == 0


def test_fenced_lease_mutual_exclusion():
    a = InMemoryLeaseAuthority(ttl=5)
    pc = a.acquire("pc", 1)
    assert pc
    assert a.acquire("termux", 2) is None
    assert a.release(pc)
    term = a.acquire("termux", 2)
    assert term.fencing_token > pc.fencing_token


def test_handoff_signature_and_state_machine():
    l = Lease()
    pc = NodeSupervisor("pc", "primary", lease=l)
    term = NodeSupervisor("termux", "fallback", lease=l)
    l.release("pc")
    assert l.acquire("termux", 1)
    term.state = NodeState.FALLBACK_ACTIVE
    msg = pc.notify_resume()
    signer = _Signed("s")
    wire = json.loads(signer.pack(msg))
    assert signer.verify(wire)
    ack = term.receive_handoff(msg)
    assert ack["type"] == "HANDOFF_ACK"
    term.complete_fallback_stop()
    pc.complete_primary_handoff()
    assert l.snapshot()[0] == "pc"


def test_end_to_end_stratum_to_engine_submission():
    class B:
        def prepare(self, j):
            pass

        def scan(self, j, worker_id=0, max_nonces=1, stop=None):
            for n in range(j.nonce_start, min(j.nonce_end, j.nonce_start + max_nonces - 1) + 1):
                if stop and stop():
                    return
                yield RandomXResult(j.job_id, n, b"\x01" * 32, True, "test")

        def cancel(self):
            pass

        def stop(self):
            pass

    seed = "33" * 32
    srv = MockStratumServer(
        [
            {
                "method": "mining.notify",
                "params": ["job-1", "00" * 43, "ff" * 32, 42, seed, "rx/0", True],
            }
        ]
    )
    port = srv.start()
    client = StratumClient(
        f"stratum+tcp://127.0.0.1:{port}", "wallet", "worker", timeout=2, auto_reconnect=False
    )
    worker = RandomXWorker(B())
    backend = StratumMiningBackend(client, worker, chunk_size=4, lease_checker=lambda: True)
    engine = MiningEngine(
        mode="termux", backend=backend, execution_policy_authorized=True, telemetry_interval=0.01
    )
    client.on_job = backend.push_job
    engine.start()
    t = threading.Thread(target=client.run, daemon=True, name="test-stratum")
    t.start()
    assert srv.wait_for_method("mining.submit", 3)
    engine.stop()
    client.stop()
    t.join(1)
    srv.stop()
    assert any(x.get("method") == "mining.submit" for x in srv.received)


def test_network_lease_authority_fences_nodes():
    from lease_manager import LeaseAuthorityServer, NetworkLeaseAuthority

    srv = LeaseAuthorityServer("secret", host="127.0.0.1", port=0, ttl=2)
    port = srv.start()
    a = NetworkLeaseAuthority("127.0.0.1", port, "secret")
    pc = a.acquire("pc", 1)
    assert pc
    assert a.acquire("termux", 2) is None
    assert a.release(pc)
    term = a.acquire("termux", 2)
    assert term and term.fencing_token > pc.fencing_token
    srv.stop()


def test_stratum_recv_timeout_is_nonfatal():
    class TimedFile:
        def readline(self):
            raise TimeoutError("poll timeout")

    c = StratumClient("stratum+tcp://127.0.0.1:1", "wallet", timeout=0.05)
    c._file = TimedFile()
    assert c.recv_message() == ("timeout", None)
    c._file = None


def test_randomx_android_arm_defaults_to_softaes(monkeypatch):
    import randomx_backend as rb

    class Fn:
        def __init__(self, result=0):
            self.result = result

        def __call__(self, *args):
            return self.result

        def __setattr__(self, name, value):
            object.__setattr__(self, name, value)

    class FakeLib:
        def __init__(self):
            self.randomx_get_flags = Fn(8)
            self.randomx_alloc_cache = Fn(1)
            self.randomx_init_cache = Fn()
            self.randomx_release_cache = Fn()
            self.randomx_alloc_dataset = Fn(1)
            self.randomx_dataset_item_count = Fn(1)
            self.randomx_init_dataset = Fn()
            self.randomx_release_dataset = Fn()
            self.randomx_create_vm = Fn(1)
            self.randomx_destroy_vm = Fn()
            self.randomx_calculate_hash = Fn()

    monkeypatch.setattr(rb.ctypes, "CDLL", lambda path: FakeLib())
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    monkeypatch.delenv("SYJ_RANDOMX_FLAGS", raising=False)
    api = rb.RandomXAPI("fake.so")
    assert api.flags == 0


def test_randomx_explicit_flag_overrides_safe_default(monkeypatch):
    import randomx_backend as rb

    class Fn:
        def __init__(self, result=0):
            self.result = result

        def __call__(self, *args):
            return self.result

    class FakeLib:
        randomx_get_flags = Fn(8)
        randomx_alloc_cache = Fn(1)
        randomx_init_cache = Fn()
        randomx_release_cache = Fn()
        randomx_alloc_dataset = Fn(1)
        randomx_dataset_item_count = Fn(1)
        randomx_init_dataset = Fn()
        randomx_release_dataset = Fn()
        randomx_create_vm = Fn(1)
        randomx_destroy_vm = Fn()
        randomx_calculate_hash = Fn()

    monkeypatch.setattr(rb.ctypes, "CDLL", lambda path: FakeLib())
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    api = rb.RandomXAPI("fake.so", flags=24)
    assert api.flags == 24


def test_randomx_worker_accepts_initialized_randomx_api(monkeypatch):
    import randomx_backend as rb

    class Fn:
        def __init__(self, result=0):
            self.result = result

        def __call__(self, *args):
            return self.result

    class FakeLib:
        randomx_get_flags = Fn(0)
        randomx_alloc_cache = Fn(1)
        randomx_init_cache = Fn()
        randomx_release_cache = Fn()
        randomx_alloc_dataset = Fn(1)
        randomx_dataset_item_count = Fn(1)
        randomx_init_dataset = Fn()
        randomx_release_dataset = Fn()
        randomx_create_vm = Fn(1)
        randomx_destroy_vm = Fn()
        randomx_calculate_hash = Fn()

    monkeypatch.setattr(rb.ctypes, "CDLL", lambda path: FakeLib())
    api = rb.RandomXAPI("fake.so", flags=0)
    worker = RandomXWorker(api)
    job = RandomXJob(
        blob=b"0" * 43,
        seed_hash=b"1" * 32,
        target=2,
        algorithm="rx/0",
        nonce_start=0,
        nonce_end=0,
        job_id="api-job",
    )
    worker.prepare_job(job)
    result = next(worker.scan(job, max_nonces=1))
    assert result.job_id == "api-job" and len(result.hash_bytes) == 32
    worker.close()
