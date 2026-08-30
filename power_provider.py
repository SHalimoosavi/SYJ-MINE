from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, asdict
import math
import time


@dataclass(frozen=True)
class PowerSample:
    voltage_v: float
    current_a: float
    watts: float
    timestamp: float
    provider: str

    def to_dict(self):
        return asdict(self)


class PowerProvider(ABC):
    @abstractmethod
    def start(self) -> None: ...
    @abstractmethod
    def sample(self) -> PowerSample: ...
    @abstractmethod
    def stop(self) -> None: ...


class SoftwarePowerProvider(PowerProvider):
    """Deterministic emulation only; never represents physical evidence."""

    def __init__(
        self,
        baseline_watts=3.5,
        dynamic_watts=7.5,
        period_seconds=8.0,
        voltage_v=5.0,
        phase=0.0,
        clock=time.monotonic,
    ):
        if baseline_watts <= 0 or dynamic_watts < 0 or period_seconds <= 0 or voltage_v <= 0:
            raise ValueError("invalid software power model")
        self.baseline_watts = float(baseline_watts)
        self.dynamic_watts = float(dynamic_watts)
        self.period_seconds = float(period_seconds)
        self.voltage_v = float(voltage_v)
        self.phase = float(phase)
        self.clock = clock
        self._started = False
        self._t0 = 0.0
        self.start_count = 0
        self.stop_count = 0
        self.sample_count = 0
        self.last_sample = None

    def start(self):
        if not self._started:
            self._started = True
            self._t0 = self.clock()
            self.start_count += 1

    def sample(self):
        if not self._started:
            raise RuntimeError("power provider not started")
        elapsed = self.clock() - self._t0
        load = (math.sin(2 * math.pi * elapsed / self.period_seconds + self.phase) + 1) / 2
        watts = self.baseline_watts + self.dynamic_watts * load
        self.sample_count += 1
        self.last_sample = PowerSample(
            self.voltage_v, watts / self.voltage_v, watts, time.time(), "software"
        )
        return self.last_sample

    def stop(self):
        if self._started:
            self._started = False
            self.stop_count += 1


class ProviderUnavailable(RuntimeError):
    pass
