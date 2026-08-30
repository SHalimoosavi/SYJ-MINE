from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
import hashlib, hmac, json, socket, threading, time


class NodeState(str, Enum):
    PRIMARY_ACTIVE = "PRIMARY_ACTIVE"
    FALLBACK_STANDBY = "FALLBACK_STANDBY"
    FALLBACK_ACTIVE = "FALLBACK_ACTIVE"
    HANDOFF_IN_PROGRESS = "HANDOFF_IN_PROGRESS"


@dataclass(frozen=True)
class Heartbeat:
    node_id: str
    timestamp: float
    generation: int = 0
    lease_owner: str | None = None
    fencing_token: int = 0


class Lease:
    def __init__(self):
        self.owner = None
        self.generation = 0
        self._lock = threading.Lock()

    def acquire(self, node, generation=None):
        with self._lock:
            if self.owner is not None and self.owner != node:
                return False
            gen = self.generation if generation is None else int(generation)
            if gen < self.generation:
                return False
            self.owner = node
            self.generation = gen
            return True

    def release(self, node):
        with self._lock:
            if self.owner != node:
                return False
            self.owner = None
            return True

    def snapshot(self):
        with self._lock:
            return self.owner, self.generation

    def fencing_token(self, node=None):
        with self._lock:
            return self.generation if self.owner is not None else 0


