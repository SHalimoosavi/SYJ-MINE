# SYJ-Mining-Platform v0.11.0-RC2

**Production Deployment · GitHub Release Packaging · Static Web Control Plane**

SYJ-Mining-Platform is a high-performance, self-hosted RandomX mining platform with an explicit execution gate, real subsystem telemetry, lease/fencing authority, dual-node supervision, Stratum pool connectivity, and an operator Web Control Plane.

> **Security invariant:** `EXECUTION_POLICY_AUTHORIZED` is `False` by default. The web UI, health endpoint and telemetry endpoint never imply mining authority. Live mutation remains server-side authenticated and policy-gated.

## Executive overview

The v0.11.0-RC2 milestone preserves the cryptographically frozen v0.10.0 GA baseline and adds the production operator surface needed for deployment:

- Native RandomX execution on PC and Android/Termux.
- Primary/secondary supervision with lease generation and fencing tokens.
- Real telemetry from engine, Stratum, power and lease subsystems.
- Fail-closed execution authorization.
- HMAC-SHA256 operator controls with optional bearer support.
- Zero-dependency GitHub Pages dashboard in `docs/`.
- Responsive desktop/mobile dashboard with live HTTP and WebSocket state.
- CI across Python 3.10–3.14 on Ubuntu and macOS.
- Automated GitHub Pages deployment.

## Architecture

### Node → Control Plane → WebSocket state bus

```mermaid
flowchart LR
    E[MiningEngine] --> A[ControlPlaneAdapter]
    S[Stratum Client] --> A
    L[Lease/Fencing Authority] --> A
    P[Power Collector] --> A
    A --> W[WebAPI]
    W --> H[HTTP Read API]
    W --> WS[WebSocket State Bus]
    H --> D[Static Dashboard]
    WS --> D
    D --> O[Operator Browser]
```

The adapter is the authoritative read model. The dashboard consumes real state; it does not fabricate mining metrics.

### Dual-node primary/secondary failover

```mermaid
sequenceDiagram
    participant P as Primary
    participant L as Lease Authority
    participant S as Secondary
    participant O as Operator
    P->>L: acquire lease(owner,generation)
    L-->>P: generation + fencing token
    P->>S: signed heartbeat/state
    S->>L: observe lease
    P--xL: heartbeat expires / lease lost
    S->>L: acquire next generation
    L-->>S: new generation + fencing token
    O->>S: HMAC handoff/control
    S->>S: validate auth + policy + lease + fence
    S-->>O: accepted/rejected result
```

A stale node cannot safely mutate the mining plane after losing its lease because the generation/fencing authority is checked at the execution boundary.

### Fail-closed execution gate

```mermaid
flowchart TD
    R[Operator Request] --> A{Authentication valid?}
    A -- No --> X[403 / audit AUTH_REJECTED]
    A -- Yes --> P{Execution policy authorized?}
    P -- No --> Y[403 / audit EXECUTION_POLICY_VIOLATION]
    P -- Yes --> L{Lease owner + fencing valid?}
    L -- No --> Z[Reject / audit]
    L -- Yes --> E[MiningEngine / FleetController]
    E --> T[Real telemetry + audit]
```

## Repository layout

```text
SYJ-Mining-Platform-v0.11.0-RC2/
├── docs/                       # zero-dependency GitHub Pages client
├── .github/workflows/
│   ├── ci.yml                  # Python 3.10–3.14, Ubuntu/macOS
│   └── pages.yml               # deploy docs/ to GitHub Pages
├── tests/                      # inherited regression suite + RC2 qualification
├── miner_engine.py             # mining execution engine
├── randomx_backend.py          # native RandomX binding
├── randomx_worker.py           # job/nonce/target worker
├── stratum_client.py           # Stratum v1 connectivity
├── fleet_protocol.py            # authenticated fleet controls
├── lease_manager.py             # lease/fencing authority
├── control_plane_adapter.py    # authoritative subsystem state adapter
├── web_api.py                  # HTTP API facade
├── web_server.py               # dependency-free HTTP/WebSocket server
├── syj_miner.py                # CLI entrypoint
└── OPERATOR_GUIDE.md
```

## Installation

### Android / Termux

```bash
pkg update
pkg install python clang cmake make git
git clone https://github.com/SHalimoosavi/SYJ-MINE.git
cd SYJ-MINE
python -m pip install -r requirements.txt
```

For a native RandomX shared library built for ARM64/Termux, export:

```bash
export SYJ_RANDOMX_LIBRARY=$PREFIX/lib/librandomx.so
export SYJ_RANDOMX_FLAGS=0
```

`SYJ_RANDOMX_FLAGS=0` is the documented ARM64 SoftAES-safe configuration. Do not substitute an x86 CPU feature flag set on Android ARM64.

### Ubuntu / Debian Linux

```bash
sudo apt update
sudo apt install -y python3 python3-pip build-essential cmake git
python3 -m pip install -r requirements.txt
```

