"""Runtime configuration from environment variables (and an optional ``.env``).

All variables use the ``SF_`` prefix, except the Azure connection string which uses
the conventional ``IOTHUB_DEVICE_CONNECTION_STRING`` name. Secrets are ``SecretStr``
so they never appear in logs or reprs.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from smartfactory.mqtt import MqttConnectionSettings


class MqttSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SF_MQTT_", env_file=".env", extra="ignore")

    host: str = "localhost"
    port: int = 1883
    username: str | None = None
    password: SecretStr | None = None
    tls: bool = False
    ca_certs: str | None = None
    keepalive: int = 30

    def connection(self, client_id: str) -> MqttConnectionSettings:
        return MqttConnectionSettings(
            host=self.host,
            port=self.port,
            client_id=client_id,
            username=self.username,
            password=self.password.get_secret_value() if self.password else None,
            tls=self.tls,
            ca_certs=self.ca_certs,
            keepalive=self.keepalive,
        )


class EdgeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SF_", env_file=".env", extra="ignore")

    site: str = "iitj-lab"
    device_id: str = "pi-m1"
    machine_id: str = "M1"
    sensor_mode: Literal["simulated", "hardware"] = "simulated"
    buffer_path: str = "data/edge-buffer.sqlite"
    buffer_max_messages: int = Field(50_000, ge=1)
    # Simulation
    sim_seed: int = 0
    sim_machine_index: int = Field(0, ge=0)
    sim_pace_s: float = Field(0.5, ge=0, description="wall-clock seconds per simulated window")
    sim_healthy_days: float | None = None
    sim_degradation_days: float | None = None
    # Hardware
    i2c_bus: int = 1
    adxl345_rate_hz: int = 3200
    adxl345_axis: Literal["x", "y", "z"] = "z"
    samples_per_window: int = 1024
    window_interval_s: float = 600.0
    temperature_interval_s: float = 60.0


class BridgeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SF_BRIDGE_", env_file=".env", extra="ignore")

    client_id: str = "sf-bridge"
    subscription: str = "factory/+/+/telemetry"
    sink_path: str = "data/bridge/telemetry.jsonl"
    dead_letter_path: str = "data/bridge/dead-letter.jsonl"
    mode: Literal["auto", "offline", "azure"] = "auto"
    iothub_connection_string: SecretStr | None = Field(
        None,
        validation_alias=AliasChoices(
            "IOTHUB_DEVICE_CONNECTION_STRING", "SF_BRIDGE_IOTHUB_CONNECTION_STRING"
        ),
    )

    @field_validator("iothub_connection_string", mode="before")
    @classmethod
    def _blank_is_unset(cls, v: object) -> object:
        # `.env.example` and docker-compose (`${VAR:-}`) supply an empty string;
        # treat blank as "not configured" so auto mode stays offline.
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @property
    def use_azure(self) -> bool:
        if self.mode == "offline":
            return False
        if self.mode == "azure" and not self.iothub_connection_string:
            raise ValueError("mode=azure requires IOTHUB_DEVICE_CONNECTION_STRING")
        return self.iothub_connection_string is not None