class NodeSupervisor:
    def __init__(
        self,
        node_id,
        role,
        heartbeat_timeout=30.0,
        heartbeat_interval=5.0,
        now=time.monotonic,
        lease=None,
        engine=None,
    ):
        self.node_id = node_id
        self.role = role
        self.heartbeat_timeout = float(heartbeat_timeout)
        self.heartbeat_interval = float(heartbeat_interval)
        self.now = now
        self.state = (
            NodeState.PRIMARY_ACTIVE if role in ("pc", "primary") else NodeState.FALLBACK_STANDBY
        )
        self.last_heartbeat = self.now() if self.state != NodeState.PRIMARY_ACTIVE else None
        self.generation = 0
        self.events = []
        self.lease = lease or Lease()
        self.engine = engine
        self._lock = threading.RLock()
        if self.state == NodeState.PRIMARY_ACTIVE:
            self.lease.acquire(self.node_id, self.generation)

    def _transition(self, new):
        allowed = {
            NodeState.PRIMARY_ACTIVE: {NodeState.HANDOFF_IN_PROGRESS},
            NodeState.HANDOFF_IN_PROGRESS: {NodeState.PRIMARY_ACTIVE, NodeState.FALLBACK_STANDBY},
            NodeState.FALLBACK_STANDBY: {NodeState.FALLBACK_ACTIVE, NodeState.HANDOFF_IN_PROGRESS},
            NodeState.FALLBACK_ACTIVE: {NodeState.HANDOFF_IN_PROGRESS, NodeState.FALLBACK_STANDBY},
        }
        if new != self.state and new not in allowed[self.state]:
            raise RuntimeError(f"INVALID_STATE_TRANSITION:{self.state}->{new}")
        self.state = new

    def heartbeat(self):
        owner, _ = self.lease.snapshot()
        token = (
            self.lease.fencing_token(self.node_id)
            if hasattr(self.lease, "fencing_token")
            else (self.generation if owner == self.node_id else 0)
        )
        return Heartbeat(self.node_id, time.time(), self.generation, owner, int(token or 0))

    def receive_heartbeat(self, hb):
        if hb.node_id != "pc":
            raise ValueError("heartbeat source must be pc")
        with self._lock:
            self.last_heartbeat = self.now()
            self.generation = max(self.generation, hb.generation)
            if int(getattr(hb, "fencing_token", 0)) > 0:
                self.events.append(f"HEARTBEAT_FENCE:{int(hb.fencing_token)}")
            if self.role in ("termux", "fallback") and self.state == NodeState.FALLBACK_ACTIVE:
                self.events.append("PRIMARY_HEARTBEAT_RESTORED")

    def tick(self):
        with self._lock:
            if self.state in (NodeState.PRIMARY_ACTIVE, NodeState.FALLBACK_ACTIVE) and hasattr(
                self.lease, "renew"
            ):
                if not self.lease.renew(self.node_id):
                    self.events.append("LEASE_RENEW_FAILED")
            if self.role in ("termux", "fallback") and self.state == NodeState.FALLBACK_STANDBY:
                if (
                    self.last_heartbeat is not None
                    and self.now() - self.last_heartbeat > self.heartbeat_timeout
                ):
                    if not self.lease.acquire(self.node_id, self.generation + 1):
                        self.events.append("FAILOVER_LEASE_DENIED")
                        return self.state
                    self.generation += 1
                    self._transition(NodeState.FALLBACK_ACTIVE)
                    if self.engine is not None:
                        try:
                            if not self.engine.start():
                                raise RuntimeError(
                                    getattr(self.engine, "error", "ENGINE_START_FAILED")
                                )
                        except Exception as exc:
                            self.events.append(f"FAILOVER_ENGINE_START_FAILED:{exc}")
                            self.lease.release(self.node_id)
                            self._transition(NodeState.FALLBACK_STANDBY)
                            return self.state
                    self.events.append("AUTOMATIC_FAILOVER")
            return self.state

    def notify_resume(self):
        with self._lock:
            if self.role not in ("pc", "primary"):
                raise RuntimeError("resume command belongs to PC")
            self._transition(NodeState.HANDOFF_IN_PROGRESS)
            self.generation += 1
            self.events.append("HANDOFF_REQUESTED")
            token = (
                self.lease.fencing_token(self.node_id)
                if hasattr(self.lease, "fencing_token")
                else self.generation
            )
            return {
                "type": "HANDOFF_REQUEST",
                "generation": self.generation,
                "fencing_token": int(token or 0),
                "node_id": self.node_id,
            }

    def receive_handoff(self, msg):
        with self._lock:
            if self.role not in ("termux", "fallback") or msg.get("type") != "HANDOFF_REQUEST":
                raise RuntimeError("HANDOFF_REQUEST_INVALID")
            gen = int(msg.get("generation", -1))
            incoming_fence = int(msg.get("fencing_token", gen))
            local_fence = (
                self.lease.fencing_token(self.node_id)
                if hasattr(self.lease, "fencing_token")
                else self.generation
            )
            if incoming_fence < int(local_fence or 0):
                raise RuntimeError("HANDOFF_FENCING_REPLAY")
            if gen < self.generation:
                raise RuntimeError("HANDOFF_GENERATION_REPLAY")

            # v0.6.1 fix: idempotent in both active and standby.
            if self.state == NodeState.FALLBACK_STANDBY:
                owner, _ = self.lease.snapshot()
                if owner == self.node_id:
                    self.lease.release(self.node_id)
                elif owner is not None and owner != msg.get("node_id"):
                    raise RuntimeError("HANDOFF_LEASE_HELD_BY_OTHER")
                self.generation = max(self.generation, gen)
                self.events.append("HANDOFF_IDEMPOTENT_STANDBY")
                return {
                    "type": "HANDOFF_ACK",
                    "generation": self.generation,
                    "node_id": self.node_id,
                }

            if self.state != NodeState.FALLBACK_ACTIVE:
                raise RuntimeError("HANDOFF_TERMUX_INVALID_STATE")

            self.generation = gen
            self._transition(NodeState.HANDOFF_IN_PROGRESS)
            self.events.append("HANDOFF_REQUEST_ACCEPTED")
            return {"type": "HANDOFF_ACK", "generation": gen, "node_id": self.node_id}

    def receive_resume(self, msg):
        x = dict(msg)
        x["type"] = "HANDOFF_REQUEST"
        return self.receive_handoff(x)

    def complete_fallback_stop(self):
        with self._lock:
            if (
                self.role not in ("termux", "fallback")
                or self.state != NodeState.HANDOFF_IN_PROGRESS
            ):
                raise RuntimeError("FALLBACK_STOP_NOT_IN_PROGRESS")
            if self.engine is not None:
                self.engine.stop()
            self.lease.release(self.node_id)
            self._transition(NodeState.FALLBACK_STANDBY)
            self.events.append("FALLBACK_LEASE_RELEASED")

    def complete_primary_handoff(self):
        with self._lock:
            if self.role not in ("pc", "primary") or self.state != NodeState.HANDOFF_IN_PROGRESS:
                raise RuntimeError("PRIMARY_HANDOFF_NOT_IN_PROGRESS")
            if not self.lease.acquire(self.node_id, self.generation):
                raise RuntimeError("PRIMARY_LEASE_UNAVAILABLE")
            self._transition(NodeState.PRIMARY_ACTIVE)
            if self.engine is not None:
                if not self.engine.start():
                    raise RuntimeError(getattr(self.engine, "error", "ENGINE_START_FAILED"))
            self.events.append("PRIMARY_ACTIVE")


class _Signed:
    def __init__(self, secret):
        if isinstance(secret, str):
            secret = secret.encode()
        self.secret = bytes(secret or b"")

    def sign(self, obj):
        body = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        return hmac.new(self.secret, body, hashlib.sha256).hexdigest()

    def pack(self, obj):
        x = dict(obj)
        x["signature"] = self.sign(x)
        return (json.dumps(x, separators=(",", ":")) + "\n").encode()

    def verify(self, x):
        y = dict(x)
        sig = y.pop("signature", "")
        return hmac.compare_digest(sig, self.sign(y))


