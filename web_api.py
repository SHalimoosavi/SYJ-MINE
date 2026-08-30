from __future__ import annotations

"""HTTP/WebSocket facade over the authoritative SYJ mining control plane."""

import json
import threading
import time
from typing import Any

from api_auth import APIAuthenticator
from control_plane_adapter import ControlPlaneAdapter
from config import VERSION


class WebAPI:
    READ_ROUTES = {
        "/api/v1/health",
        "/api/v1/telemetry",
        "/api/v1/fleet",
        "/api/v1/pool",
        "/api/v1/lease",
        "/api/v1/audit",
        "/api/v1/control/policy",
    }
    CONTROL_METHODS = {
        "/api/v1/control/start": "miner.start",
        "/api/v1/control/stop": "miner.stop",
        "/api/v1/control/throttle": "worker.throttle",
        "/api/v1/control/handoff": "lease.handoff",
    }

    def __init__(
        self,
        telemetry=None,
        fleet_controller=None,
        pool_harness=None,
        lease=None,
        node_id="pc",
        execution_authorized=False,
        engine=None,
        stratum_client=None,
        power_collector=None,
        adapter=None,
        authenticator=None,
        bearer_token=None,
    ):
        self.node_id = str(node_id)
        self.execution_authorized = bool(execution_authorized)
        self.fleet_controller = fleet_controller
        self.authenticator = authenticator
        self.bearer_token = bearer_token
        self._audit = []
        self._legacy_telemetry = telemetry
        self._lock = threading.RLock()
        if adapter is not None:
            self.adapter = adapter
        else:
            self.adapter = ControlPlaneAdapter(
                engine=engine,
                stratum_client=stratum_client,
                lease=lease,
                power_collector=power_collector,
                pool_harness=pool_harness,
                node_id=self.node_id,
                telemetry=telemetry,
                fleet_controller=fleet_controller,
            )

    def audit(self, event, **fields):
        rec = {"timestamp": time.time(), "event": str(event), **fields}
        with self._lock:
            self._audit.append(rec)
            if len(self._audit) > 1000:
                self._audit = self._audit[-1000:]
        return rec

    def _telemetry(self):
        if self.adapter.engine is None and self._legacy_telemetry is not None:
            return self._legacy_telemetry.snapshot().to_dict()
        return self.adapter.telemetry()

    def _lease(self):
        return self.adapter.snapshot().lease

    def _fleet(self):
        return self.adapter.fleet()

    def _pool(self):
        return self.adapter.snapshot().pool

    def get(self, path):
        if path in ("/api/status",):
            path = "/api/v1/health"
        elif path in ("/api/metrics",):
            path = "/api/v1/telemetry"
        if path == "/api/v1/health":
            return {
                "status": "ok",
                "service": "syj-web-control-plane",
                "version": VERSION,
                "control_plane_version": VERSION,
                "timestamp": time.time(),
            }
        if path == "/api/v1/telemetry":
            return self._telemetry()
        if path == "/api/v1/fleet":
            return self._fleet()
        if path == "/api/v1/pool":
            return self._pool()
        if path == "/api/v1/lease":
            return self._lease()
        if path == "/api/v1/control/policy":
            return {
                "execution_policy_authorized": self.execution_authorized,
                "controls_available": bool(
                    self.fleet_controller is not None and self.execution_authorized
                ),
                "fail_closed": not self.execution_authorized,
                "authentication": "HMAC-SHA256" if self.authenticator else "NOT_CONFIGURED",
            }
        if path == "/api/v1/audit":
            with self._lock:
                return {"events": list(self._audit[-200:])}
        raise KeyError("NOT_FOUND")

    def _verify_envelope(self, envelope, body, expected_method):
        if not isinstance(envelope, dict):
            raise PermissionError("AUTHENTICATION_REQUIRED")
        if envelope.get("params") != body:
            raise PermissionError("HMAC_PARAMS_MISMATCH")
        if envelope.get("method") != expected_method:
            raise PermissionError("HMAC_METHOD_MISMATCH")
        if self.authenticator is None:
            raise PermissionError("CONTROL_AUTHORITY_NOT_CONFIGURED")
        try:
            return self.authenticator.verify(envelope)
        except Exception as exc:
            self.audit("AUTH_REJECTED", method=expected_method, reason=str(exc))
            raise PermissionError("AUTHENTICATION_FAILED") from exc

    def post_control(self, path, body, authenticated=False, envelope=None):
        if path not in self.CONTROL_METHODS:
            raise KeyError("NOT_FOUND")
        method = self.CONTROL_METHODS[path]
        if not authenticated:
            self.audit("AUTH_REJECTED", path=path, method=method, reason="AUTHENTICATION_REQUIRED")
            raise PermissionError("AUTHENTICATION_REQUIRED")
        # Programmatic callers from trusted in-process integrations may pass
        # authenticated=True. Network callers must supply the signed envelope.
        if envelope is not None:
            request = self._verify_envelope(envelope, body or {}, method)
        else:
            # Trusted in-process callers retain the RC1 API contract. Network
            # callers always arrive here with a verified signed envelope.
            if not self.execution_authorized:
                self.audit(
                    "CONTROL_REJECTED",
                    path=path,
                    method=method,
                    reason="EXECUTION_POLICY_VIOLATION",
                )
                raise PermissionError("EXECUTION_POLICY_VIOLATION")
            from fleet_protocol import HMACAuthenticator

            internal = self.authenticator or HMACAuthenticator(b"syj-internal-control-plane")
            request = internal.verify(internal.pack(str(time.time_ns()), method, body or {}))
        if not self.execution_authorized:
            self.audit(
                "CONTROL_REJECTED", path=path, method=method, reason="EXECUTION_POLICY_VIOLATION"
            )
            raise PermissionError("EXECUTION_POLICY_VIOLATION")
        if self.fleet_controller is None:
            self.audit(
                "CONTROL_REJECTED", path=path, method=method, reason="FLEET_CONTROLLER_UNAVAILABLE"
            )
            raise RuntimeError("FLEET_CONTROLLER_UNAVAILABLE")
        try:
            result = self.fleet_controller.dispatch(request)
        except Exception as exc:
            self.audit("CONTROL_REJECTED", path=path, method=method, reason=str(exc))
            raise
        self.audit("CONTROL_EXECUTED", path=path, method=method, result=result.get("result"))
        return result

    def dispatch(self, method, path, body=None, authenticated=False, envelope=None):
        if method == "GET":
            return self.get(path)
        if method == "POST":
            return self.post_control(path, body or {}, authenticated, envelope)
        raise KeyError("METHOD_NOT_ALLOWED")
