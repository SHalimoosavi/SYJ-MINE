from __future__ import annotations
from dataclasses import dataclass
import hmac
import hashlib
import json
import socket
import threading
import time


@dataclass(frozen=True)
class LeaseToken:
    owner: str
    generation: int
    fencing_token: int
    expires_at: float


class InMemoryLeaseAuthority:
    """Reference authority for tests and single-process development."""

    def __init__(self, ttl=15.0, clock=time.monotonic):
        self.ttl = float(ttl)
        self.clock = clock
        self._lock = threading.Lock()
        self.owner = None
        self.generation = 0
        self.fencing_token = 0
        self.expires_at = 0.0

    def acquire(self, owner, generation=None):
        with self._lock:
            now = self.clock()
            if self.owner is not None and now < self.expires_at and self.owner != owner:
                return None
            requested = self.generation if generation is None else int(generation)
            self.generation = max(self.generation, requested)
            self.fencing_token += 1
            self.owner = owner
            self.expires_at = now + self.ttl
            return LeaseToken(owner, self.generation, self.fencing_token, self.expires_at)

    def renew(self, token):
        with self._lock:
            if not self._valid(token):
                return None
            self.expires_at = self.clock() + self.ttl
            return LeaseToken(token.owner, token.generation, token.fencing_token, self.expires_at)

    def release(self, token):
        with self._lock:
            if not self._valid(token):
                return False
            self.owner = None
            self.expires_at = 0.0
            return True

    def _valid(self, token):
        return (
            self.owner == token.owner
            and self.fencing_token == token.fencing_token
            and self.clock() < self.expires_at
        )

    def handoff(self, token, target, generation=None):
        with self._lock:
            if not self._valid(token):
                return None
            target = str(target)
            if not target or target == token.owner:
                return None
            requested = self.generation if generation is None else int(generation)
            self.generation = max(self.generation, requested) + 1
            self.fencing_token += 1
            self.owner = target
            self.expires_at = self.clock() + self.ttl
            return LeaseToken(target, self.generation, self.fencing_token, self.expires_at)

    def snapshot(self):
        with self._lock:
            return self.owner, self.generation, self.fencing_token, self.expires_at


class NetworkLeaseClient:
    """Minimal authenticated JSON lease client; server implementation is intentionally separate."""

    def __init__(self, host, port=8770, secret=b"", timeout=3):
        self.host = host
        self.port = int(port)
        self.secret = secret.encode() if isinstance(secret, str) else bytes(secret)
        self.timeout = timeout

    def _sign(self, obj):
        body = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        return hmac.new(self.secret, body, hashlib.sha256).hexdigest()

    def request(self, operation, **fields):
        payload = {"operation": operation, **fields}
        payload["signature"] = self._sign(payload)
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode()
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
            s.sendall(data)
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
        if not buf:
            raise ConnectionError("lease authority closed connection")
        response = json.loads(buf.decode())
        if response.get("error"):
            raise RuntimeError(response["error"])
        return response


