<div align="center">

# SYJ-MINE

**Secure, self-hosted infrastructure for controlled, observable, and reproducible RandomX mining operations.**

`v0.11.0-RC2` · Frozen baseline commit `54fb611d8b6aaad438d7bb4bdf92323e4327339c`

![Version](https://img.shields.io/badge/version-0.11.0--RC2-blue)
![Python](https://img.shields.io/badge/python-3.10%E2%80%933.14-blue)
![Platforms](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20%7C%20Android%2FTermux-informational)
![CI](https://img.shields.io/badge/CI-Ubuntu%20%2B%20macOS-lightgrey)
![Execution Policy](https://img.shields.io/badge/execution__policy__authorized-false%20by%20default-critical)

</div>

---

SYJ-MINE is not "start a miner and point it at a pool." It is an operator-facing mining platform: a mining engine with an explicit, fail-closed authorization gate; real subsystem telemetry instead of display fiction; a lease/fencing authority for safe primary/secondary failover; authenticated remote control; and a dependency-free web control plane for watching and operating a node.

The project targets people who need to *know what a miner is actually doing* and *control it safely* — not just watch a number go up.

---

## Table of contents

- [Why SYJ-MINE exists](#why-syj-mine-exists)
- [Problem → solution](#problem--solution)
- [Key capabilities](#key-capabilities)
- [Architecture](#architecture)
- [Mining engine](#mining-engine)
- [Stratum](#stratum)
- [RandomX](#randomx)
- [Control plane & security](#control-plane--security)
- [Telemetry](#telemetry)
- [Operator dashboard](#operator-dashboard)
- [Installation](#installation)
- [Configuration reference](#configuration-reference)
- [Quick start](#quick-start)
- [Operations checklist](#operations-checklist)
- [GitHub Pages deployment](#github-pages-deployment)
- [Qualification](#qualification)
- [Release hygiene](#release-hygiene)
- [Repository layout](#repository-layout)
- [Git workflow](#git-workflow)
- [Development status](#development-status)
- [Contributing](#contributing)
- [Attribution](#attribution)

---

## Why SYJ-MINE exists

Running a RandomX miner in isolation is a solved problem. Running one you can *trust, observe, and safely hand control between nodes* is not — and that's the gap this project addresses.

In practice, self-hosted mining setups accumulate the same operational problems:

- **No authority boundary.** A miner that starts hashing the moment it's launched has no separation between "the process is running" and "this process is authorized to mine."
- **No real telemetry.** Dashboards that show plausible-looking numbers instead of subsystem-reported state make it impossible to tell a healthy node from a stalled one.
- **No safe multi-node story.** Running a primary and a standby node without a lease/fencing mechanism risks two nodes mutating mining state at once after a failover.
- **No control-plane security model.** Exposing miner control over the network without authentication, replay protection, and an audit trail turns an operational convenience into an attack surface.
- **No reproducible qualification.** Without CI across platforms and a defined baseline, "it works on my machine" is the only guarantee you get.

SYJ-MINE's design philosophy is to treat mining execution as something that must be *explicitly authorized, continuously observed, and safely arbitrated* — rather than something that just happens when a script runs.

## Problem → solution

| Problem | Traditional approach | SYJ-MINE approach |
|---|---|---|
| Miner starts hashing on launch | Implicit "run = mine" | `execution_policy_authorized` is `false` by default; live mining requires explicit `--authorize-mining` plus a valid policy, lease, and authentication |
| Dashboard shows fabricated/estimated numbers | Client-side guesswork | Dashboard consumes real state from the `ControlPlaneAdapter`; it does not fabricate mining metrics |
| Two nodes can both try to mine after failover | No arbitration | Lease/fencing authority issues a generation + fencing token; a stale node cannot mutate the mining plane after losing its lease |
| Remote control endpoints are open or unauthenticated | Ad hoc or no auth | HMAC-SHA256-signed operator controls, with optional bearer support, checked at the execution boundary |
| Dashboard requires a server-side web framework | Full frontend stack | Zero-dependency GitHub Pages static client in `docs/`, communicating over HTTP + WebSocket |
| No cross-platform confidence | Manual testing | CI across Python 3.10–3.14 on Ubuntu and macOS |

## Key capabilities

- Native RandomX execution on PC and Android/Termux (platform-dependent native library required).
- Primary/secondary supervision with lease generation and fencing tokens.
- Real telemetry sourced from the engine, Stratum client, power collector, and lease subsystems.
- Fail-closed execution authorization (`EXECUTION_POLICY_AUTHORIZED = False` by default).
- HMAC-SHA256 authenticated operator controls, with optional bearer token support.
- Zero-dependency, static GitHub Pages dashboard (`docs/`) — no external frontend framework.
- Responsive desktop/mobile dashboard driven by live HTTP reads and a WebSocket state bus.
- CI across Python 3.10–3.14 on Ubuntu and macOS, plus Ruff linting.
- Automated GitHub Pages deployment via `.github/workflows/pages.yml`.

## Architecture

### System overview — node, control plane, state bus

```mermaid
flowchart LR
    E[MiningEngine] --> A[ControlPlaneAdapter]
    S[Stratum Client] --> A
    L[Lease / Fencing Authority] --> A
    P[Power Collector] --> A
    A --> W[WebAPI]
    W --> H[HTTP Read API]
    W --> WS[WebSocket State Bus]
    H --> D[Static Dashboard]
    WS --> D
    D --> O[Operator Browser]
```

The `ControlPlaneAdapter` is the single authoritative read model for the whole node. Every subsystem — engine, Stratum, lease authority, power — reports into it, and the dashboard only ever displays what the adapter actually holds.

### Startup / shutdown lifecycle

```mermaid
flowchart TD
    Start([Process start]) --> Load[Load config + env]
    Load --> Init[Initialize ControlPlaneAdapter]
    Init --> Bind[Bind Web API — HTTP + WebSocket]
    Bind --> Idle[IDLE — fail-closed]
    Idle -->|--authorize-mining + valid policy| Ready[Execution authorized]
    Idle -->|no authorization| ReadOnly[Read-only monitoring mode]
    Ready --> Run[Mining engine may start]
    Run --> Shutdown[Shutdown signal]
    ReadOnly --> Shutdown
    Shutdown --> Drain[Stop workers, close Stratum, release lease]
    Drain --> End([Process exit])
```

### Development → qualification → release lifecycle

```mermaid
flowchart LR
    Dev[develop/next] --> CI[CI: Python 3.10–3.14 × Ubuntu/macOS + Ruff]
    CI --> Qual[Qualification suite: inherited regression + RC2 checks]
    Qual --> RC[Release candidate: v0.11.0-RC2]
    RC --> Freeze[Frozen baseline commit 54fb611]
    Freeze --> Pages[GitHub Pages deploy]
    Freeze --> Tag[git tag v0.11.0-rc2]
```

### Repository layout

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
├── fleet_protocol.py           # authenticated fleet controls
├── lease_manager.py            # lease/fencing authority
├── control_plane_adapter.py    # authoritative subsystem state adapter
├── web_api.py                  # HTTP API facade
├── web_server.py               # dependency-free HTTP/WebSocket server
├── syj_miner.py                # CLI entrypoint
└── OPERATOR_GUIDE.md
```

> Component roles above are described only to the extent stated in the project's own documentation. Internal implementation details not covered by that documentation are intentionally left undescribed here rather than inferred.

## Mining engine

```mermaid
stateDiagram-v2
    [*] --> STOPPED
    STOPPED --> STARTING: authorized start request
    STARTING --> RUNNING: workers up, Stratum job received
    RUNNING --> RUNNING: job replacement / nonce scanning
    RUNNING --> STOPPING: stop request / lease lost / error
    STOPPING --> STOPPED: workers drained, Stratum closed
    STARTING --> STOPPED: authorization or connection failure
```

Live mining is gated behind `execution_policy_authorized` (`false` by default) **and** requires valid pool/wallet configuration, a working native RandomX backend, operator authentication, and current lease authority. Passing `--authorize-mining` sets the explicit authorization flag — it does not, by itself, start mining.

## Stratum

The `stratum_client.py` module provides Stratum v1 connectivity: connecting to a configured `pool_url`, subscribing, authenticating with `wallet_address` / `worker_name`, receiving jobs, replacing jobs as new work arrives, submitting shares produced by the RandomX worker, and tracking accepted/rejected share counts. Telemetry exposes `stratum_state` (e.g. `DISCONNECTED`) so the dashboard reflects actual connection status rather than an assumed one.

```mermaid
sequenceDiagram
    participant M as MiningEngine
    participant St as Stratum Client
    participant Po as Pool
    M->>St: connect(pool_url)
    St->>Po: subscribe
    Po-->>St: subscription ack
    St->>Po: authorize(wallet_address, worker_name)
    Po-->>St: auth result
    Po-->>St: job
    St-->>M: job available
    M->>St: submit(share)
    St->>Po: submit share
    Po-->>St: accepted / rejected
    St-->>M: accepted_shares / rejected_shares updated
```

Anything beyond what's described above (e.g. specific reconnect backoff behavior) is not documented here to avoid asserting behavior that hasn't been independently verified against the live source in this session.

## RandomX

RandomX execution is native — `randomx_backend.py` is a native RandomX binding, and `randomx_worker.py` handles job/nonce/target scanning. This is **platform-dependent**:

- **Android/Termux (ARM64):** requires a native `librandomx.so` built for the platform, referenced via `SYJ_RANDOMX_LIBRARY`, with `SYJ_RANDOMX_FLAGS=0` as the documented ARM64 SoftAES-safe configuration. An x86 CPU feature flag set must not be substituted on ARM64.
- **Ubuntu/Debian:** requires a compatible native `librandomx` build, referenced via `SYJ_RANDOMX_LIBRARY`.
- **Windows:** requires CMake plus MSVC Build Tools or MinGW-w64 to build a compatible shared library, then `SYJ_RANDOMX_LIBRARY` must point to it.
- **macOS/Apple Silicon:** requires a compatible native ARM64 RandomX shared library.

`randomx_full_dataset` defaults to `true`. Without a correctly built and referenced native library for the target platform, RandomX execution is not available — this project does not claim RandomX mining works out of the box without that native dependency in place.

## Control plane & security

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

**Fail-closed by default.** `EXECUTION_POLICY_AUTHORIZED` is `False` out of the box. A healthy node is not, by itself, an authorized mining node — authorization, authentication, and lease ownership are three separate concerns, and all three are checked independently. The web UI, health endpoint, and telemetry endpoint never imply mining authority — they report state, not intent.

**Authenticated control.** Operator controls (`fleet_protocol.py`) are signed with HMAC-SHA256, with optional bearer token support. The operator secret is set via `SYJ_AUTH_SECRET`, which the application maps to `psk_secret`.

Signed HTTP control requests carry:

```text
Content-Type: application/json
X-SYJ-Request: <JSON signed envelope>
X-SYJ-HMAC: <hex HMAC-SHA256 signature>
```

The signed envelope contains `method`, `params`, `nonce`, `timestamp`, and the JSON-RPC identity fields, and the request body's `params` must match the envelope's `params` exactly. On receipt, the server verifies — in order — the signature, the method, the replay window, execution policy, and fleet/lease authority, before dispatching the call.

Supported control mutations:

```text
POST /api/v1/control/start
POST /api/v1/control/stop
POST /api/v1/control/throttle
POST /api/v1/control/handoff
```

**Lease / fencing authority.** `lease_manager.py` issues a generation number and fencing token to the current lease owner. A primary node that loses its lease (e.g. heartbeat expiry) cannot mutate mining state, because the fencing check happens at the execution boundary — a secondary that acquires the next generation is the one authorized to act.

**Deployment guidance:** for a remote node, use HTTPS/WSS and a trusted network boundary. Do not expose an unauthenticated mining control port to the public internet.

Every request in the diagram above that fails authentication, policy, or lease/fencing checks is rejected and audited — live mutation of mining state is server-side authenticated and policy-gated end to end.

## Telemetry

Telemetry is sourced from real subsystems (`control_plane_adapter.py`) — the dashboard does not synthesize values it hasn't received. The WebSocket state bus (`ws://<host>:<port>/ws`) sends a versioned hello frame followed by telemetry frames:

```json
{"type": "hello", "version": "0.11.0-RC2"}
```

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

Fields such as `hashrate_hps`, `voltage_v`, `current_a`, and `wattage_w` are `null` when the underlying subsystem has no real reading available (e.g. no power collector attached) — the platform reports absence of data rather than substituting a plausible-looking placeholder. Null is meaningful: it means "unavailable," not zero, and it is never fabricated.

## Operator dashboard

The dashboard lives in `docs/` and is the canonical, and only, frontend for this project — there is no separate frontend concept. It is:

- Zero-dependency: no external frontend framework required.
- Configurable at runtime: operators enter the HTTP and WebSocket endpoint for the node they want to observe.
- Read-first: health, telemetry, fleet, and policy views are populated from real backend state over HTTP and WebSocket.
- Signing-capable: browser WebCrypto is used for HMAC-SHA256 signing of control envelopes, with optional `sessionStorage` persistence of endpoint and secret — an explicit operator choice. Never enable persistence on a shared device.
- Responsive: desktop and mobile layouts.
- Non-authoritative: the static client cannot enable execution when the server reports `fail_closed=true` — the node remains the source of truth.

Operators open the deployed Pages URL and enter the HTTP endpoint (e.g. `http://127.0.0.1:8081`), the WebSocket endpoint (e.g. `ws://127.0.0.1:8081/ws`), and the HMAC operator secret. For public deployments, use HTTPS/WSS and a trusted network boundary.

Deployment is via GitHub Pages: `.github/workflows/pages.yml` uploads `docs/` on push to `main` and deploys it automatically.

## Installation

### Requirements

- Python 3.10–3.14 (CI-verified range).
- A native RandomX shared library appropriate to your platform (see [RandomX](#randomx)) for live mining; not required for read-only monitoring.

### Android / Termux

```bash
pkg update
pkg install python clang cmake make git
git clone https://github.com/SHalimoosavi/SYJ-MINE.git
cd SYJ-MINE
python -m pip install -r requirements.txt
```

```bash
export SYJ_RANDOMX_LIBRARY=$PREFIX/lib/librandomx.so
export SYJ_RANDOMX_FLAGS=0
python -m syj_miner --mode termux status
```

`SYJ_RANDOMX_FLAGS=0` is the documented ARM64 SoftAES deployment contract — do not copy x86-specific CPU feature flags into a Termux deployment.

### Ubuntu / Debian Linux

```bash
sudo apt update
sudo apt install -y python3 python3-pip build-essential cmake git
python3 -m pip install -r requirements.txt
```

Use a compatible native `librandomx` build and point `SYJ_RANDOMX_LIBRARY` to it.

### Windows (PowerShell)

```powershell
git clone https://github.com/SHalimoosavi/SYJ-MINE.git
cd SYJ-MINE
py -m pip install -r requirements.txt
py -m syj_miner status
```

Install CMake plus MSVC Build Tools or MinGW-w64 to build a compatible native library, then set `SYJ_RANDOMX_LIBRARY`.

### macOS / Apple Silicon

```bash
brew install python cmake git
python3 -m pip install -r requirements.txt
python3 -m syj_miner status
```

Use a compatible native ARM64 RandomX shared library.

## Configuration reference

| Variable | Meaning | Default / example |
|---|---|---|
| `SYJ_RANDOMX_LIBRARY` | Native RandomX shared library path | empty |
| `SYJ_RANDOMX_FLAGS` | Native backend flags | platform dependent; Android ARM64 `0` |
| `SYJ_AUTH_SECRET` | Operator HMAC secret override | unset |
| `SYJ_WEB_HOST` | Web bind address | `127.0.0.1` |
| `SYJ_WEB_PORT` | Web bind port | `8080` |
| `pool_url` | Stratum pool URL | empty |
| `wallet_address` | Pool wallet | empty |
| `worker_name` | Stratum worker name | `syj` |
| `psk_secret` | HMAC / operator secret | empty |
| `execution_policy_authorized` | Explicit mining execution gate | `false` |
| `pc_threads` | PC worker limit | `4` |
| `termux_threads` | Termux worker limit | `2` |
| `randomx_full_dataset` | RandomX dataset mode | `true` |
| `lease_authority_host` | Lease authority host | `127.0.0.1` |
| `lease_authority_port` | Lease authority port | `8770` |
| `fleet_host` | Fleet protocol host | `127.0.0.1` |
| `fleet_port` | Fleet protocol port | `8767` |

## Quick start

**Standalone status check**

```bash
python -m syj_miner status
```

**Read-only web control plane** (monitoring only — mining not authorized)

```bash
python -m syj_miner --web --web-port 8081
```

Then open the dashboard (deployed via GitHub Pages, or served locally from `docs/`) and enter the node's HTTP/WebSocket endpoint.

**Authorized live mode**

```bash
python -m syj_miner --web --web-port 8081 --authorize-mining
```

This sets the explicit authorization flag only. Live mining additionally requires valid pool/wallet configuration, a working native RandomX backend, operator authentication, and lease authority.

## Operations checklist

Before enabling live mining on a node, the operator guide recommends:

1. Verify the release archive's SHA-256.
2. Run `python -m compileall -q .`.
3. Run the full pytest suite.
4. Confirm `GET /api/v1/control/policy` reports the expected execution state.
5. Confirm telemetry is real and that unavailable measurements remain `null` rather than substituted.
6. Confirm lease ownership and fencing are correct.
7. Confirm pool/TLS settings.
8. Perform an authenticated control test on a non-production node first.

Never expose a mining control endpoint without an authenticated network boundary.

## GitHub Pages deployment

1. Push the repository to `SHalimoosavi/SYJ-MINE`.
2. In GitHub, enable Pages using **GitHub Actions** as the source.
3. Push to `main`.
4. `.github/workflows/pages.yml` uploads `docs/` and deploys it.
5. Open the resulting Pages URL and configure the node endpoint.

For a remote node, use HTTPS/WSS or a trusted reverse proxy — do not expose an unauthenticated mining control port to the public internet.

## Qualification

The v0.10.0 GA baseline retained 181 tests. `v0.11.0-RC2` adds qualification coverage for version normalization, static bundle integrity, fail-closed defaults, CI/Pages configuration, environment contracts, and archive hygiene.

Run locally:

```bash
python -m compileall -q .
python -m pytest -q
```

CI additionally runs Ruff on Python 3.10–3.14 across Ubuntu and macOS.

## Release hygiene

The canonical RC2 archive root:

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

## Development status

| Area | Status |
|---|---|
| Fail-closed execution gate | Implemented |
| HMAC-SHA256 operator authentication | Implemented |
| Lease/fencing authority (dual-node) | Implemented |
| Native RandomX execution | Implemented — platform-dependent native library required |
| Stratum v1 client | Implemented |
| Static GitHub Pages dashboard | Implemented |
| CI (Python 3.10–3.14, Ubuntu/macOS, Ruff) | Implemented |
| Baseline release | Frozen at `v0.11.0-RC2`, commit `54fb611d8b6aaad438d7bb4bdf92323e4327339c` |

> This table reflects only what is stated in the project's own README and release documentation as provided. It is not a substitute for reading `OPERATOR_GUIDE.md` or the test suite directly.

## Contributing

Development happens on `develop/next`. Changes should pass `python -m compileall -q .`, the pytest suite, and Ruff before being proposed. See `OPERATOR_GUIDE.md` for operational context before changing control-plane, lease, or authentication code.

## Attribution

SYJ-MINE is developed by [SHalimoosavi](https://github.com/SHalimoosavi).

---

<div align="center">
<sub>Frozen baseline: <code>v0.11.0-RC2</code> · commit <code>54fb611d8b6aaad438d7bb4bdf92323e4327339c</code></sub>
</div>
