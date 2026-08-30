# SYJ Mining Platform — QC1 v0.4.22

Concurrent measurement and telemetry-bracketing QC1 runner.

Security locks are permanently hardcoded false: `economics_authorized=False`, `execution_enabled=False`. No pool, wallet, background-mining, or stratum logic is included.

Artifact pin: SHA-256 `7149e7179574a7e64e0c3f819779306f0080c3eaad822b074960b7dcc2473d4d`, size 1,311,248 bytes.

Each run starts the physical Modbus meter daemon and 500 ms thermal collector before establishing `t_start`, launches the exact pinned RandomX command, waits for termination (300 s timeout), records `t_end`, then stops collectors. Evidence is restricted to `[t_start,t_end]`. Power coverage must be >=95%, power gaps <=2 s, thermal gaps <=1 s, SoC temperature <65 C, and hashrate CV <=3% across three runs.

Energy is trapezoidal using only `PowerSample.local_ingest_timestamp` and measured watts. Average power is energy divided by the elapsed local-ingest span of the retained samples.

Live QC1 requires a real RS-485/Modbus-RTU endpoint configured with `SYJ_QC1_METER_PORT`, `SYJ_QC1_METER_BAUD`, `SYJ_QC1_METER_SLAVE`, `SYJ_QC1_VOLTAGE_REGISTER`, `SYJ_QC1_CURRENT_REGISTER`, and `SYJ_QC1_POWER_REGISTER`. CSV/replay is never accepted for live QC1.

The golden reference must contain an explicit 64-hex result for exactly `--mine --jit --softAes --threads 4 --init 4 --nonces 10000`; null/placeholder input is rejected.

Validate with:

```bash
python -m py_compile qc1_runner.py power_collector.py tests/test_qc1_v0_4_22.py
pytest -q
```

Campaign:

```bash
python qc1_runner.py /path/to/randomx-benchmark --golden-reference /path/to/golden_reference_v0.4.22.json
```

Manifest: `qc1_evidence_v0.4.22/qc1_manifest_v0.4.22.json`.
