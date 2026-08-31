from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
import hashlib, struct, threading
from randomx_backend import (
    RandomXAPI,
    RandomXBackendUnavailable,
    verify_pinned_artifact,
    PINNED_RANDOMX_SHA256,
    PINNED_RANDOMX_SIZE,
)


@dataclass(frozen=True, init=False)
class RandomXJob:
    """Typed RandomX job with RC2 positional compatibility.

    Preferred constructor:
      RandomXJob(blob: bytes, seed_hash: bytes, target: int, algorithm: str = "rx/0", ...)

    Legacy v0.8 positional form ``(job_id, blob, seed_hash, target, ...)`` is
    still accepted so the frozen regression suite and existing callers remain
    source-compatible.
    """

    job_id: str
    blob: bytes
    seed_hash: bytes
    target: int
    algorithm: str
    nonce_start: int
    nonce_end: int
    network: Optional[str]
    height: Optional[int]
    nonce_offset: int

    def __init__(
        self,
        blob: bytes,
        seed_hash: bytes,
        target: int,
        algorithm: str = "rx/0",
        nonce_start: int = 0,
        nonce_end: int = 0xFFFFFFFF,
        network: Optional[str] = None,
        height: Optional[int] = None,
        nonce_offset: int = 39,
        job_id: str = "job",
    ):
        # v0.8.0-RC2 compatibility: RandomXJob(job_id, blob, seed_hash, target, ...)
        if (
            isinstance(blob, str)
            and isinstance(seed_hash, (bytes, bytearray, str))
            and isinstance(target, (bytes, bytearray))
            and isinstance(algorithm, int)
        ):
            legacy_job_id = blob
            legacy_blob = seed_hash
            legacy_seed = target
            legacy_target = algorithm
            blob, seed_hash, target = legacy_blob, legacy_seed, legacy_target
            job_id = legacy_job_id
            # In the legacy layout the fifth/sixth values are nonce_start/end and
            # the optional seventh positional value is the algorithm (it landed in
            # ``network`` under the preferred constructor).
            legacy_algorithm = network if isinstance(network, str) else "rx/0"
            algorithm = legacy_algorithm
            network = None
        object.__setattr__(self, "job_id", str(job_id))
        object.__setattr__(self, "blob", decode_blob(blob))
        object.__setattr__(self, "seed_hash", decode_seed(seed_hash))
        object.__setattr__(self, "target", int(target))
        object.__setattr__(self, "algorithm", str(algorithm))
        object.__setattr__(self, "nonce_start", int(nonce_start))
        object.__setattr__(self, "nonce_end", int(nonce_end))
        object.__setattr__(self, "network", network)
        object.__setattr__(self, "height", height)
        object.__setattr__(self, "nonce_offset", int(nonce_offset))
        if len(self.seed_hash) not in (0, 32):
            raise ValueError("seed_hash must be 32 bytes when supplied")
        if not 0 <= self.nonce_start <= self.nonce_end <= 0xFFFFFFFF:
            raise ValueError("invalid nonce range")
        if not 0 < self.target < (1 << 256):
            raise ValueError("target out of range")
        if not 0 <= self.nonce_offset <= len(self.blob) - 4:
            raise ValueError("nonce_offset outside blob")


@dataclass(frozen=True)
class RandomXResult:
    job_id: str
    nonce: int
    hash_bytes: bytes
    meets_target: bool
    backend: str


def decode_blob(blob):
    if isinstance(blob, str):
        return bytes.fromhex(blob)
    if isinstance(blob, (bytes, bytearray)):
        return bytes(blob)
    raise TypeError("blob must be bytes or hex string")


def decode_seed(seed):
    if isinstance(seed, str):
        return bytes.fromhex(seed)
    if isinstance(seed, (bytes, bytearray)):
        return bytes(seed)
    if seed is None:
        return b""
    raise TypeError("seed_hash must be bytes or hex string")


def extract_seed_hash(blob):
    b = decode_blob(blob)
    return b[7:39] if len(b) >= 39 else None


def pack_nonce(blob, nonce, nonce_offset=None):
    b = bytearray(decode_blob(blob))
    n = int(nonce)
    if not 0 <= n <= 0xFFFFFFFF:
        raise ValueError("nonce outside uint32 range")
    off = (len(b) - 4) if nonce_offset is None else int(nonce_offset)
    if off < 0 or off + 4 > len(b):
        raise ValueError("nonce_offset outside blob")
    b[off : off + 4] = struct.pack("<I", n)
    return bytes(b)


def target_from_difficulty(difficulty):
    d = float(difficulty)
    if d <= 0:
        raise ValueError("difficulty must be positive")
    return int((1 << 256) / d)


def target_from_stratum(value):
    if isinstance(value, str):
        v = value.strip()
        v = v[2:] if v.lower().startswith("0x") else v
        if not v:
            raise ValueError("empty target")
        return int(v, 16)
    return int(value)


def meets_target(hash_bytes, target):
    if not isinstance(hash_bytes, (bytes, bytearray)) or len(hash_bytes) != 32:
        raise ValueError("hash must be 32 bytes")
    if not 0 < int(target) < (1 << 256):
        raise ValueError("target out of range")
    return int.from_bytes(hash_bytes, "little") <= int(target)


