from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from typing import Optional
import hashlib
import os
import signal
import threading
import time

from power_provider import PowerProvider

EXPECTED_SHA256 = "7149e7179574a7e64e0c3f819779306f0080c3eaad822b074960b7dcc2473d4d"
EXPECTED_SIZE = 1_311_248
# Backward-compatible public name retained for v0.5.x regression tests.
EXPECTED_SIZE_BYTES = EXPECTED_SIZE
EXECUTION_POLICY_AUTHORIZED = False


class MinerState(str, Enum):
    INITIALIZING = "INITIALIZING"
    MINING = "MINING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    ERROR = "ERROR"


class NodeMode(str, Enum):
    PC = "pc"
    TERMUX = "termux"


@dataclass(frozen=True)
class EngineSnapshot:
    state: str
    mode: str
    threads: int
    uptime_seconds: float
    last_hashrate_hps: Optional[float]
    last_thermal_c: Optional[float]
    last_power_w: Optional[float]
    error: Optional[str]
    active_workers: int
    jobs_completed: int
    worker_hashrate_hps: dict[int, float] | None = None


class MiningBackend:
    def work(self, worker_id: int, stop_event: threading.Event) -> int:
        raise NotImplementedError


class ContinuousHashBackend(MiningBackend):
    """Non-economic supervision workload; deliberately not RandomX."""

    def __init__(self, job_size: int = 64):
        self.job_size = int(job_size)

    def work(self, worker_id, stop_event):
        count = 0
        seed = f"SYJ-v0.6.1-worker-{worker_id}-".encode()
        while not stop_event.is_set() and count < self.job_size:
            hashlib.sha256(seed + count.to_bytes(8, "little")).digest()
            count += 1
        return count