Use a compatible native `librandomx` build and point `SYJ_RANDOMX_LIBRARY` to it.

### Windows

PowerShell:

```powershell
git clone https://github.com/SHalimoosavi/SYJ-MINE.git
cd SYJ-MINE
py -m pip install -r requirements.txt
py -m syj_miner status
```

For native RandomX builds, install CMake plus MSVC Build Tools or MinGW-w64, build a compatible shared library, then set `SYJ_RANDOMX_LIBRARY`.

### macOS / Apple Silicon

```bash
brew install python cmake git
python3 -m pip install -r requirements.txt
python3 -m syj_miner status
```

Use a compatible native ARM64 RandomX shared library.

## Quick start

### Standalone status

```bash
python -m syj_miner status
```

### Read-only web control plane

```bash
python -m syj_miner --web --web-port 8081
```

Open the static dashboard from GitHub Pages and enter the node endpoint.

### Authorized live mode

Authorization is explicit and does not automatically start mining:

```bash
python -m syj_miner --web --web-port 8081 --authorize-mining
```

Live mining still requires valid pool/wallet configuration, native RandomX, operator authentication and lease authority.

## Configuration reference

| Variable | Meaning | Default / example |
|---|---|---|
| `SYJ_RANDOMX_LIBRARY` | Native RandomX shared library | empty |
| `SYJ_RANDOMX_FLAGS` | Native backend flags | platform dependent; Android ARM64 `0` |
| `SYJ_AUTH_SECRET` | Operator HMAC secret override | unset |
| `SYJ_WEB_HOST` | Web bind address | `127.0.0.1` |
| `SYJ_WEB_PORT` | Web bind port | `8080` |
| `pool_url` | Stratum pool URL | empty |
| `wallet_address` | Pool wallet | empty |
| `worker_name` | Stratum worker name | `syj` |
| `psk_secret` | HMAC/operator secret | empty |
| `execution_policy_authorized` | Explicit mining execution gate | `false` |
| `pc_threads` | PC worker limit | `4` |
| `termux_threads` | Termux worker limit | `2` |
| `randomx_full_dataset` | RandomX dataset mode | `true` |
| `lease_authority_host` | Lease authority host | `127.0.0.1` |
| `lease_authority_port` | Lease authority port | `8770` |
| `fleet_host` | Fleet protocol host | `127.0.0.1` |
| `fleet_port` | Fleet protocol port | `8767` |

## Web Control Plane

The static client in `docs/` is deliberately dependency-free. It supports:

- HTTP endpoint selection.
- WebSocket endpoint selection.
- Live health, telemetry, fleet and policy views.
- Responsive desktop and mobile layouts.
- Browser WebCrypto HMAC-SHA256 signing for control envelopes.
- Optional sessionStorage persistence for endpoint and secret.

The node remains authoritative. The static client cannot enable execution when the server reports `fail_closed=true`.

### WebSocket

```text
ws://127.0.0.1:8081/ws
```

The server sends a versioned hello frame and telemetry frames shaped as:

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

## GitHub Pages deployment

1. Push the repository to `SHalimoosavi/SYJ-MINE`.
2. In GitHub, enable Pages using **GitHub Actions** as the source.
3. Push to `main`.
4. `.github/workflows/pages.yml` uploads `docs/` and deploys it.
5. Open the resulting Pages URL and configure the node endpoint.

For a remote node, use HTTPS/WSS or a trusted reverse proxy. Do not expose an unauthenticated mining control port to the public internet.

## Qualification

The v0.10.0 GA baseline retained 181 tests. v0.11.0-RC2 adds qualification coverage for version normalization, static bundle integrity, fail-closed defaults, CI/Pages configuration, environment contracts and archive hygiene.

Run locally:

```bash
python -m compileall -q .
python -m pytest -q
```

CI additionally runs Ruff on Python 3.10–3.14 across Ubuntu and macOS.

## Release hygiene

The canonical RC2 archive root is:

```text
SYJ-Mining-Platform-v0.11.0-RC2/
```

The release archive contains no `__pycache__`, `.pytest_cache`, `*.pyc`, `.env`, or build cache directories.

## Git workflow

```bash
git clone https://github.com/SHalimoosavi/SYJ-MINE.git
cd SYJ-MINE
git checkout -b release/v0.11.0-RC2
unzip /path/to/SYJ-Mining-Platform-v0.11.0-RC2.zip
cp -a SYJ-Mining-Platform-v0.11.0-RC2/. .
rm -rf SYJ-Mining-Platform-v0.11.0-RC2
python -m compileall -q .
pytest -q
git add .
git commit -m "release: v0.11.0-RC2"
git push -u origin release/v0.11.0-RC2
git tag -a v0.11.0-rc2 -m "SYJ-Mining-Platform v0.11.0-RC2"
git push origin v0.11.0-rc2
```
