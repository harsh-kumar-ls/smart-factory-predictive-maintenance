from datetime import UTC, datetime

import numpy as np
import pytest

from smartfactory.sensors.hardware import (
    ADXL345,
    ADXL345_DEVID,
    DS18B20,
    REG_BW_RATE,
    REG_DATA_FORMAT,
    REG_POWER_CTL,
    HardwareSensor,
)


class FakeBus:
    def __init__(self, devid=ADXL345_DEVID, raw=(0x00, 0x01, 0xFF, 0xFF, 0x00, 0x01)):
        self.devid = devid
        self.raw = list(raw)
        self.writes = {}
        self.closed = False

    def read_byte_data(self, addr, reg):
        return self.devid

    def write_byte_data(self, addr, reg, value):
        self.writes[reg] = value

    def read_i2c_block_data(self, addr, reg, n):
        return self.raw[:n]

    def close(self):
        self.closed = True


def test_adxl345_init_and_decode():
    bus = FakeBus()
    acc = ADXL345(bus=bus, rate_hz=1600, axis="z")
    assert bus.writes == {REG_BW_RATE: 0x0E, REG_DATA_FORMAT: 0x0B, REG_POWER_CTL: 0x08}
    x, y, z = acc.read_g()
    assert x == pytest.approx(256 * 0.0039)
    assert y == pytest.approx(-1 * 0.0039)
    assert z == pytest.approx(256 * 0.0039)  # ~1 g at rest
    burst = acc.read_burst(8, sleep=lambda s: None)
    assert burst.shape == (8,) and np.allclose(burst, 256 * 0.0039)
    acc.close()
    assert bus.closed


def test_adxl345_rejects_bad_device_and_params():
    with pytest.raises(RuntimeError, match="DEVID"):
        ADXL345(bus=FakeBus(devid=0x00))
    with pytest.raises(ValueError):
        ADXL345(bus=FakeBus(), rate_hz=1234)
    with pytest.raises(ValueError):
        ADXL345(bus=FakeBus(), axis="w")


GOOD = "72 01 4b 46 7f ff 0e 10 57 : crc=57 YES\n72 01 4b 46 7f ff 0e 10 57 t=23125\n"


def test_ds18b20_parse():
    assert DS18B20.parse(GOOD) == pytest.approx(23.125)
    assert DS18B20.parse(GOOD.replace("t=23125", "t=-1250")) == pytest.approx(-1.25)
    with pytest.raises(ValueError, match="CRC"):
        DS18B20.parse(GOOD.replace("YES", "NO"))
    with pytest.raises(ValueError, match="85"):
        DS18B20.parse(GOOD.replace("t=23125", "t=85000"))


def test_ds18b20_sysfs_discovery(tmp_path):
    dev = tmp_path / "28-0000075a1b2c"
    dev.mkdir()
    (dev / "w1_slave").write_text(GOOD)
    sensor = DS18B20(base_dir=str(tmp_path))
    assert sensor.read_c() == pytest.approx(23.125)
    with pytest.raises(RuntimeError, match="no DS18B20"):
        DS18B20(base_dir=str(tmp_path / "missing"))


def test_hardware_sensor_window(tmp_path):
    (tmp_path / "w1_slave").write_text(GOOD)
    sleeps = []
    sensor = HardwareSensor(
        "M1",
        ADXL345(bus=FakeBus(), rate_hz=3200),
        DS18B20(device_path=tmp_path / "w1_slave"),
        samples_per_window=64,
        window_interval_s=300,
        temperature_interval_s=60,
        sleep=sleeps.append,
        clock=lambda: datetime(2025, 1, 1, tzinfo=UTC),
    )
    w = sensor.read_window()
    assert w.temperature_c.shape == (5,)
    assert sleeps.count(60) == 4
    assert w.vibration_g.shape == (64,)
    assert w.sample_rate_hz == 3200
    sensor.close()
