# SYJ Mining Platform v0.5.0-ALPHA

**SYJ Mining Engine & Dual-Node Supervisor**

This release advances from the v0.4.22-QC1 measurement foundation into a lifecycle-managed mining engine and a PC/Termux node-supervision layer.

## Included

- `power_provider.py` — pluggable `PowerProvider` interface and `SoftwarePowerProvider` dynamic wattage model. Software power is explicitly telemetry/emulation and **must not be represented as physical-meter evidence**.
- `miner_engine.py` — lifecycle-managed worker abstraction with `INITIALIZING`, `MINING`, `PAUSED`, `STOPPED`, and `ERROR` states; PC/Termux thread profiles; artifact pinning; in-memory hashrate/thermal/power/uptime fields.
- `node_supervisor.py` — `PRIMARY_ACTIVE`, `FALLBACK_STANDBY`, `FALLBACK_ACTIVE`, `HANDOFF_IN_PROGRESS`; heartbeat server/client; >30 s Termux failover; PC resume handoff protocol.
- `syj_miner.py` — initial CLI entry point.
- `tests/test_v0_5_0_alpha.py` — pytest verification suite.

## Governance

`EXECUTION_POLICY_AUTHORIZED` defaults to `False`. No real pool/wallet execution is enabled by this release. The RandomX artifact remains pinned to:

`7149e7179574a7e64e0c3f819779306f0080c3eaad822b074960b7dcc2473d4d`

size `1,311,248` bytes.

The deterministic QC1 golden result remains:

`aac101905c037428abc2b21e5a5dbf4a520c38a400448c288113b84728bffb54`

## Important Alpha limitation

The supervisor state machine and heartbeat protocol are implemented, but cross-device transport/security and a production pool/Stratum adapter are deliberately not claimed complete. `syj-miner resume` demonstrates the state transition and is the integration point for authenticated PC→Termux IPC. Before production deployment, add authenticated transport, durable state, split-brain prevention, process supervision, and an explicitly authorized pool/wallet adapter.

## Verification

```bash
python -m py_compile power_provider.py miner_engine.py node_supervisor.py syj_miner.py
pytest -q
```

## Software power mode

The software provider is suitable for development and pipeline testing. It does **not** replace electrical measurements for energy-cost claims.
