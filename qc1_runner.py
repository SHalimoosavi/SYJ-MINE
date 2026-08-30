#!/usr/bin/env python3
from __future__ import annotations
import argparse
import hashlib
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from power_collector import MeterDaemon, ModbusPowerMeter, integrate_energy_joules

BUILD = "v0.4.22-QC1"
EXPECTED_SHA256 = "7149e7179574a7e64e0c3f819779306f0080c3eaad822b074960b7dcc2473d4d"
EXPECTED_SIZE_BYTES = 1311248
THREADS = 4
INIT = 4
NONCES = 10000
TIMEOUT_SECONDS = 300
THERMAL_INTERVAL = 0.5
THERMAL_MAX_GAP = 1.0
THERMAL_COVERAGE_MIN = 0.95
POWER_INTERVAL = 1.0
POWER_MAX_GAP = 2.0
POWER_COVERAGE_MIN = 0.95
MAX_SOC_C = 65.0
HASHRATE_CV_MAX_PERCENT = 3.0
# SECURITY INVARIANTS — NEVER ENABLE
ECONOMICS_AUTHORIZED = False
EXECUTION_ENABLED = False
CALCULATED_RESULT_RE = re.compile(r"Calculated result:\s*([0-9a-fA-F]{64})", re.I)
PERFORMANCE_RE = re.compile(r"Performance:\s*([0-9]+(?:\.[0-9]+)?)\s+hashes\s+per\s+second", re.I)
CANDIDATE_ARGS = [
    "--mine",
    "--jit",
    "--softAes",
    "--threads",
    "4",
    "--init",
    "4",
    "--nonces",
    "10000",
]


def sha256_file(p):
    h = hashlib.sha256()
    n = 0
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1048576), b""):
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def parse_output(text):
    r = CALCULATED_RESULT_RE.search(text)
    rates = [float(x) for x in PERFORMANCE_RE.findall(text)]
    return {
        "calculated_result": r.group(1).lower() if r else None,
        "hashrates": rates,
        "result_match": bool(r),
        "performance_match_count": len(rates),
    }


def cv_percent(values):
    if len(values) < 2:
        return None
    m = statistics.mean(values)
    return None if m == 0 else statistics.pstdev(values) / m * 100


def load_golden_reference(path):
    try:
        d = json.loads(Path(path).read_text())
    except Exception as e:
        raise RuntimeError(f"GOLDEN_REFERENCE_INVALID_JSON:{e}")
    result = d.get("calculated_result")
    if not isinstance(result, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", result):
        raise RuntimeError("GOLDEN_REFERENCE_MISSING_EXPLICIT_64_BYTE_RESULT")
    if d.get("candidate_arguments") != CANDIDATE_ARGS:
        raise RuntimeError("GOLDEN_REFERENCE_ARGUMENTS_MISMATCH")
    return result.lower()


def build_meter_from_environment():
    required = [
        "SYJ_QC1_METER_PORT",
        "SYJ_QC1_METER_BAUD",
        "SYJ_QC1_METER_SLAVE",
        "SYJ_QC1_VOLTAGE_REGISTER",
        "SYJ_QC1_CURRENT_REGISTER",
        "SYJ_QC1_POWER_REGISTER",
    ]
    missing = [x for x in required if not os.getenv(x)]
    if missing:
        raise RuntimeError("REAL_POWER_ENDPOINT_UNCONFIGURED:" + ",".join(missing))
    return ModbusPowerMeter(
        port=os.environ["SYJ_QC1_METER_PORT"],
        baud=int(os.environ["SYJ_QC1_METER_BAUD"]),
        slave=int(os.environ["SYJ_QC1_METER_SLAVE"]),
        voltage_register=int(os.environ["SYJ_QC1_VOLTAGE_REGISTER"]),
        current_register=int(os.environ["SYJ_QC1_CURRENT_REGISTER"]),
        power_register=int(os.environ["SYJ_QC1_POWER_REGISTER"]),
        scale_voltage=float(os.getenv("SYJ_QC1_VOLTAGE_SCALE", "1")),
        scale_current=float(os.getenv("SYJ_QC1_CURRENT_SCALE", "1")),
        scale_power=float(os.getenv("SYJ_QC1_POWER_SCALE", "1")),
        function=int(os.getenv("SYJ_QC1_MODBUS_FUNCTION", "3")),
        timeout=float(os.getenv("SYJ_QC1_METER_TIMEOUT", ".75")),
    )


def thermal_sample():
    vals = {}
    for p in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            raw = int(p.read_text().strip())
            vals[p.parent.name] = raw / 1000 if raw > 1000 else float(raw)
        except Exception:
            pass
    return {"timestamp": time.time(), "mono": time.monotonic(), "thermals_c": vals}


class ThermalCollector:
    def __init__(self, interval=THERMAL_INTERVAL):
        import threading

        self.interval = float(interval)
        self.stop_event = threading.Event()
        self.thread = None
        self.samples = []
        self.failure_reason = None

    def _loop(self):
        try:
            tick = time.monotonic()
            while not self.stop_event.is_set():
                self.samples.append(thermal_sample())
                tick += self.interval
                self.stop_event.wait(max(0, tick - time.monotonic()))
        except Exception as e:
            self.failure_reason = f"THERMAL_COLLECTOR_FAILED:{type(e).__name__}:{e}"

    def start(self):
        import threading

        self.samples = []
        self.failure_reason = None
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="syj-qc1-thermal")
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=max(2, self.interval * 3))
        return list(self.samples)