class MiningEngine:
    def __init__(
        self,
        binary=None,
        mode="pc",
        pc_threads=4,
        termux_threads=2,
        execution_policy_authorized=False,
        power_provider=None,
        telemetry_interval=1.0,
        backend=None,
        stratum_client=None,
        randomx_worker=None,
        lease_checker=None,
        fencing_token_provider=None,
        lease_token_provider=None,
    ):
        self.binary = binary
        self.mode = NodeMode(mode)
        self.pc_threads = int(pc_threads)
        self.termux_threads = int(termux_threads)
        if not 1 <= self.pc_threads <= 8:
            raise ValueError("pc_threads must be 1..8")
        if self.termux_threads != 2:
            raise ValueError("termux_threads must be 2")
        self.execution_policy_authorized = bool(execution_policy_authorized)
        self.power_provider = power_provider
        self.telemetry_interval = float(telemetry_interval)
        if self.telemetry_interval <= 0:
            raise ValueError("telemetry_interval must be positive")
        if stratum_client is not None or randomx_worker is not None:
            if not (stratum_client and randomx_worker):
                raise ValueError("stratum_client and randomx_worker must be supplied together")
            if not self.execution_policy_authorized:
                raise PermissionError("MINING_EXECUTION_NOT_AUTHORIZED")
            self.backend = StratumMiningBackend(
                stratum_client,
                randomx_worker,
                lease_checker=lease_checker,
                fencing_token_provider=(fencing_token_provider or lease_token_provider),
            )
            if lease_checker is None:
                raise ValueError("live Stratum mining requires a lease_checker")
            self.live_mining = True
        else:
            self.backend = backend or ContinuousHashBackend()
            self.live_mining = False

        self.state = MinerState.STOPPED
        self.error = None
        self.started_mono = None
        self.last_hashrate_hps = None
        self.last_thermal_c = None
        self.last_power_w = None
        self.hashrate_history = []
        self.power_history = []
        self.thermal_history = []
        self.jobs_completed = 0

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._workers = []
        self._telemetry_thread = None
        self._stratum_thread = None
        self._worker_hashes = 0
        self._worker_hashes_by_id = {}
        self._last_worker_hashes = {}
        self._worker_hashrate_hps = {}
        self._last_hashes = 0
        self._last_rate_mono = None
        self._provider_started = False
        self._first_telemetry_sample_ready = threading.Event()
        self._installed_signals = False
        self._thread_limit = self.threads

    @property
    def threads(self):
        return self.pc_threads if self.mode is NodeMode.PC else self.termux_threads

    @property
    def active_workers(self):
        limit = self._thread_limit
        return sum(t.is_alive() and i < limit for i, t in enumerate(self._workers))

    @property
    def thread_limit(self):
        return self._thread_limit

    @property
    def worker_hashrate_hps(self):
        with self._lock:
            return dict(self._worker_hashrate_hps)

    def set_thread_limit(self, limit):
        """Safely reduce/increase active work without creating worker threads."""
        limit = int(limit)
        if not 1 <= limit <= self.threads:
            raise ValueError(f"thread limit must be 1..{self.threads}")
        with self._lock:
            if self.state not in (MinerState.MINING, MinerState.PAUSED, MinerState.INITIALIZING):
                raise RuntimeError("MINER_NOT_RUNNING")
            self._thread_limit = limit
        return limit

    def command(self):
        if not self.binary:
            return None
        return [str(self.binary), "--mine", "--threads", str(self.threads)]

    def verify_artifact(self):
        if not self.binary:
            return True
        p = os.fspath(self.binary)
        if not os.path.isfile(p):
            raise FileNotFoundError(p)
        size = os.path.getsize(p)
        if size != EXPECTED_SIZE:
            raise RuntimeError(f"RANDOMX_ARTIFACT_SIZE_MISMATCH:{size}")
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        if h.hexdigest() != EXPECTED_SHA256:
            raise RuntimeError("RANDOMX_ARTIFACT_HASH_MISMATCH")
        return True

    def _thermal(self):
        # Best-effort Android thermal source. Missing source is not an error.
        candidates = [
            "/sys/class/thermal/thermal_zone0/temp",
            "/sys/devices/virtual/thermal/thermal_zone0/temp",
        ]
        for path in candidates:
            try:
                raw = open(path, encoding="utf-8").read().strip()
                val = float(raw)
                return val / 1000.0 if val > 200 else val
            except Exception:
                pass
        return None

    def _worker(self, wid):
        while not self._stop.is_set():
            if wid >= self._thread_limit or self._pause.is_set():
                self._stop.wait(0.05)
                continue
            try:
                n = self.backend.work(wid, self._stop)
                with self._lock:
                    self._worker_hashes += n
                    self._worker_hashes_by_id[wid] = self._worker_hashes_by_id.get(wid, 0) + n
                    self.jobs_completed += 1
            except Exception as exc:
                with self._lock:
                    self.error = f"WORKER_ERROR:{exc}"
                    self.state = MinerState.ERROR
                self._stop.set()
                return

    def _ingest_power(self):
        if not self.power_provider:
            self._first_telemetry_sample_ready.set()
            return True
        try:
            sample = self.power_provider.sample()
            if sample is None or not hasattr(sample, "watts"):
                raise RuntimeError("invalid power sample")
            with self._lock:
                self.last_power_w = float(sample.watts)
                self.power_history.append(sample)
            self._first_telemetry_sample_ready.set()
            return True
        except Exception as exc:
            with self._lock:
                self.error = f"TELEMETRY_ERROR:{exc}"
                self.state = MinerState.ERROR
            self._first_telemetry_sample_ready.set()
            self._stop.set()
            return False

    def _telemetry(self):
        self._last_rate_mono = time.monotonic()

        # Take the first sample immediately so start() has deterministic
        # telemetry readiness.
        if not self._ingest_power():
            return

        first = True
        try:
            while not self._stop.is_set():
                if not first:
                    if self._stop.wait(self.telemetry_interval):
                        break
                first = False

                # Power sampling must happen before the best-effort thermal
                # filesystem probe. On Android/Termux, a thermal sysfs read
                # can occasionally be slow enough to starve a short telemetry
                # interval and make periodic sampling timing-sensitive.
                if not self._ingest_power():
                    break

                now = time.monotonic()
                with self._lock:
                    delta = self._worker_hashes - self._last_hashes
                    dt = max(now - (self._last_rate_mono or now), 1e-9)
                    rate = delta / dt
                    self.last_hashrate_hps = rate

                    for wid, total in self._worker_hashes_by_id.items():
                        previous = self._last_worker_hashes.get(wid, 0)
                        self._worker_hashrate_hps[wid] = max(
                            0.0,
                            (total - previous) / dt,
                        )

                    self._last_worker_hashes = dict(self._worker_hashes_by_id)
                    self.hashrate_history.append((time.time(), rate))
                    self._last_hashes = self._worker_hashes
                    self._last_rate_mono = now

                # Thermal telemetry is explicitly best-effort and must not
                # delay or prevent power sampling.
                thermal = self._thermal()
                if thermal is not None:
                    with self._lock:
                        self.last_thermal_c = thermal
                        self.thermal_history.append((time.time(), thermal))
        finally:
            self._first_telemetry_sample_ready.set()

    def _install_signals(self):
        if self._installed_signals or threading.current_thread() is not threading.main_thread():
            return

        def handler(signum, frame):
            self.stop()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, handler)
            except Exception:
                pass
        self._installed_signals = True

    def start(self):
        with self._lock:
            if self.state in (MinerState.INITIALIZING, MinerState.MINING, MinerState.PAUSED):
                return False
            self.error = None
            self._stop.clear()
            self._pause.clear()
            self._first_telemetry_sample_ready.clear()
            self._thread_limit = self.threads
            self.jobs_completed = 0
            self._worker_hashes = 0
            self._worker_hashes_by_id = {}
            self._last_worker_hashes = {}
            self._worker_hashrate_hps = {}
            self._last_hashes = 0
            self._last_rate_mono = None
            self.state = MinerState.INITIALIZING
            self.started_mono = time.monotonic()
            self._install_signals()

        try:
            self.verify_artifact()
        except Exception as exc:
            with self._lock:
                self.error = str(exc)
                self.state = MinerState.ERROR
            return False

        if self.power_provider:
            try:
                self.power_provider.start()  # synchronous lifecycle start
                self._provider_started = True
            except Exception as exc:
                with self._lock:
                    self.error = f"POWER_PROVIDER_START_FAILED:{exc}"
                    self.state = MinerState.ERROR
                return False

        self._workers = [
            threading.Thread(target=self._worker, args=(i,), daemon=True, name=f"syj-miner-{i}")
            for i in range(self.threads)
        ]
        for t in self._workers:
            t.start()

        self._telemetry_thread = threading.Thread(
            target=self._telemetry, daemon=True, name="syj-telemetry"
        )
        self._telemetry_thread.start()
        if self.live_mining:
            client = self.backend.client

            def _stratum_loop():
                try:
                    client.run()
                except Exception as exc:
                    with self._lock:
                        if not self._stop.is_set():
                            self.error = f"STRATUM_ERROR:{exc}"
                            self.state = MinerState.ERROR
                    self._stop.set()

            self._stratum_thread = threading.Thread(
                target=_stratum_loop, daemon=True, name="syj-stratum"
            )
            self._stratum_thread.start()

        # Deterministic readiness barrier: no sleep-based race workaround.
        self._first_telemetry_sample_ready.wait()
        with self._lock:
            if self.error:
                self._stop.set()
                success = False
            else:
                self.state = MinerState.MINING
                success = True
        if not success:
            self.stop()
        return success

    def pause(self):
        with self._lock:
            if self.state == MinerState.MINING:
                self._pause.set()
                self.state = MinerState.PAUSED
                return True
            return False

    def resume(self):
        with self._lock:
            if self.state == MinerState.PAUSED:
                self._pause.clear()
                self.state = MinerState.MINING
                return True
            return False

    def stop(self, timeout=5):
        self._stop.set()
        if self.live_mining:
            try:
                self.backend.client.stop()
            except Exception:
                pass
            try:
                self.backend.stop()
            except Exception as exc:
                with self._lock:
                    self.error = self.error or f"BACKEND_STOP_FAILED:{exc}"
        current = threading.current_thread()

        # Deterministic teardown: keep joining until every owned thread exits,
        # rather than returning while a worker is still unwinding.  The 1-second
        # join quantum also prevents a single blocked thread from monopolizing
        # shutdown forever; the backend/Stratum stop path is responsible for
        # making normal workers interruptible.
        join_quantum = max(0.01, min(float(timeout), 1.0))
        deadline = time.monotonic() + max(float(timeout), 1.0)
        for t in list(self._workers):
            if t is current:
                continue
            while t.is_alive():
                t.join(join_quantum)
                if t.is_alive() and time.monotonic() >= deadline:
                    break

        # Best-effort final sample while provider is still started.
        if self.power_provider and self._provider_started:
            try:
                self._ingest_power()
            except Exception:
                pass

        tt = self._telemetry_thread
        if tt is not None and tt is not current:
            while tt.is_alive():
                tt.join(join_quantum)
                if tt.is_alive() and time.monotonic() >= deadline:
                    break
        st = self._stratum_thread
        if st is not None and st is not current:
            while st.is_alive():
                st.join(join_quantum)
                if st.is_alive() and time.monotonic() >= deadline:
                    break

        if self.power_provider and self._provider_started:
            try:
                self.power_provider.stop()
            finally:
                self._provider_started = False

        # If a worker ignored stop, do not pretend cleanup is complete.
        live = [t.name for t in self._workers if t.is_alive()]
        if live:
            with self._lock:
                self.error = self.error or f"THREAD_SHUTDOWN_TIMEOUT:{','.join(live)}"
                self.state = MinerState.ERROR
        else:
            with self._lock:
                if self.state != MinerState.ERROR:
                    self.state = MinerState.STOPPED

        self._workers = []
        self._telemetry_thread = None

    def push_stratum_job(self, job):
        if not self.live_mining:
            raise RuntimeError("live Stratum backend is not configured")
        self.backend.push_job(job)

    def cancel_live_job(self):
        if self.live_mining:
            self.backend.cancel()

    def snapshot(self):
        with self._lock:
            up = 0 if self.started_mono is None else max(0, time.monotonic() - self.started_mono)
            return EngineSnapshot(
                self.state.value,
                self.mode.value,
                self.threads,
                up,
                self.last_hashrate_hps,
                self.last_thermal_c,
                self.last_power_w,
                self.error,
                self.active_workers,
                self.jobs_completed,
                dict(self._worker_hashrate_hps),
            )


