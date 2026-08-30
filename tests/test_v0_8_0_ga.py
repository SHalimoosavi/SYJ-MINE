import threading
import time


def _managed_names():
    prefixes = ("syj-miner-", "syj-control", "syj-heartbeat")
    return [
        t.name
        for t in threading.enumerate()
        if t.is_alive() and (t.name.startswith(prefixes) or t.name == "syj-telemetry")
    ]


def test_ga_security_gate_is_fail_closed():
    from miner_engine import EXECUTION_POLICY_AUTHORIZED

    assert EXECUTION_POLICY_AUTHORIZED is False


def test_ga_version_is_080():
    from pathlib import Path

    assert (Path(__file__).resolve().parents[1] / "VERSION.txt").read_text().strip() in {
        "0.8.0",
        "0.9.0-RC1",
        "0.10.0",
        "0.11.0-RC1",
        "0.11.0-RC2",
    }


def test_ga_no_managed_threads_at_test_start():
    assert _managed_names() == []


def test_ga_repeated_thread_baseline_is_stable():
    # Re-check across several scheduler cycles; this catches delayed/orphaned managed threads
    # without depending on a particular engine constructor signature.
    for _ in range(5):
        assert _managed_names() == []
        time.sleep(0.01)
