from __future__ import annotations

"""Pure telemetry collection/serialization for SYJ-Mining-Platform v0.9.0."""

from dataclasses import asdict, dataclass
import json
import threading
import time
from typing import Any, Mapping


@dataclass(frozen=True)
class TelemetrySnapshot:
    timestamp: float
    hashrate_hps: float | None
    active_worker_threads: int
    accepted_shares: int
    rejected_shares: int
    socket_latency_ms: float | None
    voltage_v: float | None
    current_a: float | None
    wattage_w: float | None
    active_lease: bool
    lease_owner: str | None
    lease_generation: int | None
    lease_fencing_token: int | None
    miner_state: str | None = None
    stratum_state: str | None = None
    reconnects: int = 0
    connection_errors: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    return getattr(obj, name, default) if obj is not None else default


def _number(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _lease_fields(lease: Any) -> tuple[bool, str | None, int | None, int | None]:
    if lease is None:
        return False, None, None, None
    try:
        snap = lease.snapshot()
    except Exception:
        return False, None, None, None
    if not isinstance(snap, (tuple, list)) or not snap:
        return False, None, None, None
    owner = snap[0]
    generation = _int(snap[1], 0) if len(snap) > 1 else None
    fencing = _int(snap[2], 0) if len(snap) > 2 else None
    return owner is not None, owner, generation, fencing


def _power_fields(engine: Any) -> tuple[float | None, float | None, float | None]:
    # Prefer the most recent concrete provider sample because it carries V/I/W.
    provider = _attr(engine, "power_provider")
    sample = None
    sample = _attr(provider, "last_sample")
    history = _attr(provider, "samples")
    if sample is None and history:
        try:
            sample = history[-1]
        except Exception:
            sample = None
    if sample is None:
        history = _attr(engine, "power_history")
        if history:
            try:
                sample = history[-1]
            except Exception:
                sample = None
    if sample is not None:
        return (
            _number(_attr(sample, "voltage_v")),
            _number(_attr(sample, "current_a")),
            _number(_attr(sample, "watts")),
        )
    watts = _number(_attr(engine, "last_power_w"))
    return None, None, watts


class TelemetryExporter:
    """Thread-safe, dependency-free telemetry snapshot/export facade."""

    def __init__(self, engine=None, stratum_client=None, lease=None, node_id: str | None = None):
        self.engine = engine
        self.stratum_client = stratum_client
        self.lease = lease
        self.node_id = node_id
        self._lock = threading.RLock()
        self._last = None

    def snapshot(self) -> TelemetrySnapshot:
        with self._lock:
            engine_snap = None
            if self.engine is not None:
                try:
                    engine_snap = self.engine.snapshot()
                except Exception:
                    engine_snap = None
            stats = _attr(self.stratum_client, "stats")
            active, owner, generation, fencing = _lease_fields(self.lease)
            voltage, current, watts = _power_fields(self.engine)
            snap = TelemetrySnapshot(
                timestamp=time.time(),
                hashrate_hps=_number(_attr(engine_snap, "last_hashrate_hps"))
                if engine_snap
                else _number(_attr(self.engine, "last_hashrate_hps")),
                active_worker_threads=_int(
                    _attr(engine_snap, "active_workers", _attr(self.engine, "active_workers", 0))
                ),
                accepted_shares=_int(_attr(stats, "accepted_shares", 0)),
                rejected_shares=_int(_attr(stats, "rejected_shares", 0)),
                socket_latency_ms=_number(_attr(self.stratum_client, "last_socket_latency_ms")),
                voltage_v=voltage,
                current_a=current,
                wattage_w=watts,
                active_lease=active,
                lease_owner=owner,
                lease_generation=generation,
                lease_fencing_token=fencing,
                miner_state=_attr(engine_snap, "state")
                if engine_snap
                else _attr(self.engine, "state"),
                stratum_state=_attr(self.stratum_client, "state"),
                reconnects=_int(_attr(stats, "reconnects", 0)),
                connection_errors=_int(_attr(stats, "connection_errors", 0)),
            )
            self._last = snap
            return snap

    def json(self, snapshot: TelemetrySnapshot | None = None) -> str:
        return json.dumps(
            (snapshot or self.snapshot()).to_dict(), sort_keys=True, separators=(",", ":")
        )

    def prometheus(self, snapshot: TelemetrySnapshot | None = None) -> str:
        s = snapshot or self.snapshot()
        lines = [
            "# HELP syj_hashrate_hps Current mining hashrate.",
            "# TYPE syj_hashrate_hps gauge",
            f"syj_hashrate_hps {0 if s.hashrate_hps is None else s.hashrate_hps}",
            "# HELP syj_active_worker_threads Active mining worker threads.",
            "# TYPE syj_active_worker_threads gauge",
            f"syj_active_worker_threads {s.active_worker_threads}",
            "# HELP syj_accepted_shares Accepted shares.",
            "# TYPE syj_accepted_shares counter",
            f"syj_accepted_shares {s.accepted_shares}",
            "# HELP syj_rejected_shares Rejected shares.",
            "# TYPE syj_rejected_shares counter",
            f"syj_rejected_shares {s.rejected_shares}",
            "# HELP syj_socket_latency_ms Last observed Stratum socket round-trip latency.",
            "# TYPE syj_socket_latency_ms gauge",
            f"syj_socket_latency_ms {0 if s.socket_latency_ms is None else s.socket_latency_ms}",
            "# HELP syj_voltage_volts Latest measured voltage.",
            "# TYPE syj_voltage_volts gauge",
            f"syj_voltage_volts {0 if s.voltage_v is None else s.voltage_v}",
            "# HELP syj_current_amps Latest measured current.",
            "# TYPE syj_current_amps gauge",
            f"syj_current_amps {0 if s.current_a is None else s.current_a}",
            "# HELP syj_wattage_watts Latest measured power.",
            "# TYPE syj_wattage_watts gauge",
            f"syj_wattage_watts {0 if s.wattage_w is None else s.wattage_w}",
            "# HELP syj_active_lease Whether this node currently owns the active lease.",
            "# TYPE syj_active_lease gauge",
            f"syj_active_lease {1 if s.active_lease else 0}",
            "# HELP syj_reconnects Stratum reconnect count.",
            "# TYPE syj_reconnects counter",
            f"syj_reconnects {s.reconnects}",
            "# HELP syj_connection_errors Stratum connection error count.",
            "# TYPE syj_connection_errors counter",
            f"syj_connection_errors {s.connection_errors}",
        ]
        if s.lease_owner is not None:
            owner = str(s.lease_owner).replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'syj_lease_owner_info{{owner="{owner}"}} 1')
        return "\n".join(lines) + "\n"
