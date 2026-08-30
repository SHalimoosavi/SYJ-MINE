from __future__ import annotations

"""Authenticated JSON-RPC fleet control with fail-closed mutation semantics."""

from dataclasses import dataclass
import hashlib
import hmac
import json
import threading
import time
from typing import Any, Callable

EXECUTION_POLICY_AUTHORIZED = False


class FleetProtocolError(RuntimeError):
    pass


class AuthenticationError(FleetProtocolError):
    pass


class AuthorizationError(FleetProtocolError):
    pass


class ReplayError(FleetProtocolError):
    pass


class LeaseInvariantError(FleetProtocolError):
    pass


@dataclass(frozen=True)
class FleetRequest:
    jsonrpc: str
    request_id: str | int
    method: str
    params: dict[str, Any]
    nonce: str
    timestamp: float
    signature: str


class HMACAuthenticator:
    def __init__(self, secret: str | bytes):
        self.secret = secret.encode() if isinstance(secret, str) else bytes(secret)
        if not self.secret:
            raise ValueError("HMAC secret must not be empty")

    @staticmethod
    def canonical(obj: dict[str, Any]) -> bytes:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )

    def sign(self, obj: dict[str, Any]) -> str:
        return hmac.new(self.secret, self.canonical(obj), hashlib.sha256).hexdigest()

    def pack(self, request_id, method, params=None, nonce=None, timestamp=None) -> dict[str, Any]:
        body = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params or {},
            "nonce": nonce
            or hmac.new(self.secret, str(time.time_ns()).encode(), hashlib.sha256).hexdigest()[:32],
            "timestamp": time.time() if timestamp is None else float(timestamp),
        }
        body["signature"] = self.sign(body)
        return body

    def verify(self, message: dict[str, Any], max_clock_skew=60.0) -> FleetRequest:
        if not isinstance(message, dict):
            raise AuthenticationError("REQUEST_NOT_OBJECT")
        sig = message.get("signature")
        body = dict(message)
        body.pop("signature", None)
        if not isinstance(sig, str) or not hmac.compare_digest(sig, self.sign(body)):
            raise AuthenticationError("HMAC_SIGNATURE_INVALID")
        if body.get("jsonrpc") != "2.0":
            raise FleetProtocolError("JSONRPC_VERSION_INVALID")
        if not isinstance(body.get("method"), str):
            raise FleetProtocolError("METHOD_INVALID")
        if not isinstance(body.get("params"), dict):
            raise FleetProtocolError("PARAMS_INVALID")
        ts = float(body.get("timestamp", 0))
        if abs(time.time() - ts) > float(max_clock_skew):
            raise ReplayError("REQUEST_TIMESTAMP_OUT_OF_WINDOW")
        nonce = body.get("nonce")
        if not isinstance(nonce, str) or not nonce:
            raise ReplayError("REQUEST_NONCE_REQUIRED")
        return FleetRequest("2.0", body.get("id"), body["method"], body["params"], nonce, ts, sig)


