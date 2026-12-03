"""Raspberry Pi hardware drivers (imported lazily so laptops/CI never need them).

* ADXL345 3-axis MEMS accelerometer over I2C (``smbus2``), full-resolution mode
  (3.9 mg/LSB), +-16 g range.
* DS18B20 1-Wire temperature probe through the Linux ``w1-gpio`` / ``w1-therm``
  sysfs interface (``/sys/bus/w1/devices/28-*/w1_slave``).

Note on sample rate: I2C at 400 kHz with Python per-sample reads sustains roughly
800-1600 Hz in practice. For the full 3200 Hz ODR use the ADXL345 FIFO in stream
mode or SPI; the driver exposes ``sample_rate_hz`` so features are always computed
with the rate that was actually configured.
"""

from __future__ import annotations

import glob
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from smartfactory.sensors.base import SensorWindow

log = logging.getLogger(__name__)

# ADXL345 registers
ADXL345_ADDRESS = 0x53
REG_DEVID = 0x00
REG_BW_RATE = 0x2C
REG_POWER_CTL = 0x2D
REG_DATA_FORMAT = 0x31
REG_DATAX0 = 0x32
ADXL345_DEVID = 0xE5
FULL_RES_G_PER_LSB = 0.0039
BW_RATE_CODES = {3200: 0x0F, 1600: 0x0E, 800: 0x0D, 400: 0x0C, 200: 0x0B, 100: 0x0A}
_AXIS_OFFSET = {"x": 0, "y": 2, "z": 4}


def _open_smbus(bus: int) -> Any:
    try:
        from smbus2 import SMBus  # lazy: only on the Pi
    except ImportError as exc:  # pragma: no cover - depends on platform
        raise RuntimeError(
            "smbus2 is required for the ADXL345 driver: pip install 'smartfactory-pdm[pi]'"
        ) from exc
    return SMBus(bus)


class ADXL345:
    """Minimal ADXL345 I2C driver. ``bus`` may be injected for testing."""

    def __init__(
        self,
        bus: Any | None = None,
        bus_number: int = 1,
        address: int = ADXL345_ADDRESS,
        rate_hz: int = 3200,
        axis: str = "z",
    ) -> None:
        if rate_hz not in BW_RATE_CODES:
            raise ValueError(f"rate_hz must be one of {sorted(BW_RATE_CODES)}")
        if axis not in _AXIS_OFFSET:
            raise ValueError("axis must be 'x', 'y' or 'z'")
        self.bus = bus if bus is not None else _open_smbus(bus_number)
        self.address = address
        self.rate_hz = rate_hz
        self.axis = axis
        devid = self.bus.read_byte_data(address, REG_DEVID)
        if devid != ADXL345_DEVID:
            raise RuntimeError(f"unexpected ADXL345 DEVID 0x{devid:02X} at 0x{address:02X}")
        self.bus.write_byte_data(address, REG_BW_RATE, BW_RATE_CODES[rate_hz])
        self.bus.write_byte_data(address, REG_DATA_FORMAT, 0x0B)  # FULL_RES, +-16 g
        self.bus.write_byte_data(address, REG_POWER_CTL, 0x08)  # measure mode

    @staticmethod
    def decode(raw: list[int] | bytes) -> tuple[float, float, float]:
        """Convert 6 little-endian bytes (X0,X1,Y0,Y1,Z0,Z1) into g."""
        vals = []
        for i in range(0, 6, 2):
            v = raw[i] | (raw[i + 1] << 8)
            if v & 0x8000:
                v -= 0x10000
            vals.append(v * FULL_RES_G_PER_LSB)
        return vals[0], vals[1], vals[2]

    def read_g(self) -> tuple[float, float, float]:
        return self.decode(self.bus.read_i2c_block_data(self.address, REG_DATAX0, 6))

    def read_burst(self, n: int, sleep: Callable[[float], None] = time.sleep) -> np.ndarray:
        """Read ``n`` samples on the configured axis, software-paced at ``rate_hz``."""
        off = _AXIS_OFFSET[self.axis] // 2
        out = np.empty(n)
        period = 1.0 / self.rate_hz
        for i in range(n):
            out[i] = self.read_g()[off]
            if period > 0.0005:
                sleep(period)
        return out

    def close(self) -> None:
        close = getattr(self.bus, "close", None)
        if close:
            close()


class DS18B20:
    """DS18B20 via Linux 1-Wire sysfs. ``device_path`` overrides auto-discovery."""

    def __init__(
        self, device_path: str | Path | None = None, base_dir: str = "/sys/bus/w1/devices"
    ) -> None:
        if device_path is None:
            matches = sorted(glob.glob(f"{base_dir}/28-*/w1_slave"))
            if not matches:
                raise RuntimeError(
                    "no DS18B20 found; enable 1-Wire (dtoverlay=w1-gpio) and check wiring"
                )
            device_path = matches[0]
        self.path = Path(device_path)

    @staticmethod
    def parse(text: str) -> float:
        lines = text.strip().splitlines()
        if len(lines) < 2 or not lines[0].strip().endswith("YES"):
            raise ValueError("DS18B20 CRC check failed")
        _, sep, value = lines[1].partition("t=")
        if not sep:
            raise ValueError("DS18B20 reading has no t= field")
        celsius = int(value) / 1000.0
        if celsius == 85.0:  # power-on reset value: conversion did not complete
            raise ValueError("DS18B20 returned power-on reset value (85 C)")
        return celsius

    def read_c(self, retries: int = 3) -> float:
        last: Exception | None = None
        for _ in range(retries):
            try:
                return self.parse(self.path.read_text())
            except (OSError, ValueError) as exc:
                last = exc
                time.sleep(0.2)
        raise RuntimeError(f"DS18B20 read failed: {last}")


class HardwareSensor:
    """Pi sensor head: temperature every ``temperature_interval_s`` and a vibration
    burst at the end of every ``window_interval_s``. Blocks for one interval."""

    def __init__(
        self,
        machine_id: str,
        accelerometer: ADXL345,
        thermometer: DS18B20,
        samples_per_window: int = 1024,
        window_interval_s: float = 600.0,
        temperature_interval_s: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.machine_id = machine_id
        self.acc = accelerometer
        self.therm = thermometer
        self.samples_per_window = samples_per_window
        self.window_interval_s = window_interval_s
        self.temperature_interval_s = temperature_interval_s
        self._sleep = sleep
        self._clock = clock

    def read_window(self) -> SensorWindow:
        n_temp = max(1, round(self.window_interval_s / self.temperature_interval_s))
        temps = []
        for i in range(n_temp):
            temps.append(self.therm.read_c())
            if i < n_temp - 1:
                self._sleep(self.temperature_interval_s)
        vib = self.acc.read_burst(self.samples_per_window, sleep=self._sleep)
        return SensorWindow(
            timestamp=self._clock(),
            vibration_g=vib,
            sample_rate_hz=float(self.acc.rate_hz),
            temperature_c=np.asarray(temps),
            temperature_interval_s=self.temperature_interval_s,
        )

    def close(self) -> None:
        self.acc.close()
