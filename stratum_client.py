from __future__ import annotations
from dataclasses import dataclass, field
from typing import Callable, Optional
import json, socket, ssl, threading, time
from urllib.parse import urlparse
from randomx_worker import target_from_difficulty, target_from_stratum, decode_blob


@dataclass
class StratumStats:
    accepted_shares: int = 0
    rejected_shares: int = 0
    jobs_received: int = 0
    hashes_attempted: int = 0
    shares_submitted: int = 0
    stale_jobs: int = 0
    reconnects: int = 0
    connection_errors: int = 0
    pings_sent: int = 0


class StratumState:
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    SUBSCRIBING = "SUBSCRIBING"
    AUTHORIZING = "AUTHORIZING"
    READY = "READY"
    STOPPING = "STOPPING"


@dataclass(frozen=True)
class StratumJob:
    job_id: str
    blob: str
    target: int | None = None
    difficulty: int | float | None = None
    seed_hash: str | None = None
    height: int | None = None
    algo: str = "rx/0"
    clean_jobs: bool = True
    raw: dict = field(default_factory=dict)
    nonce_offset: int = 39

    @property
    def blob_bytes(self):
        return decode_blob(self.blob)


class StratumProtocolError(RuntimeError):
    pass


def parse_stratum_url(url):
    p = urlparse(url)
    if p.scheme not in ("stratum+tcp", "stratum+ssl", "stratum"):
        raise ValueError("unsupported Stratum URL scheme")
    if not p.hostname or not p.port:
        raise ValueError("Stratum URL requires host:port")
    return p.scheme, p.hostname, p.port


def parse_line(line):
    if isinstance(line, bytes):
        line = line.decode("utf-8")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise StratumProtocolError("JSON-RPC message must be an object")
    return obj


def _hex64(x):
    return isinstance(x, str) and len(x) == 64 and all(c in "0123456789abcdefABCDEF" for c in x)