class StratumMiningBackend(MiningBackend):
    """Live Stratum -> RandomX bridge. Requires explicit authorization."""

    def __init__(
        self,
        stratum_client,
        randomx_worker,
        chunk_size=256,
        lease_checker=None,
        fencing_token_provider=None,
    ):
        self.client = stratum_client
        self.worker = randomx_worker
        self.chunk_size = int(chunk_size)
        self.lease_checker = lease_checker
        self.fencing_token_provider = fencing_token_provider
        if self.chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        self._cv = threading.Condition()
        self._job = None
        self._next_nonce = 0
        self._generation = 0
        self._stopped = False

    def push_job(self, job):
        from randomx_worker import RandomXJob

        if job.target is None or not job.seed_hash:
            raise ValueError("live RandomX job requires target and seed_hash")
        rjob = RandomXJob(
            blob=job.blob,
            seed_hash=bytes.fromhex(job.seed_hash),
            target=int(job.target),
            algorithm=job.algo,
            nonce_start=0,
            nonce_end=0xFFFFFFFF,
            height=job.height,
            nonce_offset=getattr(job, "nonce_offset", 39),
            job_id=job.job_id,
        )
        with self._cv:
            self._generation += 1
            self._job = rjob
            self._next_nonce = 0
            self._stopped = False
            self._cv.notify_all()
        if hasattr(self.worker.native_backend, "cancel"):
            self.worker.native_backend.cancel()

    def work(self, worker_id, stop_event):
        with self._cv:
            while self._job is None and not self._stopped and not stop_event.is_set():
                self._cv.wait(0.25)
            if self._stopped or stop_event.is_set():
                return 0
            job = self._job
            start = self._next_nonce
            if start > job.nonce_end:
                return 0
            end = min(job.nonce_end, start + self.chunk_size - 1)
            self._next_nonce = end + 1
        from randomx_worker import RandomXJob

        chunk = RandomXJob(
            blob=job.blob,
            seed_hash=job.seed_hash,
            target=job.target,
            algorithm=job.algorithm,
            nonce_start=start,
            nonce_end=end,
            network=job.network,
            height=job.height,
            nonce_offset=job.nonce_offset,
            job_id=job.job_id,
        )
        count = 0
        for result in self.worker.scan(chunk, max_nonces=self.chunk_size, worker_id=worker_id):
            if stop_event.is_set() or self._stopped:
                break
            count += 1
            self.client.mark_hashes(1)
            if result.meets_target:
                if self.lease_checker is None or not self.lease_checker():
                    self.client.mark_stale()
                    break
                # Fence twice: ownership must remain valid across all local work
                # immediately before the network side effect.
                fence_before = (
                    self.fencing_token_provider() if self.fencing_token_provider else None
                )
                if not self.lease_checker():
                    self.client.mark_stale()
                    break
                fence_after = (
                    self.fencing_token_provider() if self.fencing_token_provider else fence_before
                )
                if fence_before is not None and fence_after != fence_before:
                    self.client.mark_stale()
                    break
                with self._cv:
                    if self._job is None or self._job.job_id != result.job_id:
                        self.client.mark_stale()
                        break
                self.client.submit(result.job_id, result.nonce, result.hash_bytes)
                break
        return count

    def cancel(self):
        with self._cv:
            self._stopped = True
            self._job = None
            self._cv.notify_all()
        self.worker.stop()

    def stop(self):
        self.cancel()
