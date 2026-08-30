from power_provider import SoftwarePowerProvider
from miner_engine import MiningEngine

def test_power_telemetry_ingest():
    e = MiningEngine(
        mode="termux",
        power_provider=SoftwarePowerProvider(),
        telemetry_interval=.05
    )
    assert e.start()
    s = e.snapshot()
    assert s.last_power_w is not None and len(e.power_history) > 0
    e.stop()
    assert e.active_workers == 0
