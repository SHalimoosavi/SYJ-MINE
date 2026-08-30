from __future__ import annotations

"""Authoritative, thread-safe bridge between the mining subsystems and web control plane."""

from dataclasses import asdict, dataclass
import threading
import time
from typing import Any


@dataclass(frozen=True)
class ControlPlaneSnapshot:
    timestamp: float
    node_id: str
    miner: dict[str, Any]
    workers: list[dict[str, Any]]
    stratum: dict[str, Any]
    pool: dict[str, Any]
    lease: dict[str, Any]
    power: dict[str, Any]
    telemetry: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _num(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class ControlPlaneAdapter:
    """Read-only state bus plus references to the existing authoritative controllers.

    The adapter never starts worker threads, never changes miner state, and never
    manufactures telemetry. Mutations remain exclusively in FleetController.
    """

    def __init__(
        self,
        engine=None,
        stratum_client=None,
        lease=None,
        power_collector=None,
        pool_harness=None,
        node_id="pc",
        telemetry=None,
        fleet_controller=None,
    ):
        self.engine = engine
        self.stratum_client = stratum_client or getattr(
            getattr(engine, "backend", None), "client", None
        )
        self.lease = lease
        self.power_collector = power_collector
        self.pool_harness = pool_harness
        self.node_id = str(node_id)
        self._legacy_telemetry = telemetry
        self.fleet_controller = fleet_controller
        self._lock = threading.RLock()
        self._last_power = None

    @property
    def controller(self):
        return self.fleet_controller

    def _lease(self):
        if self.lease is None:
            return {
                "active": False,
                "owner": None,
                "generation": None,
                "fencing_token": None,
                "expires_at": None,
                "expires_in_seconds": None,
            }
        try:
            snap = (
                self.lease.detailed_snapshot()
                if hasattr(self.lease, "detailed_snapshot")
                else self.lease.snapshot()
            )
            if not isinstance(snap, (tuple, list)):
                raise ValueError
            owner = snap[0] if len(snap) > 0 else None
            generation = snap[1] if len(snap) > 1 else None
            fencing = snap[2] if len(snap) > 2 else None
            if fencing is None and owner is not None and hasattr(self.lease, "fencing_token"):
                try:
                    fencing = self.lease.fencing_token(owner)
                except Exception:
                    fencing = None
            expires_at = snap[3] if len(snap) > 3 else None
            expires_in = None
            if expires_at is not None and float(expires_at) > 0:
                # Network/in-memory LeaseManager uses monotonic expiry. Local
                # NodeSupervisor leases intentionally have no wall-clock TTL.
                try:
                    expires_in = max(0.0, float(expires_at) - time.monotonic())
                except (TypeError, ValueError):
                    expires_in = None
            return {
                "active": owner is not None,
                "owner": owner,
                "generation": generation,
                "fencing_token": fencing,
                "expires_at": expires_at,
                "expires_in_seconds": expires_in,
            }
        except Exception:
            return {
                "active": False,
                "owner": None,
                "generation": None,
                "fencing_token": None,
                "expires_at": None,
                "expires_in_seconds": None,
                "error": "LEASE_STATE_UNAVAILABLE",
            }

    def _power(self):
        # PowerCollector is a real hardware read path. A missing sample is
        # represented as unavailable, never as synthetic watts.
        sample = None
        if self.power_collector is not None:
            try:
                sample = self.power_collector.read()
            except Exception:
                sample = None
        if sample is None and self.engine is not None:
            provider = getattr(self.engine, "power_provider", None)
            sample = getattr(provider, "last_sample", None)
            if sample is None:
                history = getattr(self.engine, "power_history", None)
                if history:
                    try:
                        sample = history[-1]
                    except Exception:
                        pass
        if sample is None:
            return {
                "available": False,
                "voltage_v": None,
                "current_a": None,
                "wattage_w": None,
                "provider": None,
                "timestamp": None,
            }
        return {
            "available": True,
            "voltage_v": _num(getattr(sample, "voltage_v", None)),
            "current_a": _num(getattr(sample, "current_a", None)),
            "wattage_w": _num(getattr(sample, "watts", None)),
            "provider": getattr(sample, "provider", None),
            "timestamp": getattr(sample, "timestamp", None),
        }

    def _miner(self):
        if self.engine is None:
            return {
                "state": "IDLE",
                "raw_state": "STOPPED",
                "threads": 0,
                "active_workers": 0,
                "hashrate_hps": None,
                "uptime_seconds": 0,
                "error": None,
                "jobs_completed": 0,
                "thread_limit": 0,
            }
        try:
            snap = self.engine.snapshot()
            raw = str(getattr(snap, "state", "STOPPED"))
            operational = {
                "MINING": "RUNNING",
                "INITIALIZING": "STARTING",
                "STOPPED": "STOPPED",
                "PAUSED": "PAUSED",
                "ERROR": "ERROR",
                "DRAINING": "DRAINING",
            }.get(raw, raw)
            return {
                "state": operational,
                "raw_state": raw,
                "mode": getattr(snap, "mode", None),
                "threads": _int(getattr(snap, "threads", 0)),
                "active_workers": _int(getattr(snap, "active_workers", 0)),
                "hashrate_hps": _num(getattr(snap, "last_hashrate_hps", None)),
                "uptime_seconds": _num(getattr(snap, "uptime_seconds", 0)) or 0,
                "error": getattr(snap, "error", None),
                "jobs_completed": _int(getattr(snap, "jobs_completed", 0)),
                "thread_limit": _int(
                    getattr(self.engine, "thread_limit", getattr(snap, "threads", 0))
                ),
            }
        except Exception as exc:
            return {
                "state": "ERROR",
                "raw_state": "ERROR",
                "threads": 0,
                "active_workers": 0,
                "hashrate_hps": None,
                "uptime_seconds": 0,
                "error": f"ENGINE_SNAPSHOT_ERROR:{exc}",
                "jobs_completed": 0,
            }

    def _workers(self, miner):
        rates = {}
        try:
            rates = dict(getattr(self.engine, "worker_hashrate_hps", {}) or {})
        except Exception:
            rates = {}
        workers = []
        total = miner.get("threads", 0)
        limit = miner.get("thread_limit", total)
        for i in range(max(0, int(total))):
            workers.append(
                {
                    "worker_id": i,
                    "status": "RUNNING"
                    if i < limit and i < miner.get("active_workers", 0)
                    else "IDLE",
                    "hashrate_hps": _num(rates.get(i, rates.get(str(i)))),
                    "active": bool(i < limit and i < miner.get("active_workers", 0)),
                }
            )
        return workers

    def _stratum(self):
        c = self.stratum_client
        if c is None:
            return {
                "state": "DISCONNECTED",
                "connected": False,
                "endpoint": None,
                "active_job_id": None,
                "target": None,
                "difficulty": None,
                "accepted_shares": 0,
                "rejected_shares": 0,
                "hashes_attempted": 0,
                "socket_latency_ms": None,
                "reconnects": 0,
                "connection_errors": 0,
            }
        stats = getattr(c, "stats", None)
        job = getattr(c, "last_job", None)
        return {
            "state": getattr(c, "state", "DISCONNECTED"),
            "connected": bool(getattr(c, "connected", False)),
            "endpoint": getattr(c, "url", None),
            "active_job_id": getattr(job, "job_id", None),
            "target": getattr(c, "current_target", None),
            "difficulty": getattr(c, "current_difficulty", None),
            "accepted_shares": _int(getattr(stats, "accepted_shares", 0)),
            "rejected_shares": _int(getattr(stats, "rejected_shares", 0)),
            "hashes_attempted": _int(getattr(stats, "hashes_attempted", 0)),
            "shares_submitted": _int(getattr(stats, "shares_submitted", 0)),
            "stale_jobs": _int(getattr(stats, "stale_jobs", 0)),
            "socket_latency_ms": _num(getattr(c, "last_socket_latency_ms", None)),
            "reconnects": _int(getattr(stats, "reconnects", 0)),
            "connection_errors": _int(getattr(stats, "connection_errors", 0)),
            "keepalive_interval": _num(getattr(c, "keepalive_interval", None)),
        }

    def _pool(self):
        h = self.pool_harness
        if h is None:
            return {
                "running": False,
                "active_pool": None,
                "active_url": None,
                "failover_count": 0,
                "last_error": None,
                "reconnect_initial": None,
                "reconnect_max": None,
                "keepalive_interval": None,
                "pong_timeout": None,
                "tls_sni": True,
            }
        active = getattr(h, "active_pool", None)
        return {
            "running": bool(getattr(getattr(h, "_thread", None), "is_alive", lambda: False)()),
            "active_pool": getattr(active, "name", None),
            "active_url": getattr(active, "url", None),
            "failover_count": _int(getattr(h, "failover_count", 0)),
            "last_error": getattr(h, "last_error", None),
            "reconnect_initial": _num(getattr(h, "reconnect_initial", None)),
            "reconnect_max": _num(getattr(h, "reconnect_max", None)),
            "keepalive_interval": _num(getattr(h, "keepalive_interval", None)),
            "pong_timeout": _num(getattr(h, "pong_timeout", None)),
            "tls_sni": True,
        }

    def snapshot(self):
        with self._lock:
            miner = self._miner()
            workers = self._workers(miner)
            stratum = self._stratum()
            lease = self._lease()
            power = self._power()
            telemetry = {
                "timestamp": time.time(),
                "hashrate_hps": miner["hashrate_hps"],
                "active_worker_threads": miner["active_workers"],
                "accepted_shares": stratum["accepted_shares"],
                "rejected_shares": stratum["rejected_shares"],
                "socket_latency_ms": stratum["socket_latency_ms"],
                "voltage_v": power["voltage_v"],
                "current_a": power["current_a"],
                "wattage_w": power["wattage_w"],
                "power_available": power["available"],
                "active_lease": lease["active"],
                "lease_owner": lease["owner"],
                "lease_generation": lease["generation"],
                "lease_fencing_token": lease["fencing_token"],
                "lease_expires_at": lease["expires_at"],
                "lease_expires_in_seconds": lease["expires_in_seconds"],
                "miner_state": miner["raw_state"],
                "operational_state": miner["state"],
                "stratum_state": stratum["state"],
                "reconnects": stratum["reconnects"],
                "connection_errors": stratum["connection_errors"],
            }
            return ControlPlaneSnapshot(
                time.time(),
                self.node_id,
                miner,
                workers,
                stratum,
                self._pool(),
                lease,
                power,
                telemetry,
            )

    def telemetry(self):
        return self.snapshot().telemetry

    def fleet(self):
        s = self.snapshot()
        return {
            "node_id": self.node_id,
            "execution_policy_authorized": bool(
                getattr(self.fleet_controller, "execution_authorized", False)
            ),
            "nodes": [
                {
                    "node_id": self.node_id,
                    "role": "primary",
                    "status": s.miner["state"],
                    "hashrate_hps": s.miner["hashrate_hps"],
                    "active_worker_threads": s.miner["active_workers"],
                    "thread_limit": s.miner["thread_limit"],
                    "lease_owner": s.lease["owner"],
                    "lease_active": s.lease["active"],
                    "workers": s.workers,
                }
            ],
        }