def evaluate_thermal(samples, t_start, t_end):
    w = [s for s in samples if t_start <= s["timestamp"] <= t_end]
    expected = max(1, math.ceil((t_end - t_start) / THERMAL_INTERVAL))
    gaps = [b["timestamp"] - a["timestamp"] for a, b in zip(w, w[1:])]
    maxgap = max(gaps, default=float("inf"))
    temps = [x for s in w for x in s["thermals_c"].values()]
    maxt = max(temps) if temps else None
    coverage = len(w) / expected
    return {
        "pass": len(w) >= 2
        and coverage >= THERMAL_COVERAGE_MIN
        and maxgap <= THERMAL_MAX_GAP
        and (maxt is None or maxt < MAX_SOC_C),
        "samples": len(w),
        "expected_samples": expected,
        "coverage_ratio": coverage,
        "max_gap_seconds": maxgap,
        "max_soc_temp_c": maxt,
        "samples_data": w,
    }


def evaluate_power(samples, t_start, t_end, daemon_metrics):
    w = [s for s in samples if t_start <= s.local_ingest_timestamp <= t_end]
    expected = max(1, math.ceil((t_end - t_start) / POWER_INTERVAL))
    coverage = len(w) / expected
    gaps = [b.local_ingest_timestamp - a.local_ingest_timestamp for a, b in zip(w, w[1:])]
    maxgap = max(gaps, default=float("inf"))
    r = dict(daemon_metrics)
    r.update(
        {
            "samples_data": [s.to_dict() for s in w],
            "samples_count_in_window": len(w),
            "expected_samples": expected,
            "coverage_ratio": coverage,
            "max_gap_seconds_in_window": maxgap,
        }
    )
    if len(w) < 2:
        r.update(
            {
                "pass": False,
                "reason": "REAL_POWER_EVIDENCE_UNAVAILABLE",
                "integrated_energy_j": None,
                "average_power_w": None,
            }
        )
        return r
    if not daemon_metrics.get("healthy", False) or maxgap > POWER_MAX_GAP:
        r.update(
            {
                "pass": False,
                "reason": daemon_metrics.get("failure_reason") or "POWER_ACQUISITION_GAP_EXCEEDED",
                "integrated_energy_j": None,
                "average_power_w": None,
            }
        )
        return r
    if coverage < POWER_COVERAGE_MIN:
        r.update(
            {
                "pass": False,
                "reason": "POWER_COVERAGE_BELOW_95_PERCENT",
                "integrated_energy_j": None,
                "average_power_w": None,
            }
        )
        return r
    try:
        energy = integrate_energy_joules(w)
    except ValueError as e:
        r.update(
            {"pass": False, "reason": str(e), "integrated_energy_j": None, "average_power_w": None}
        )
        return r
    elapsed = w[-1].local_ingest_timestamp - w[0].local_ingest_timestamp
    avg = energy / elapsed if elapsed > 0 else None
    r.update(
        {
            "pass": avg is not None,
            "reason": None if avg is not None else "POWER_TIMELINE_NON_MONOTONIC",
            "integrated_energy_j": energy,
            "average_power_w": avg,
        }
    )
    return r