def _extract_target(v):
    if v is None:
        return None
    t = target_from_stratum(v)
    # Pools may send a compact 32/64-bit target. Expand it to a 256-bit threshold.
    raw = v.replace("0x", "").strip() if isinstance(v, str) else ""
    if isinstance(v, str) and len(raw) in (8, 16):
        return min((1 << 256) - 1, t << (8 * (32 - len(raw) // 2)))
    return t


def parse_job(message):
    if message.get("method") != "mining.notify":
        raise StratumProtocolError("expected mining.notify")
    p = message.get("params")
    if not isinstance(p, list) or len(p) < 2:
        raise StratumProtocolError("invalid mining.notify")
    job_id, blob = str(p[0]), str(p[1])
    target = None
    height = None
    seed = None
    algo = "rx/0"
    nonce_offset = 39
    if len(p) >= 3:
        try:
            target = _extract_target(p[2])
        except (TypeError, ValueError):
            pass
    if len(p) >= 4 and isinstance(p[3], int) and not isinstance(p[3], bool):
        height = int(p[3])
    for x in p[4:]:
        if _hex64(x):
            seed = x.lower()
            break
    for x in p[2:]:
        if isinstance(x, str) and x in ("rx/0", "rx/wow", "rx/arq", "randomx"):
            algo = x
    if isinstance(message.get("nonce_offset"), int):
        nonce_offset = int(message["nonce_offset"])
    clean = bool(p[-1]) if isinstance(p[-1], bool) else True
    return StratumJob(job_id, blob, target, None, seed, height, algo, clean, message, nonce_offset)


class StratumClient:
    def __init__(
        self,
        url,
        wallet_address,
        worker_name="syj",
        password="x",
        timeout=10,
        ssl_context=None,
        on_job: Optional[Callable[[StratumJob], None]] = None,
        auto_reconnect=True,
        max_backoff=30.0,
        user_agent="syj-miner/0.11.0-RC2",
    ):
        self.url = url
        self.wallet_address = wallet_address
        self.worker_name = worker_name
        self.password = password
        self.timeout = float(timeout)
        self.ssl_context = ssl_context
        self.on_job = on_job
        self.auto_reconnect = auto_reconnect
        self.max_backoff = float(max_backoff)
        self.user_agent = user_agent
        self.stats = StratumStats()
        self._sock = None
        self._file = None
        self._rx_buffer = bytearray()
        self._next_id = 1
        self._lock = threading.RLock()
        self._pending = {}
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._session_ready = threading.Event()
        self.current_difficulty = None
        self.current_target = None
        self.last_job = None
        self.subscription_result = None
        self.authorization_result = None
        self.state = StratumState.DISCONNECTED
        self.last_rx_mono = 0.0
        self.last_tx_mono = 0.0
        self.last_socket_latency_ms = None
        self._request_sent_mono = {}
        self.keepalive_interval = max(5.0, min(60.0, self.timeout * 3.0))

    @property
    def worker_login(self):
        return (
            f"{self.wallet_address}.{self.worker_name}" if self.worker_name else self.wallet_address
        )

    @property
    def connected(self):
        return self._connected.is_set()

    @property
    def authorized(self):
        return self.authorization_result is True

    def connect(self):
        scheme, host, port = parse_stratum_url(self.url)
        with self._lock:
            self.state = StratumState.CONNECTING
        try:
            raw = socket.create_connection((host, port), timeout=self.timeout)
            raw.settimeout(self.timeout)
            if scheme == "stratum+ssl":
                raw = (self.ssl_context or ssl.create_default_context()).wrap_socket(
                    raw, server_hostname=host
                )
            # Short polling timeout keeps keepalive/reconnect responsive while
            # request-level timeouts remain governed by self.timeout.
            raw.settimeout(min(self.timeout, 0.05))
            self._sock = raw
            self._file = None
            self._rx_buffer.clear()
            self._connected.set()
            self.last_rx_mono = self.last_tx_mono = time.monotonic()
            self.state = StratumState.CONNECTING
            return True
        except Exception:
            self.stats.connection_errors += 1
            self.close()
            raise

    def close(self):
        f, s = self._file, self._sock
        self._file = None
        self._sock = None
        self._rx_buffer.clear()
        self._connected.clear()
        self._session_ready.clear()
        self._pending.clear()
        self.state = StratumState.DISCONNECTED
        if f:
            try:
                f.close()
            except Exception:
                pass
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        self.state = StratumState.STOPPING
        self.close()

    def send(self, obj):
        with self._lock:
            if self._file is None and self._sock is None:
                raise RuntimeError("Stratum client is not connected")
            payload = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
            if self._sock is not None:
                self._sock.sendall(payload)
            elif self._file is not None:
                self._file.write(payload)
                self._file.flush()
            else:
                raise RuntimeError("Stratum client is not connected")
            self.last_tx_mono = time.monotonic()

    def _request(self, method, params):
        with self._lock:
            i = self._next_id
            self._next_id += 1
            self._pending[i] = method
            self.send({"id": i, "jsonrpc": "2.0", "method": method, "params": params})
            self._request_sent_mono[i] = time.monotonic()
            return i

    def subscribe(self):
        return self._request("mining.subscribe", [self.user_agent, self.worker_name])

    def authorize(self):
        return self._request("mining.authorize", [self.worker_login, self.password])

    def submit(self, job_id, nonce, result_hash=None):
        n = int(nonce)
        if not 0 <= n <= 0xFFFFFFFF:
            raise ValueError("nonce outside uint32")
        self.stats.shares_submitted += 1
        params = [self.worker_login, str(job_id), f"{n:08x}"]
        if result_hash is not None:
            params.append(
                result_hash.hex()
                if isinstance(result_hash, (bytes, bytearray))
                else str(result_hash)
            )
        return self._request("mining.submit", params)

    def handle_message(self, message):
        method = message.get("method")
        if method == "mining.notify":
            j = parse_job(message)
            if j.target is None:
                j = StratumJob(
                    j.job_id,
                    j.blob,
                    self.current_target,
                    j.difficulty,
                    j.seed_hash,
                    j.height,
                    j.algo,
                    j.clean_jobs,
                    j.raw,
                    j.nonce_offset,
                )
            self.last_job = j
            self.stats.jobs_received += 1
            if j.clean_jobs and self.on_job and self.last_job is not None:
                pass
            if self.on_job:
                self.on_job(j)
            return "job", j
        if method == "mining.set_difficulty":
            p = message.get("params", [])
            if not p:
                raise StratumProtocolError("missing difficulty")
            self.current_difficulty = p[0]
            self.current_target = target_from_difficulty(p[0])
            return "difficulty", p[0]
        if method == "mining.set_target":
            p = message.get("params", [])
            if not p:
                raise StratumProtocolError("missing target")
            self.current_target = _extract_target(p[0])
            return "target", self.current_target
        ident = message.get("id")
        if ident is not None:
            m = self._pending.pop(ident, None)
            sent_at = self._request_sent_mono.pop(ident, None)
            if sent_at is not None:
                self.last_socket_latency_ms = (time.monotonic() - sent_at) * 1000.0
            if m == "mining.submit" or (m is None and ident not in (None,)):
                ok = message.get("error") is None and (
                    message.get("result") is True
                    or (
                        isinstance(message.get("result"), dict)
                        and str(message["result"].get("status", "OK")).upper() == "OK"
                    )
                )
                if ok:
                    self.stats.accepted_shares += 1
                else:
                    self.stats.rejected_shares += 1
                return "share", ok
            if m == "mining.subscribe":
                self.subscription_result = message.get("result")
                return "subscribe", message.get("error") is None
            if m == "mining.authorize":
                ok = message.get("error") is None and message.get("result") is not False
                self.authorization_result = ok
                if ok:
                    self._session_ready.set()
                return "authorize", ok
            return "response", message
        return "other", message

    def recv_message(self):
        """Receive one newline-delimited JSON-RPC frame.

        The live path reads directly from the socket rather than a buffered
        ``makefile`` object. This avoids Android/Python buffered-reader timeout
        poisoning and lets ``stop()`` unblock a pending recv immediately.
        A legacy ``_file`` is still supported by the deterministic tests.
        """
        if self._file is not None:
            try:
                line = self._file.readline()
            except (socket.timeout, TimeoutError):
                return "timeout", None
            except OSError as exc:
                if self._stop.is_set():
                    return "stopped", None
                if "timed out" in str(exc).lower():
                    return "transport_timeout", None
                raise
            if not line:
                if self._stop.is_set():
                    return "stopped", None
                raise ConnectionError("Stratum connection closed")
            self.last_rx_mono = time.monotonic()
            return self.handle_message(parse_line(line))
        sock = self._sock
        if sock is None:
            raise RuntimeError("Stratum client is not connected")
        while True:
            nl = self._rx_buffer.find(b"\n")
            if nl >= 0:
                line = bytes(self._rx_buffer[:nl])
                del self._rx_buffer[: nl + 1]
                if not line:
                    continue
                self.last_rx_mono = time.monotonic()
                return self.handle_message(parse_line(line))
            try:
                chunk = sock.recv(65536)
            except (socket.timeout, TimeoutError):
                return "timeout", None
            except OSError:
                if self._stop.is_set():
                    return "stopped", None
                raise
            if not chunk:
                if self._stop.is_set():
                    return "stopped", None
                raise ConnectionError("Stratum connection closed")
            self._rx_buffer.extend(chunk)

    def _wait(self, ident):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            kind, val = self.recv_message()
            if kind in ("subscribe", "authorize") and ident not in self._pending:
                return val
            if kind == "stopped" and self._stop.is_set():
                raise TimeoutError("Stratum response interrupted by stop")
        raise TimeoutError("Stratum response timeout")

    def session(self):
        self.connect()
        sid = self.subscribe()
        self._wait(sid)
        aid = self.authorize()
        return self._wait(aid)

    def run(self):
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self.connect()
                self.state = StratumState.SUBSCRIBING
                sid = self.subscribe()
                self._wait(sid)
                self.state = StratumState.AUTHORIZING
                aid = self.authorize()
                if not self._wait(aid):
                    raise StratumProtocolError("pool authorization rejected")
                self.state = StratumState.READY
                backoff = 1.0
                while not self._stop.is_set():
                    kind, _ = self.recv_message()
                    if kind in ("timeout", "transport_timeout"):
                        now = time.monotonic()
                        if now - self.last_tx_mono >= self.keepalive_interval:
                            self._request("mining.ping", [])
                            self.stats.pings_sent += 1
                        continue
                    if kind == "stopped":
                        break
            except (
                OSError,
                ConnectionError,
                TimeoutError,
                ssl.SSLError,
                ValueError,
                RuntimeError,
                StratumProtocolError,
            ):
                self.close()
                if self._stop.is_set() or not self.auto_reconnect:
                    raise
                self.stats.reconnects += 1
                self._stop.wait(backoff)
                backoff = min(self.max_backoff, backoff * 2)
        self.state = StratumState.DISCONNECTED

    def mark_hashes(self, count):
        self.stats.hashes_attempted += int(count)

    def mark_stale(self):
        self.stats.stale_jobs += 1