class FleetController:
    """Dispatches safe read/control methods while enforcing lease ownership."""

    READ_METHODS = {"fleet.status"}
    MUTATING_METHODS = {"miner.start", "miner.stop", "worker.throttle", "lease.handoff"}

    def __init__(
        self,
        node_id: str,
        lease,
        engine=None,
        execution_authorized=False,
        status_provider: Callable[[], dict[str, Any]] | None = None,
    ):
        self.node_id = node_id
        self.lease = lease
        self.engine = engine
        self.execution_authorized = bool(execution_authorized)
        self.status_provider = status_provider
        self._seen_nonces: set[str] = set()
        self._lock = threading.RLock()

    def _lease_snapshot(self):
        snap = (
            self.lease.detailed_snapshot()
            if hasattr(self.lease, "detailed_snapshot")
            else self.lease.snapshot()
        )
        if not isinstance(snap, (tuple, list)) or len(snap) < 2:
            raise LeaseInvariantError("LEASE_SNAPSHOT_INVALID")
        if len(snap) < 3 and hasattr(self.lease, "fencing_token"):
            owner = snap[0]
            token = self.lease.fencing_token(owner) if owner is not None else 0
            snap = tuple(snap) + (token,)
        return snap

    def _assert_owner(self):
        owner, *_ = self._lease_snapshot()
        if owner != self.node_id:
            raise LeaseInvariantError("ACTIVE_LEASE_NOT_OWNED_BY_NODE")

    def _status(self):
        snap = self._lease_snapshot()
        out = {
            "node_id": self.node_id,
            "execution_policy_authorized": self.execution_authorized,
            "active_lease": snap[0] is not None,
            "lease_owner": snap[0],
            "lease_generation": snap[1] if len(snap) > 1 else None,
            "lease_fencing_token": snap[2] if len(snap) > 2 else None,
        }
        if self.engine is not None:
            try:
                out["miner"] = self.engine.snapshot().__dict__.copy()
            except Exception:
                pass
        if self.status_provider:
            out.update(self.status_provider())
        return out

    def dispatch(self, request: FleetRequest | dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if isinstance(request, dict):
                raise FleetProtocolError("UNVERIFIED_REQUEST")
            if request.nonce in self._seen_nonces:
                raise ReplayError("REQUEST_NONCE_REPLAY")
            self._seen_nonces.add(request.nonce)
            if len(self._seen_nonces) > 4096:
                self._seen_nonces = set(list(self._seen_nonces)[-2048:])
            if request.method in self.READ_METHODS:
                return {"ok": True, "result": self._status()}
            if request.method not in self.MUTATING_METHODS:
                raise FleetProtocolError("METHOD_NOT_ALLOWED")
            if not self.execution_authorized:
                raise AuthorizationError("MINING_EXECUTION_NOT_AUTHORIZED")
            self._assert_owner()
            if request.method == "miner.start":
                if self.engine is None or not hasattr(self.engine, "start"):
                    raise FleetProtocolError("MINER_START_UNSUPPORTED")
                started = bool(self.engine.start())
                if not started:
                    error = getattr(self.engine, "error", None)
                    raise FleetProtocolError(str(error or "MINER_START_FAILED"))
                return {"ok": True, "result": {"state": "RUNNING"}}
            if request.method == "miner.stop":
                if self.engine is None or not hasattr(self.engine, "stop"):
                    raise FleetProtocolError("MINER_STOP_UNSUPPORTED")
                self.engine.stop()
                return {"ok": True, "result": {"state": "STOPPED"}}
            if request.method == "worker.throttle":
                threads = int(request.params.get("threads", 0))
                if threads < 1:
                    raise FleetProtocolError("THREAD_LIMIT_INVALID")
                if self.engine is None or not hasattr(self.engine, "set_thread_limit"):
                    raise FleetProtocolError("WORKER_THROTTLE_UNSUPPORTED")
                self.engine.set_thread_limit(threads)
                return {"ok": True, "result": {"threads": threads}}
            if request.method == "lease.handoff":
                target = str(request.params.get("target_node", ""))
                if not target or target == self.node_id:
                    raise FleetProtocolError("HANDOFF_TARGET_INVALID")
                generation = int(request.params.get("generation", 0))
                if generation < 0:
                    raise FleetProtocolError("HANDOFF_GENERATION_INVALID")
                if self.engine is not None:
                    self.engine.stop()
                if hasattr(self.lease, "handoff"):
                    transferred = bool(self.lease.handoff(self.node_id, target, generation))
                    if not transferred:
                        raise LeaseInvariantError("LEASE_HANDOFF_FAILED")
                    snap = self._lease_snapshot()
                    return {
                        "ok": True,
                        "result": {
                            "target_node": target,
                            "generation": snap[1],
                            "fencing_token": snap[2] if len(snap) > 2 else None,
                            "transferred": True,
                        },
                    }
                if not self.lease.release(self.node_id):
                    raise LeaseInvariantError("LEASE_RELEASE_FAILED")
                return {
                    "ok": True,
                    "result": {"target_node": target, "generation": generation, "released": True},
                }
            raise FleetProtocolError("METHOD_NOT_ALLOWED")


class FleetServer:
    """Line-delimited JSON-RPC/HMAC TCP server with deterministic thread teardown."""

    def __init__(
        self,
        controller: FleetController,
        authenticator: HMACAuthenticator,
        host="127.0.0.1",
        port=0,
    ):
        import socket

        self.controller = controller
        self.authenticator = authenticator
        self.host, self.port = host, int(port)
        self.sock = None
        self._stop = threading.Event()
        self._accept_thread = None
        self._client_threads = []
        self._lock = threading.Lock()
        self._socket = socket

    def start(self):
        with self._lock:
            if self._accept_thread and self._accept_thread.is_alive():
                return self.port
            s = self._socket.socket()
            s.setsockopt(self._socket.SOL_SOCKET, self._socket.SO_REUSEADDR, 1)
            s.bind((self.host, self.port))
            s.listen(8)
            s.settimeout(0.25)
            self.sock = s
            self.port = s.getsockname()[1]
            self._stop.clear()
            self._accept_thread = threading.Thread(
                target=self._accept, daemon=True, name="syj-fleet-server"
            )
            self._accept_thread.start()
            return self.port

    def _accept(self):
        while not self._stop.is_set():
            try:
                c, _ = self.sock.accept()
            except self._socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(
                target=self._handle, args=(c,), daemon=True, name="syj-fleet-client"
            )
            with self._lock:
                self._client_threads.append(t)
            t.start()

    def _handle(self, conn):
        with conn:
            conn.settimeout(2)
            try:
                line = b""
                while not line.endswith(b"\n") and len(line) < 65536:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    line += chunk
                msg = json.loads(line.decode("utf-8"))
                req = self.authenticator.verify(msg)
                result = self.controller.dispatch(req)
                response = {"jsonrpc": "2.0", "id": req.request_id, **result}
            except Exception as exc:
                response = {
                    "jsonrpc": "2.0",
                    "id": msg.get("id") if "msg" in locals() and isinstance(msg, dict) else None,
                    "ok": False,
                    "error": str(exc),
                }
            conn.sendall((json.dumps(response, separators=(",", ":")) + "\n").encode())

    def stop(self, timeout=3.0):
        self._stop.set()
        s = self.sock
        self.sock = None
        if s:
            try:
                s.close()
            except OSError:
                pass
        t = self._accept_thread
        self._accept_thread = None
        if t and t is not threading.current_thread():
            t.join(max(0.1, float(timeout)))
        with self._lock:
            clients = list(self._client_threads)
            self._client_threads.clear()
        for c in clients:
            if c is not threading.current_thread():
                c.join(max(0.05, float(timeout)))


class FleetClient:
    def __init__(self, host, port, authenticator: HMACAuthenticator, timeout=3.0):
        self.host, self.port, self.authenticator, self.timeout = (
            host,
            int(port),
            authenticator,
            float(timeout),
        )

    def call(self, method, params=None, request_id=1):
        import socket

        msg = self.authenticator.pack(request_id, method, params)
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
            s.sendall((json.dumps(msg, separators=(",", ":")) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        if not data:
            raise ConnectionError("fleet server closed connection")
        response = json.loads(data.decode())
        if not response.get("ok"):
            raise FleetProtocolError(response.get("error", "FLEET_REQUEST_FAILED"))
        return response["result"]