def run_benchmark(binary, run_index, log_path, t_start):
    pre_sha, pre_size = sha256_file(binary)
    if (pre_sha, pre_size) != (EXPECTED_SHA256, EXPECTED_SIZE_BYTES):
        raise RuntimeError("PRE_RUN_ARTIFACT_INTEGRITY_FAILURE")
    wall = time.time()
    timed = False
    rc = None
    output = ""
    try:
        p = subprocess.run(
            [str(binary), *CANDIDATE_ARGS],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
        rc = p.returncode
        output = p.stdout or ""
    except subprocess.TimeoutExpired as e:
        timed = True
        output = e.stdout or ""
        output = output.decode(errors="replace") if isinstance(output, bytes) else output
    t_end = time.time()
    post_sha, post_size = sha256_file(binary)
    log_path.write_text(output)
    parsed = parse_output(output)
    return {
        "run": run_index,
        "command": [str(binary), *CANDIDATE_ARGS],
        "benchmark_process_wall_start": wall,
        "benchmark_process_wall_end": t_end,
        "duration_seconds": t_end - wall,
        "timeout_seconds": TIMEOUT_SECONDS,
        "timed_out": timed,
        "return_code": rc,
        "artifact_pre": {"sha256": pre_sha, "size_bytes": pre_size},
        "artifact_post": {"sha256": post_sha, "size_bytes": post_size},
        "artifact_untouched": (
            pre_sha == post_sha == EXPECTED_SHA256 and pre_size == post_size == EXPECTED_SIZE_BYTES
        ),
        **parsed,
        "output_log": str(log_path),
    }


def run_one(binary, run_index, out, golden):
    meter = build_meter_from_environment()
    daemon = MeterDaemon(meter, interval=POWER_INTERVAL)
    thermal = ThermalCollector()
    daemon.start()
    thermal.start()
    t_start = time.time()
    try:
        run = run_benchmark(binary, run_index, out / f"run_{run_index}.log", t_start)
    finally:
        t_end = time.time()
        daemon.stop()
        thermal.stop()
    run["measurement_window"] = {
        "t_start": t_start,
        "t_end": t_end,
        "duration_seconds": t_end - t_start,
    }
    run["power"] = evaluate_power(daemon.samples, t_start, t_end, daemon.metrics())
    run["thermal"] = evaluate_thermal(thermal.samples, t_start, t_end)
    if not run["power"]["pass"]:
        raise RuntimeError("REAL_POWER_EVIDENCE_FAILED:" + str(run["power"].get("reason")))
    if not run["thermal"]["pass"]:
        raise RuntimeError("THERMAL_EVIDENCE_FAILED")
    if not run["artifact_untouched"]:
        raise RuntimeError("ARTIFACT_MUTATED_DURING_RUN")
    if run["timed_out"] or run["return_code"] != 0:
        raise RuntimeError("BENCHMARK_EXECUTION_FAILED")
    if not run["result_match"]:
        raise RuntimeError("CALCULATED_RESULT_NOT_FOUND")
    if not run["hashrates"]:
        raise RuntimeError("PERFORMANCE_NOT_FOUND")
    if run["calculated_result"] != golden:
        raise RuntimeError("GOLDEN_REFERENCE_MISMATCH")
    return run


def atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("artifact", type=Path)
    ap.add_argument("--golden-reference", type=Path, required=True)
    ap.add_argument("--output-dir", type=Path, default=Path("qc1_evidence_v0.4.22"))
    ap.add_argument("--campaign-seconds", type=float, default=30.0)
    a = ap.parse_args()
    artifact = a.artifact.resolve()
    golden_path = a.golden_reference.resolve()
    out = a.output_dir.resolve()
    manifest_path = out / "qc1_manifest_v0.4.22.json"
    manifest = {
        "build": BUILD,
        "measurement_gate": "REJECTED",
        "preflight_pass": False,
        "security": {"economics_authorized": False, "execution_enabled": False},
        "artifact": {
            "path": str(artifact),
            "expected_sha256": EXPECTED_SHA256,
            "expected_size_bytes": EXPECTED_SIZE_BYTES,
        },
        "campaign": {
            "runs_required": 3,
            "candidate_arguments": CANDIDATE_ARGS,
            "timeout_seconds": TIMEOUT_SECONDS,
            "power_max_gap_seconds": POWER_MAX_GAP,
            "power_min_coverage": POWER_COVERAGE_MIN,
            "hashrate_cv_max_percent": HASHRATE_CV_MAX_PERCENT,
        },
        "golden_reference": {"path": str(golden_path), "validated": False},
        "runs": [],
    }
    try:
        if not artifact.is_file():
            raise RuntimeError("ARTIFACT_NOT_FOUND")
        sha, size = sha256_file(artifact)
        if sha != EXPECTED_SHA256:
            raise RuntimeError("INITIAL_ARTIFACT_SHA256_MISMATCH")
        if size != EXPECTED_SIZE_BYTES:
            raise RuntimeError("INITIAL_ARTIFACT_SIZE_MISMATCH")
        if not os.access(artifact, os.X_OK):
            raise RuntimeError("ARTIFACT_NOT_EXECUTABLE")
        golden = load_golden_reference(golden_path)
        manifest["golden_reference"].update(validated=True, calculated_result=golden)
        out.mkdir(parents=True, exist_ok=True)
        rates = []
        for i in range(1, 4):
            run = run_one(artifact, i, out, golden)
            manifest["runs"].append(run)
            rates.extend(run["hashrates"])
        cv = cv_percent(rates)
        if cv is None or cv > HASHRATE_CV_MAX_PERCENT:
            raise RuntimeError("HASHRATE_STABILITY_FAILURE")
        manifest["hashrate_summary"] = {"values_hps": rates, "cv_percent": cv}
        manifest["measurement_gate"] = "QUALIFIED"
        manifest["preflight_pass"] = True
    except Exception as e:
        manifest["failure"] = str(e)
        raise
    finally:
        manifest["security"] = {"economics_authorized": False, "execution_enabled": False}
        atomic_write_json(manifest_path, manifest)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(f"QC1 FAIL-CLOSED: {e}", file=sys.stderr)
        raise SystemExit(2)
