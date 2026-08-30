import json, time, pytest
import qc1_runner
from power_collector import BasePowerMeter, MeterDaemon, PowerSample, integrate_energy_joules


def test_regexes():
    t = "Calculated result: " + "a" * 64 + "\nPerformance: 78.7006 hashes per second"
    assert qc1_runner.CALCULATED_RESULT_RE.search(t).group(1) == "a" * 64
    assert qc1_runner.PERFORMANCE_RE.search(t).group(1) == "78.7006"


def test_golden_placeholder_rejected(tmp_path):
    p = tmp_path / "g.json"
    p.write_text(
        json.dumps({"candidate_arguments": qc1_runner.CANDIDATE_ARGS, "calculated_result": None})
    )
    with pytest.raises(RuntimeError, match="MISSING_EXPLICIT"):
        qc1_runner.load_golden_reference(p)


def test_energy_local_ingest():
    s = [
        PowerSample(230, 1, 100, None, 10),
        PowerSample(230, 1, 200, None, 12),
        PowerSample(230, 1, 300, None, 15),
    ]
    assert integrate_energy_joules(s) == pytest.approx(1050)


def test_window_exclusion():
    t = time.time()
    s = [
        PowerSample(230, 1, 999, None, t - 1),
        PowerSample(230, 1, 100, None, t),
        PowerSample(230, 1, 100, None, t + 1),
        PowerSample(230, 1, 999, None, t + 2),
    ]
    r = qc1_runner.evaluate_power(
        s, t, t + 1, {"healthy": True, "failure_reason": None, "max_observed_gap_seconds": 1}
    )
    assert r["samples_count_in_window"] == 2 and r["integrated_energy_j"] == pytest.approx(100)


def test_concurrent_bracketing(monkeypatch, tmp_path):
    ev = {}

    class FD:
        samples = [
            PowerSample(230, 1, 100, None, time.time()),
            PowerSample(230, 1, 100, None, time.time() + 0.01),
        ]

        def __init__(self, *a, **k):
            pass

        def start(self):
            ev["pstart"] = time.time()

        def stop(self):
            ev["pstop"] = time.time()

        def metrics(self):
            return {"healthy": True, "failure_reason": None, "max_observed_gap_seconds": 0.1}

    class FT:
        def __init__(self):
            self.samples = []

        def start(self):
            ev["tstart"] = time.time()
            self.samples = [
                {"timestamp": time.time(), "mono": time.monotonic(), "thermals_c": {"z": 40}}
            ]

        def stop(self):
            ev["tstop"] = time.time()

    def fake_meter():
        return object()

    def fake_run(*args):
        ev["bstart"] = time.time()
        time.sleep(0.05)
        ev["bend"] = time.time()
        return {
            "run": 1,
            "timed_out": False,
            "return_code": 0,
            "artifact_untouched": True,
            "result_match": True,
            "hashrates": [100.0],
            "calculated_result": "a" * 64,
            "output_log": "x",
        }

    monkeypatch.setattr(qc1_runner, "build_meter_from_environment", fake_meter)
    monkeypatch.setattr(qc1_runner, "MeterDaemon", FD)
    monkeypatch.setattr(qc1_runner, "ThermalCollector", FT)
    monkeypatch.setattr(qc1_runner, "run_benchmark", fake_run)
    with pytest.raises(RuntimeError):
        qc1_runner.run_one(tmp_path / "x", 1, tmp_path, "a" * 64)
    assert ev["pstart"] <= ev["bstart"] <= ev["bend"] <= ev["pstop"]
    assert ev["tstart"] <= ev["bstart"] <= ev["bend"] <= ev["tstop"]


def test_security_locks():
    assert qc1_runner.ECONOMICS_AUTHORIZED is False
    assert qc1_runner.EXECUTION_ENABLED is False


def test_candidate_pin():
    assert qc1_runner.CANDIDATE_ARGS == [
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
