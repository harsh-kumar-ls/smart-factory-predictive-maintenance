"""Sensor sources: physics-flavoured simulator and Raspberry Pi hardware drivers."""

from smartfactory.sensors.base import SensorSource, SensorWindow
from smartfactory.sensors.simulator import (
    MACHINE_PRESETS,
    BearingRunToFailureSimulator,
    SimulatedSensor,
    SimulationConfig,
    preset_config,
)

__all__ = [
    "MACHINE_PRESETS",
    "BearingRunToFailureSimulator",
    "SensorSource",
    "SensorWindow",
    "SimulatedSensor",
    "SimulationConfig",
    "preset_config",
]
