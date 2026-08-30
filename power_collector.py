from __future__ import annotations
from dataclasses import dataclass
import os, threading, time


@dataclass(frozen=True)
class PowerSample:
    voltage_v: float
    current_a: float
    watts: float
    quality: object
    timestamp: float

    @property
    def local_ingest_timestamp(self):
        return self.timestamp

    def to_dict(self):
        return {
            "voltage_v": self.voltage_v,
            "current_a": self.current_a,
            "watts": self.watts,
            "quality": self.quality,
            "timestamp": self.timestamp,
        }


class BasePowerMeter:
    def start(self):
        raise NotImplementedError

    def sample(self):
        raise NotImplementedError

    def stop(self):
        raise NotImplementedError

    def metrics(self):
        return {"healthy": True, "failure_reason": None, "max_observed_gap_seconds": 0.0}


class ModbusPowerMeter(BasePowerMeter):
    """Optional real Modbus meter. pyserial is imported only when used."""

    def __init__(
        self,
        port,
        baud,
        slave,
        voltage_register,
        current_register,
        power_register,
        scale_voltage=1,
        scale_current=1,
        scale_power=1,
        function=3,
        timeout=0.75,
    ):
        self.port = port
        self.baud = baud
        self.slave = slave
        self.voltage_register = voltage_register
        self.current_register = current_register
        self.power_register = power_register
        self.scale_voltage = scale_voltage
        self.scale_current = scale_current
        self.scale_power = scale_power
        self.function = function
        self.timeout = timeout
        self._client = None

    def start(self):
        try:
            from pymodbus.client import ModbusSerialClient
        except ImportError as e:
            raise RuntimeError("PYMODBUS_REQUIRED_FOR_REAL_POWER_METER") from e
        self._client = ModbusSerialClient(
            port=self.port,
            baudrate=self.baud,
            timeout=self.timeout,
            parity="N",
            stopbits=1,
            bytesize=8,
        )
        if not self._client.connect():
            raise RuntimeError("MODBUS_CONNECT_FAILED")

    def _read(self, register):
        rr = self._client.read_holding_registers(address=register, count=1, slave=self.slave)
        if rr.isError():
            raise RuntimeError(f"MODBUS_READ_FAILED:{register}")
        return rr.registers[0]

    def sample(self):
        if self._client is None:
            raise RuntimeError("METER_NOT_STARTED")
        v = self._read(self.voltage_register) * self.scale_voltage
        i = self._read(self.current_register) * self.scale_current
        w = self._read(self.power_register) * self.scale_power
        return PowerSample(v, i, w, None, time.time())

    def stop(self):
        if self._client:
            self._client.close()
            self._client = None


class MeterDaemon:
    def __init__(self, meter, interval=1.0):
        self.meter = meter
        self.interval = float(interval)
        self.samples = []
        self.failure_reason = None
        self._stop = threading.Event()
        self.thread = None
        self._last = None
        self._max_gap = 0.0

    def _loop(self):
        try:
            while not self._stop.is_set():
                s = self.meter.sample()
                self.samples.append(s)
                if self._last is not None:
                    self._max_gap = max(self._max_gap, s.timestamp - self._last)
                self._last = s.timestamp
                self._stop.wait(self.interval)
        except Exception as e:
            self.failure_reason = f"METER_DAEMON_FAILED:{type(e).__name__}:{e}"

    def start(self):
        self.samples = []
        self.failure_reason = None
        self._last = None
        self._max_gap = 0
        self.meter.start()
        self._stop.clear()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="syj-power-meter")
        self.thread.start()

    def stop(self):
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=max(2, self.interval * 3))
        self.meter.stop()

    def metrics(self):
        return {
            "healthy": self.failure_reason is None,
            "failure_reason": self.failure_reason,
            "max_observed_gap_seconds": self._max_gap,
        }


def integrate_energy_joules(samples):
    samples = list(samples)
    if len(samples) < 2:
        return 0.0
    total = 0.0
    for a, b in zip(samples, samples[1:]):
        if a.timestamp is None or b.timestamp is None:
            continue
        dt = float(b.timestamp) - float(a.timestamp)
        if dt < 0:
            raise ValueError("power sample timestamps must be monotonic")
        total += ((float(a.watts) + float(b.watts)) / 2.0) * dt
    return total


class PowerCollector:
    def __init__(self, source="/sys/class/power_supply/battery"):
        self.source = source

    def read(self):
        def val(name):
            try:
                return float(open(os.path.join(self.source, name)).read().strip())
            except (OSError, ValueError):
                return None

        v, i = val("voltage_now"), val("current_now")
        if v is None or i is None:
            return None
        v /= 1e6
        i /= 1e6
        return PowerSample(v, i, abs(v * i), "android-power_supply", time.time())
