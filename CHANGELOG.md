# Changelog

## v0.11.0-RC2 — 2026-08-30

### Security and edge hardening
- Replaced static path traversal checks with canonical `Path.resolve()` containment validation.
- Removed wildcard CORS and introduced trusted-origin allowlisting with local-loopback defaults.
- Added browser Origin validation before WebSocket upgrades.
- Switched operator endpoint and HMAC secret persistence from `localStorage` to `sessionStorage`.

### CI and deployment
- Added explicit Ruff E/F/W policy targeting Python 3.10+.
- CI now covers Python 3.10–3.14 on Ubuntu and macOS, including compileall, Ruff lint, Ruff format and pytest.
- GitHub Pages now deploys `docs/` with explicit Pages permissions and `cancel-in-progress: false`.
- Added `docs/.nojekyll` and removed the divergent `web/` frontend.

### QC1 and release hygiene
- Removed undefined `collect_thermal`/`collect_power` references from `qc1_runner.py`; the runner now uses `run_one()` with `ThermalCollector` and `MeterDaemon`.
- Added RC2 security regression coverage.
- Added MIT license and strengthened cache/environment ignore rules.

## v0.11.0-RC1 — 2026-08-30

### Added
- GitHub Pages-ready zero-dependency static Web Control Plane under `docs/`.
- Dynamic HTTP/WebSocket endpoint configuration with responsive desktop/mobile dashboard.
- Browser WebCrypto HMAC-SHA256 request-envelope signing for operator controls.
- Optional client-side localStorage persistence for endpoint and operator credentials.
- GitHub Actions CI matrix for Python 3.10-3.14 on Ubuntu and macOS.
- Automated GitHub Pages deployment workflow.
- v0.11.0-RC1 qualification tests covering version normalization, static bundle integrity, security defaults, CLI flags, environment contracts and archive hygiene.

### Security
- `EXECUTION_POLICY_AUTHORIZED` remains fail-closed by default.
- Static dashboard does not grant execution authority and cannot bypass server-side authorization.
- Operator credentials are not persisted unless the operator explicitly enables the dashboard's local persistence option.

# SYJ-Mining-Platform 0.10.0

## General Availability

### Release hardening
- Normalized runtime and release metadata to `0.10.0`.
- Promoted the v0.10.0-RC2 control-plane integration to General Availability.
- Added `OPERATOR_GUIDE.md` covering standalone/embedded operation, HMAC authentication, WebSocket telemetry, and Android/Termux RandomX deployment.
- Added GA qualification coverage for version consistency and MiningEngine/WebAPI/ControlPlaneAdapter integration contracts.
- Preserved fail-closed execution authorization by default.
- Preserved real telemetry semantics, lease fencing, HMAC controls and deterministic thread lifecycle guarantees.

### Qualification baseline
- 174/174 RC2 tests passed on the target Termux/Android environment.
- GA packaging requires clean compilation and a cache-free canonical archive.

# SYJ-Mining-Platform 0.10.0-RC2

## Full End-to-End Control-Plane & Backend Integration

### Added
- Authoritative `ControlPlaneAdapter` connecting the web plane to live engine, Stratum, lease and power subsystems.
- Real per-worker hashrate accounting sourced from MiningEngine work counters.
- REST/WebSocket telemetry synchronization over the same state bus.
- HMAC-authenticated start, stop, throttle and lease-handoff controls routed through `FleetController`.
- Optional bearer-token authentication for deployments that choose it.
- Authoritative lease fencing token and expiry telemetry where the lease authority exposes it.
- Hardware `PowerCollector` integration with explicit unavailable values and no synthetic production watts.
- Deterministic web connection teardown and RC2 end-to-end qualification tests.

### Preserved
- Existing v0.10.0-RC1 test suite and fail-closed execution policy.
- Single-active-lease and fencing invariants.
- Zero Node/npm runtime dependency.

# SYJ-Mining-Platform 0.10.0-RC1

## Production Web Control Plane & Real-Time Telemetry Dashboard

### Added
- Decoupled dependency-free browser control plane with responsive operator dashboard.
- Interactive fleet, pool, lease, audit and executive views.
- Browser WebSocket telemetry stream with automatic reconnect and bounded history.
- HMAC-SHA256 operator control surface with session-only credential storage.
- Explicit fail-closed policy endpoint and safe worker-throttle / lease-handoff controls.
- HTTP OPTIONS handling for control-plane clients and strict static-path containment.

### Preserved
- v0.9.0-RC1 baseline and all 140 regression tests.
- Fail-closed `EXECUTION_POLICY_AUTHORIZED = False` default.
- Single-active-lease/fencing invariants.
- Zero Node/npm runtime dependency.

# SYJ-Mining-Platform 0.9.0-RC1

## Production Observability, Live Pool Hardening & Fleet Management

### Added
- Lightweight Prometheus/JSON telemetry exporter and HTTP metrics server.
- Hashrate, active workers, accepted/rejected shares, socket latency, power, and lease telemetry.
- Deterministic metrics-server shutdown with no owned background thread left running.
- Multi-pool Stratum failover harness with priority ordering and exponential reconnect backoff.
- TLS SNI hostname validation and explicit keepalive pong timeout enforcement.
- HMAC-SHA256 authenticated JSON-RPC fleet control protocol.
- Safe worker throttling and authority-mediated lease handoff.

### Preserved
- v0.8.0 GA regression suite (119 tests).
- Fail-closed `EXECUTION_POLICY_AUTHORIZED = False` default.
- Single-active-lease/fencing invariants.
- RandomX ARM64 safe default (`SYJ_RANDOMX_FLAGS=0`).