class LeaseAuthorityServer:
    """Small authenticated lease authority suitable for a two-node LAN deployment."""

    def __init__(self, secret=b"", host="127.0.0.1", port=8770, ttl=15.0):
        self.authority = InMemoryLeaseAuthority(ttl=ttl)
        self.secret = secret.encode() if isinstance(secret, str) else bytes(secret)
        self.host = host
        self.port = int(port)
        self.sock = None
        self.stop_event = threading.Event()
        self._threads = []

    def _sign(self, obj):
        body = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        return hmac.new(self.secret, body, hashlib.sha256).hexdigest()

    def _valid(self, x):
        y = dict(x)
        sig = y.pop("signature", "")
        return hmac.compare_digest(sig, self._sign(y))

    def start(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((self.host, self.port))
        self.sock.listen()
        t = threading.Thread(target=self._accept, daemon=True, name="syj-lease-authority")
        t.start()
        self._threads.append(t)
        return self.sock.getsockname()[1]

    def _accept(self):
        while not self.stop_event.is_set():
            try:
                self.sock.settimeout(1)
                c, _ = self.sock.accept()
                t = threading.Thread(
                    target=self._handle, args=(c,), daemon=True, name="syj-lease-client"
                )
                t.start()
                self._threads.append(t)
            except socket.timeout:
                continue
            except OSError:
                break

    def _handle(self, c):
        with c:
            try:
                line = c.makefile("rb").readline()
                x = json.loads(line.decode())
                if not self._valid(x):
                    raise RuntimeError("LEASE_SIGNATURE_INVALID")
                op = x.get("operation")
                result = None
                if op == "acquire":
                    result = self.authority.acquire(x["owner"], x.get("generation"))
                elif op == "renew":
                    result = self.authority.renew(
                        LeaseToken(
                            x["owner"],
                            int(x["generation"]),
                            int(x["fencing_token"]),
                            float(x["expires_at"]),
                        )
                    )
                elif op == "release":
                    result = self.authority.release(
                        LeaseToken(
                            x["owner"],
                            int(x["generation"]),
                            int(x["fencing_token"]),
                            float(x["expires_at"]),
                        )
                    )
                elif op == "handoff":
                    result = self.authority.handoff(
                        LeaseToken(
                            x["owner"],
                            int(x["generation"]),
                            int(x["fencing_token"]),
                            float(x["expires_at"]),
                        ),
                        x["target"],
                        x.get("new_generation"),
                    )
                elif op == "snapshot":
                    result = self.authority.snapshot()
                else:
                    raise RuntimeError("LEASE_OPERATION_INVALID")
                if isinstance(result, LeaseToken):
                    out = {
                        "owner": result.owner,
                        "generation": result.generation,
                        "fencing_token": result.fencing_token,
                        "expires_at": result.expires_at,
                    }
                elif isinstance(result, tuple):
                    out = {
                        "owner": result[0],
                        "generation": result[1],
                        "fencing_token": result[2],
                        "expires_at": result[3],
                    }
                else:
                    out = {"result": result}
                c.sendall((json.dumps(out) + "\n").encode())
            except Exception as exc:
                c.sendall((json.dumps({"error": str(exc)}) + "\n").encode())

    def stop(self):
        self.stop_event.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(2)
        self._threads = []


class NetworkLeaseAuthority:
    """Client facade returning LeaseToken objects and enforcing fencing at the authority."""

    def __init__(self, host, port=8770, secret=b"", timeout=3):
        self.client = NetworkLeaseClient(host, port, secret, timeout)

    def acquire(self, owner, generation=None):
        r = self.client.request("acquire", owner=owner, generation=generation)
        return (
            None
            if "owner" not in r
            else LeaseToken(
                r["owner"], int(r["generation"]), int(r["fencing_token"]), float(r["expires_at"])
            )
        )

    def renew(self, token):
        r = self.client.request(
            "renew",
            owner=token.owner,
            generation=token.generation,
            fencing_token=token.fencing_token,
            expires_at=token.expires_at,
        )
        return (
            None
            if "owner" not in r
            else LeaseToken(
                r["owner"], int(r["generation"]), int(r["fencing_token"]), float(r["expires_at"])
            )
        )

    def release(self, token):
        return bool(
            self.client.request(
                "release",
                owner=token.owner,
                generation=token.generation,
                fencing_token=token.fencing_token,
                expires_at=token.expires_at,
            ).get("result")
        )

    def handoff(self, owner, target, generation=None):
        # NetworkLeaseAuthority needs the current local token for authenticated handoff.
        raise NotImplementedError("use FencedLeaseAdapter.handoff")

    def snapshot(self):
        r = self.client.request("snapshot")
        return (
            r.get("owner"),
            int(r.get("generation", 0)),
            int(r.get("fencing_token", 0)),
            float(r.get("expires_at", 0)),
        )


class FencedLeaseAdapter:
    """NodeSupervisor-compatible adapter over NetworkLeaseAuthority."""

    def __init__(self, authority):
        self.authority = authority
        self._tokens = {}
        self._lock = threading.RLock()

    def acquire(self, node, generation=None):
        with self._lock:
            token = self.authority.acquire(node, generation)
            if token:
                self._tokens[node] = token
                return True
            return False

    def release(self, node):
        with self._lock:
            token = self._tokens.get(node)
            if not token:
                return False
            ok = self.authority.release(token)
            if ok:
                self._tokens.pop(node, None)
            return ok

    def snapshot(self):
        return self.authority.snapshot()[:2]

    def detailed_snapshot(self):
        snap = self.authority.snapshot()
        return tuple(snap) if isinstance(snap, (tuple, list)) else snap

    def token(self, node):
        with self._lock:
            return self._tokens.get(node)

    def fencing_token(self, node):
        with self._lock:
            token = self._tokens.get(node)
            return None if token is None else token.fencing_token

    def renew(self, node):
        with self._lock:
            token = self._tokens.get(node)
            if token is None:
                return False
            fresh = self.authority.renew(token)
            if fresh is None:
                self._tokens.pop(node, None)
                return False
            self._tokens[node] = fresh
            return True

    def handoff(self, node, target, generation=None):
        with self._lock:
            token = self._tokens.get(node)
            if token is None:
                return False
            if hasattr(self.authority, "client"):
                r = self.authority.client.request(
                    "handoff",
                    owner=token.owner,
                    generation=token.generation,
                    fencing_token=token.fencing_token,
                    expires_at=token.expires_at,
                    target=str(target),
                    new_generation=generation,
                )
                fresh = (
                    None
                    if "owner" not in r
                    else LeaseToken(
                        r["owner"],
                        int(r["generation"]),
                        int(r["fencing_token"]),
                        float(r["expires_at"]),
                    )
                )
            else:
                fresh = self.authority.handoff(token, target, generation)
            if fresh is None:
                return False
            self._tokens.pop(node, None)
            self._tokens[target] = fresh
            return True
