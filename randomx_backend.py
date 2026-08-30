from __future__ import annotations
import ctypes, hashlib, os, threading, platform
from dataclasses import dataclass

PINNED_RANDOMX_SHA256 = "7149e7179574a7e64e0c3f819779306f0080c3eaad822b074960b7dcc2473d4d"
PINNED_RANDOMX_SIZE = 1_311_248


class RandomXBackendUnavailable(RuntimeError):
    pass


def _android_or_arm_linux():
    system = platform.system().lower()
    machine = platform.machine().lower()
    is_android = system == "android" or bool(os.getenv("ANDROID_ROOT") or os.getenv("ANDROID_DATA"))
    is_arm_linux = system == "linux" and machine in {"aarch64", "arm64", "armv7l", "armv8l", "arm"}
    return is_android or is_arm_linux


@dataclass
class RandomXResources:
    seed: bytes | None = None
    cache: int | None = None
    dataset: int | None = None


class RandomXAPI:
    """ABI-safe ctypes binding for the public RandomX C API."""

    def __init__(self, library_path: str | None = None, flags: int | None = None):
        path = library_path or os.getenv("SYJ_RANDOMX_LIBRARY")
        if not path:
            raise RandomXBackendUnavailable("RANDOMX_LIBRARY_NOT_CONFIGURED")
        try:
            self.lib = ctypes.CDLL(path)
        except OSError as exc:
            raise RandomXBackendUnavailable(f"RANDOMX_LIBRARY_LOAD_FAILED:{exc}") from exc
        self._bind()
        if flags is not None:
            self.flags = int(flags)
        else:
            env_flags = os.getenv("SYJ_RANDOMX_FLAGS")
            if env_flags is not None and env_flags.strip() != "":
                self.flags = int(env_flags, 0)
            elif _android_or_arm_linux():
                # Android/ARM deployments can reject RandomX JIT code with SIGILL
                # under W^X/instruction-set restrictions.  SoftAES/interpreted
                # mode is the safe default; callers may explicitly override it.
                self.flags = 0
            else:
                self.flags = int(self.lib.randomx_get_flags())

    def _bind(self):
        L = self.lib
        V = ctypes.c_void_p
        specs = {
            "randomx_get_flags": ([], ctypes.c_int),
            "randomx_alloc_cache": ([ctypes.c_int], V),
            "randomx_init_cache": ([V, V, ctypes.c_size_t], None),
            "randomx_release_cache": ([V], None),
            "randomx_alloc_dataset": ([ctypes.c_int], V),
            "randomx_dataset_item_count": ([], ctypes.c_ulong),
            "randomx_init_dataset": ([V, V, ctypes.c_ulong, ctypes.c_ulong], None),
            "randomx_release_dataset": ([V], None),
            "randomx_create_vm": ([ctypes.c_int, V, V], V),
            "randomx_destroy_vm": ([V], None),
            "randomx_calculate_hash": ([V, V, ctypes.c_size_t, V], None),
        }
        for name, (args, res) in specs.items():
            fn = getattr(L, name)
            fn.argtypes = args
            fn.restype = res

    def alloc_cache(self):
        p = self.lib.randomx_alloc_cache(self.flags)
        if not p:
            raise RandomXBackendUnavailable("RANDOMX_CACHE_ALLOCATION_FAILED")
        return p

    def init_cache(self, c, seed):
        b = ctypes.create_string_buffer(seed)
        self.lib.randomx_init_cache(c, ctypes.cast(b, ctypes.c_void_p), len(seed))

    def alloc_dataset(self):
        p = self.lib.randomx_alloc_dataset(self.flags)
        if not p:
            raise RandomXBackendUnavailable("RANDOMX_DATASET_ALLOCATION_FAILED")
        return p

    def init_dataset(self, d, c):
        n = int(self.lib.randomx_dataset_item_count())
        self.lib.randomx_init_dataset(d, c, 0, n)

    def create_vm(self, c, d):
        p = self.lib.randomx_create_vm(self.flags, c, d)
        if not p:
            raise RandomXBackendUnavailable("RANDOMX_VM_CREATION_FAILED")
        return p

    def destroy_vm(self, vm):
        if vm:
            self.lib.randomx_destroy_vm(vm)

    def hash(self, vm, payload):
        inp = ctypes.create_string_buffer(payload)
        out = ctypes.create_string_buffer(32)
        self.lib.randomx_calculate_hash(
            vm, ctypes.cast(inp, ctypes.c_void_p), len(payload), ctypes.cast(out, ctypes.c_void_p)
        )
        return out.raw

    def release(self, c, d):
        if d:
            self.lib.randomx_release_dataset(d)
        if c:
            self.lib.randomx_release_cache(c)


def verify_pinned_artifact(path):
    p = os.fspath(path)
    if not os.path.isfile(p):
        raise FileNotFoundError(p)
    if os.path.getsize(p) != PINNED_RANDOMX_SIZE:
        raise RuntimeError("RANDOMX_ARTIFACT_SIZE_MISMATCH")
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    if h.hexdigest() != PINNED_RANDOMX_SHA256:
        raise RuntimeError("RANDOMX_ARTIFACT_HASH_MISMATCH")
    return True