class RandomXDatasetManager:
    def __init__(self, api, full_dataset=True):
        self.api = api
        self.full_dataset = bool(full_dataset)
        self.seed = None
        self.cache = None
        self.dataset = None
        self._lock = threading.RLock()

    def ensure(self, seed):
        seed = bytes(seed)
        if len(seed) != 32:
            raise ValueError("RandomX seed must be 32 bytes")
        with self._lock:
            if self.seed == seed:
                return self.cache, self.dataset
            self.teardown()
            cache = self.api.alloc_cache()
            try:
                self.api.init_cache(cache, seed)
                dataset = None
                if self.full_dataset:
                    dataset = self.api.alloc_dataset()
                    self.api.init_dataset(dataset, cache)
            except Exception:
                self.api.release(cache, None)
                raise
            self.seed, self.cache, self.dataset = seed, cache, dataset
            return cache, dataset

    def teardown(self):
        with self._lock:
            if self.dataset or self.cache:
                self.api.release(self.cache, self.dataset)
            self.seed = self.cache = self.dataset = None


class NativeRandomXBackend:
    def __init__(self, library_path=None, flags=None, full_dataset=True, api=None):
        if api is not None and (library_path is not None or flags is not None):
            raise ValueError("api is mutually exclusive with library_path/flags")
        self.api = api if api is not None else RandomXAPI(library_path, flags)
        self.datasets = RandomXDatasetManager(self.api, full_dataset)
        self._lock = threading.RLock()
        self._vms = {}
        self._generation = 0
        self._cancel = threading.Event()
        self._job_key = None

    @property
    def generation(self):
        return self._generation

    def prepare(self, job):
        if not job.seed_hash:
            raise RandomXBackendUnavailable("RANDOMX_SEED_HASH_REQUIRED")
        key = bytes(job.seed_hash)
        with self._lock:
            if key != self._job_key:
                self._cancel.set()
                self._destroy_vms()
                self.datasets.ensure(key)
                self._job_key = key
                self._generation += 1

            # A pool may issue a replacement job using the same RandomX seed.
            # The previous job may have cancelled the backend, so every new
            # job must start with a clear cancellation state.
            self._cancel.clear()
            return self._generation

    def _destroy_vms(self):
        for vm in self._vms.values():
            self.api.destroy_vm(vm)
        self._vms.clear()

    def _vm(self, worker_id, seed):
        with self._lock:
            vm = self._vms.get(worker_id)
            if vm:
                return vm
            c, d = self.datasets.ensure(seed)
            vm = self.api.create_vm(c, d)
            self._vms[worker_id] = vm
            return vm

    def scan(self, job, worker_id=0, max_nonces=None, stop=None, generation=None):
        gen = self.prepare(job)
        vm = self._vm(worker_id, job.seed_hash)
        end = (
            job.nonce_end
            if max_nonces is None
            else min(job.nonce_end, job.nonce_start + int(max_nonces) - 1)
        )
        for nonce in range(job.nonce_start, end + 1):
            if (
                self._cancel.is_set()
                or (stop and stop())
                or (generation is not None and generation != self._generation)
            ):
                break
            digest = self.api.hash(vm, pack_nonce(job.blob, nonce, job.nonce_offset))
            yield RandomXResult(
                job.job_id, nonce, digest, meets_target(digest, job.target), "randomx-native"
            )

    def cancel(self):
        self._cancel.set()

    def stop(self):
        self.cancel()
        with self._lock:
            self._destroy_vms()
            self.datasets.teardown()
            self._job_key = None


class RandomXWorker:
    """Worker facade that safely adapts a raw RandomXAPI to the high-level API."""

    def __init__(self, native_backend=None):
        self._owns_backend = False
        if isinstance(native_backend, RandomXAPI):
            self.native_backend = NativeRandomXBackend(api=native_backend)
            self._owns_backend = True
        else:
            self.native_backend = native_backend
        self._stopped = False

    def prepare_job(self, job):
        if not isinstance(job, RandomXJob):
            raise TypeError("job must be RandomXJob")
        self._stopped = False
        if self.native_backend is not None:
            prepare = getattr(self.native_backend, "prepare", None)
            if not callable(prepare):
                raise TypeError("native backend must expose prepare(job)")
            prepare(job)
        return job

    def scan(self, job, max_nonces=1, worker_id=0):
        if self.native_backend is None:
            raise RandomXBackendUnavailable("RANDOMX_NATIVE_BACKEND_UNAVAILABLE")
        if self._stopped:
            return iter(())
        scan = getattr(self.native_backend, "scan", None)
        if not callable(scan):
            raise TypeError("native backend must expose scan(job,...)")
        return scan(job, worker_id, max_nonces, lambda: self._stopped)

    def stop(self):
        self._stopped = True
        if self.native_backend is not None:
            cancel = getattr(self.native_backend, "cancel", None)
            if callable(cancel):
                cancel()

    def close(self):
        self.stop()
        if self.native_backend is not None:
            stop = getattr(self.native_backend, "stop", None)
            if callable(stop):
                stop()

    def validate_share(self, result, job):
        return (
            result.job_id == job.job_id
            and result.meets_target
            and job.nonce_start <= result.nonce <= job.nonce_end
        )
