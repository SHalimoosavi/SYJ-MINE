from __future__ import annotations

"""Production-oriented Stratum pool failover/keepalive harness.

The harness is intentionally transport-light: it can own real StratumClient
instances or deterministic test doubles. TLS uses Python's certificate and
hostname verification with an explicit SNI server_hostname.
"""

from dataclasses import dataclass
import socket
import ssl
import threading
import time
from urllib.parse import urlparse

from stratum_client import parse_stratum_url


@dataclass(frozen=True)
class PoolEndpoint:
    url: str
    name: str
    priority: int = 0

    @property
    def scheme(self):
        return urlparse(self.url).scheme

    @property
    def host(self):
        return urlparse(self.url).hostname

    @property
    def port(self):
        return urlparse(self.url).port


class TLSConfigurationError(ValueError):
    pass


class KeepaliveTimeout(TimeoutError):
    pass


def validate_tls_sni(
    url: str, context: ssl.SSLContext | None = None
) -> tuple[str, int, ssl.SSLContext]:
    scheme, host, port = parse_stratum_url(url)
    if scheme != "stratum+ssl":
        raise TLSConfigurationError("TLS SNI validation requires stratum+ssl")
    ctx = context or ssl.create_default_context()
    if not ctx.check_hostname:
        raise TLSConfigurationError("TLS certificate hostname validation must remain enabled")
    if ctx.verify_mode == ssl.CERT_NONE:
        raise TLSConfigurationError("TLS certificate verification must remain enabled")
    return host, port, ctx


def open_tls_socket(url: str, timeout: float = 10.0, context: ssl.SSLContext | None = None):
    host, port, ctx = validate_tls_sni(url, context)
    raw = socket.create_connection((host, port), timeout=timeout)
    try:
        return ctx.wrap_socket(raw, server_hostname=host)
    except Exception:
        raw.close()
        raise


class StratumPoolHarness:
    def __init__(
        self,
        pools,
        client_factory,
        reconnect_initial=1.0,
        reconnect_max=30.0,
        keepalive_interval=30.0,
        pong_timeout=10.0,
    ):
        if not pools:
            raise ValueError("at least one pool is required")
        self.pools = [
            p if isinstance(p, PoolEndpoint) else PoolEndpoint(str(p), f"pool-{i}", i)
            for i, p in enumerate(pools)
        ]
        self.pools.sort(key=lambda p: p.priority)
        self.client_factory = client_factory
        self.reconnect_initial = float(reconnect_initial)
        self.reconnect_max = float(reconnect_max)
        self.keepalive_interval = float(keepalive_interval)
        self.pong_timeout = float(pong_timeout)
        if self.reconnect_initial <= 0 or self.reconnect_max < self.reconnect_initial:
            raise ValueError("invalid reconnect backoff")
        if self.keepalive_interval <= 0 or self.pong_timeout <= 0:
            raise ValueError("keepalive timings must be positive")
        self._stop = threading.Event()
        self._thread = None
        self._client = None
        self._lock = threading.RLock()
        self.active_pool = None
        self.failover_count = 0
        self.last_error = None
        self.last_ping_mono = 0.0
        self.last_pong_mono = 0.0
        self._ping_outstanding = False

    def _client_alive(self, client) -> bool:
        return bool(getattr(client, "connected", False))

    def _send_ping(self, client):
        if not self._client_alive(client):
            return False
        client._request("mining.ping", [])
        self.last_ping_mono = time.monotonic()
        self._ping_outstanding = True
        return True

    def observe_message(self, kind, value=None):
        """Feed a decoded client event; returns True for a pong response."""
        if kind in ("response", "pong"):
            self.last_pong_mono = time.monotonic()
            self._ping_outstanding = False
            return True
        return False

    def enforce_keepalive(self, now=None):
        now = time.monotonic() if now is None else float(now)
        if not self._client:
            return False
        if self._ping_outstanding and now - self.last_ping_mono > self.pong_timeout:
            try:
                self._client.close()
            finally:
                self._ping_outstanding = False
            raise KeepaliveTimeout(
                f"{self.active_pool.name if self.active_pool else 'pool'} pong timeout"
            )
        if (
            not self._ping_outstanding
            and now - max(self.last_pong_mono, self.last_ping_mono) >= self.keepalive_interval
        ):
            return self._send_ping(self._client)
        return False

    def connect_once(self, endpoint: PoolEndpoint):
        client = self.client_factory(endpoint.url)
        client.connect()
        with self._lock:
            self._client = client
            self.active_pool = endpoint
            self.last_pong_mono = time.monotonic()
            self._ping_outstanding = False
        return client

    def run_once(self):
        """Attempt pools in priority order, returning the first connected client."""
        errors = []
        for index, endpoint in enumerate(self.pools):
            if self._stop.is_set():
                break
            try:
                client = self.connect_once(endpoint)
                if index:
                    self.failover_count += 1
                self.last_error = None
                return client
            except Exception as exc:
                errors.append(f"{endpoint.name}:{exc}")
        self.last_error = ";".join(errors) if errors else "POOL_SELECTION_STOPPED"
        return None

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="syj-pool-harness")
            self._thread.start()
            return True

    def _loop(self):
        backoff = self.reconnect_initial
        while not self._stop.is_set():
            client = self.run_once()
            if client is None:
                self._stop.wait(backoff)
                backoff = min(self.reconnect_max, backoff * 2.0)
                continue
            backoff = self.reconnect_initial
            try:
                while not self._stop.is_set() and self._client_alive(client):
                    self.enforce_keepalive()
                    self._stop.wait(min(0.25, self.keepalive_interval))
            except KeepaliveTimeout as exc:
                self.last_error = str(exc)
            except Exception as exc:
                self.last_error = str(exc)
            finally:
                try:
                    client.close()
                except Exception:
                    pass
                with self._lock:
                    if self._client is client:
                        self._client = None
                        self.active_pool = None
        self._client = None
        self.active_pool = None

    def stop(self, timeout=5.0):
        self._stop.set()
        client = self._client
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0.1, float(timeout)))
        self._thread = None
        self._client = None
        self.active_pool = None

    @property
    def running(self):
        return bool(self._thread and self._thread.is_alive())