class HeartbeatServer:
    def __init__(self, supervisor, secret, host="0.0.0.0", port=8765):
        self.supervisor = supervisor
        self.signer = _Signed(secret)
        self.host, self.port = host, int(port)
        self.sock = None
        self.stop_event = threading.Event()
        self.clients = []
        self.lock = threading.Lock()
        self._threads = []

    def start(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((self.host, self.port))
        self.sock.listen()
        threading.Thread(target=self._accept, daemon=True, name="syj-heartbeat-accept").start()
        threading.Thread(
            target=self._broadcast, daemon=True, name="syj-heartbeat-broadcast"
        ).start()

    def _accept(self):
        while not self.stop_event.is_set():
            try:
                self.sock.settimeout(1)
                c, _ = self.sock.accept()
                with self.lock:
                    self.clients.append(c)
            except socket.timeout:
                continue
            except OSError:
                break

    def _broadcast(self):
        while not self.stop_event.wait(self.supervisor.heartbeat_interval):
            pkt = self.signer.pack({"type": "HEARTBEAT", **self.supervisor.heartbeat().__dict__})
            with self.lock:
                clients = list(self.clients)
            for c in clients:
                try:
                    c.sendall(pkt)
                except OSError:
                    try:
                        c.close()
                    except Exception:
                        pass
                    with self.lock:
                        if c in self.clients:
                            self.clients.remove(c)

    def stop(self):
        self.stop_event.set()
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        with self.lock:
            clients = list(self.clients)
            self.clients.clear()
        for c in clients:
            try:
                c.close()
            except Exception:
                pass


class HeartbeatClient:
    def __init__(self, supervisor, secret, host, port=8765, timeout=2):
        self.supervisor = supervisor
        self.signer = _Signed(secret)
        self.host, self.port, self.timeout = host, int(port), timeout

    def poll_once(self):
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
                s.settimeout(self.timeout)
                line = s.makefile("rb").readline()
            obj = json.loads(line.decode())
            if not self.signer.verify(obj) or obj.get("type") != "HEARTBEAT":
                return False
            obj.pop("type", None)
            obj.pop("signature", None)
            self.supervisor.receive_heartbeat(Heartbeat(**obj))
            return True
        except Exception:
            return False


class ControlServer:
    def __init__(self, supervisor, secret, host="0.0.0.0", port=8766, engine=None):
        self.supervisor = supervisor
        self.signer = _Signed(secret)
        self.host = host
        self.port = int(port)
        self.engine = engine
        self.sock = None
        self.stop_event = threading.Event()

    def start(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((self.host, self.port))
        self.sock.listen(8)
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        threading.Thread(
            target=self._loop,
            daemon=True,
            name="syj-control",
        ).start()
        return self.port

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                c, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue

            try:
                x = json.loads(c.recv(8192).decode())
                if not self.signer.verify(x):
                    raise RuntimeError("CONTROL_SIGNATURE_INVALID")

                if x.get("type") not in ("HANDOFF_REQUEST", "RESUME"):
                    raise RuntimeError("CONTROL_MESSAGE_INVALID")

                if x.get("type") == "RESUME":
                    ack = self.supervisor.receive_resume(x)
                else:
                    ack = self.supervisor.receive_handoff(x)

                if self.engine:
                    self.engine.stop()

                if self.supervisor.state == NodeState.HANDOFF_IN_PROGRESS:
                    self.supervisor.complete_fallback_stop()

                c.sendall(self.signer.pack(ack))

            except Exception as e:
                c.sendall((json.dumps({"error": str(e)}) + "\n").encode())
            finally:
                c.close()

    def stop(self):
        self.stop_event.set()
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass


class ControlClient:
    def __init__(self, host, port, secret, timeout=3):
        self.host = host
        self.port = int(port)
        self.signer = _Signed(secret)
        self.timeout = timeout

    def send_handoff(self, msg):
        with socket.create_connection(
            (self.host, self.port),
            self.timeout,
        ) as s:
            s.sendall(self.signer.pack(msg))
            s.settimeout(self.timeout)
            x = json.loads(s.recv(8192).decode())

            if "error" in x:
                raise RuntimeError(x["error"])

            if not self.signer.verify(x) or x.get("type") != "HANDOFF_ACK":
                raise RuntimeError("HANDOFF_ACK_INVALID")

            return x

    def send_resume(self, generation=0):
        return self.send_handoff(
            {
                "type": "RESUME",
                "generation": int(generation),
                "node_id": "pc",
            }
        )
