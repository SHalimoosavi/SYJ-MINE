# SYJ-Mining-Platform v0.11.0-RC2 — Operator Guide

## 1. Security posture

The production default is fail-closed:

```text
EXECUTION_POLICY_AUTHORIZED = False
```

A healthy node is not an authorized mining node. Authorization is separate from authentication and separate from lease ownership.

## 2. Standalone vs embedded launch

Standalone status:

```bash
python -m syj_miner status
```

Read-only embedded Web Control Plane:

```bash
python -m syj_miner --web --web-port 8081
```

Explicitly authorized embedded control plane:

```bash
python -m syj_miner --web --web-port 8081 --authorize-mining
```

`--authorize-mining` only enables the execution graph. It does not automatically start mining.

## 3. HMAC operator authentication

Set the operator secret through configuration or the deployment environment:

```bash
export SYJ_AUTH_SECRET='replace-with-a-high-entropy-secret'
```

The application maps this environment variable to `psk_secret`.

HTTP control requests use:

```text
Content-Type: application/json
X-SYJ-Request: <JSON signed envelope>
X-SYJ-HMAC: <hex HMAC-SHA256 signature>
```

The signed envelope contains `method`, `params`, `nonce`, `timestamp`, and the JSON-RPC identity fields. The request body `params` must match the envelope exactly. The server verifies the signature, method, replay window, execution policy and fleet/lease authority before dispatch.

Supported mutations:

```text
POST /api/v1/control/start
POST /api/v1/control/stop
POST /api/v1/control/throttle
POST /api/v1/control/handoff
```

## 4. Static GitHub Pages client

Open the deployed Pages URL and enter:

- HTTP endpoint, e.g. `http://127.0.0.1:8081`
- WebSocket endpoint, e.g. `ws://127.0.0.1:8081/ws`
- HMAC operator secret

The dashboard can optionally persist those values in browser sessionStorage. This is an explicit operator choice. Never enable persistence on a shared device.

For public deployments, use HTTPS/WSS and a trusted network boundary.

## 5. WebSocket telemetry schema

Hello:

```json
{"type":"hello","version":"0.11.0-RC2"}
```

Telemetry:

```json
{
  "type": "telemetry",
  "data": {
    "timestamp": 0,
    "hashrate_hps": null,
    "active_worker_threads": 0,
    "accepted_shares": 0,
    "rejected_shares": 0,
    "socket_latency_ms": null,
    "voltage_v": null,
    "current_a": null,
    "wattage_w": null,
    "power_available": false,
    "active_lease": false,
    "lease_owner": null,
    "lease_generation": null,
    "lease_fencing_token": null,
    "miner_state": "STOPPED",
    "operational_state": "IDLE",
    "stratum_state": "DISCONNECTED"
  }
}
```

Null values are meaningful: they indicate unavailable measurements, not zero and not fabricated telemetry.

## 6. Android / Termux RandomX

Install:

```bash
pkg update
pkg install python clang cmake make git
```

Build or install a compatible native RandomX library for Android ARM64. Then:

```bash
export SYJ_RANDOMX_LIBRARY=$PREFIX/lib/librandomx.so
export SYJ_RANDOMX_FLAGS=0
python -m syj_miner --mode termux status
```

Use `SYJ_RANDOMX_FLAGS=0` for the ARM64 SoftAES deployment contract. Do not copy x86-specific CPU feature flags into Termux.

## 7. Operations

Before enabling live mining:

1. Verify the release SHA-256.
2. Run `python -m compileall -q .`.
3. Run the full pytest suite.
4. Confirm `/api/v1/control/policy` reports the expected execution state.
5. Confirm telemetry is real and unavailable measurements remain null.
6. Confirm lease ownership/fencing is correct.
7. Confirm pool/TLS settings.
8. Perform an authenticated control test on a non-production node first.

Never expose a mining control endpoint without an authenticated network boundary.
