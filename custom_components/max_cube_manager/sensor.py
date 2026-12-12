"""Diagnostic sensors for the MAX! Cube gateway device."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MaxCubeCoordinator
from .const import DOMAIN


def _format_timestamp(value: Any) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    return None


def _int_value(mapping: dict[str, Any], key: str) -> int | None:
    value = mapping.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _duty_cycle(data: dict[str, Any]) -> int | None:
    cube = data.get("cube") or {}
    radio = data.get("radio") or {}
    value = _int_value(cube, "duty_cycle")
    return value if value is not None else _int_value(radio, "duty_cycle")


def _free_slots(data: dict[str, Any]) -> int | None:
    cube = data.get("cube") or {}
    radio = data.get("radio") or {}
    value = _int_value(cube, "free_slots")
    return value if value is not None else _int_value(radio, "free_slots")


def _last_command_status(data: dict[str, Any]) -> str | None:
    radio = data.get("radio") or {}
    status = _int_value(radio, "status")
    if status is None:
        return None
    return "accepted" if status == 0 else "rejected"


def _last_command_error(data: dict[str, Any]) -> str | None:
    radio = data.get("radio") or {}
    error = radio.get("last_error")
    if isinstance(error, str) and error:
        return error[:255]
    return None


def _paired_thermostats(data: dict[str, Any]) -> int:
    thermostats = data.get("thermostats")
    return len(thermostats) if isinstance(thermostats, list) else 0


def _thermostats(coordinator: MaxCubeCoordinator) -> dict[str, dict[str, Any]]:
    return {
        device["address"]: device
        for device in coordinator.data.get("thermostats", [])
        if isinstance(device, dict)
        and device.get("type_code") in {1, 2, 3}
        and isinstance(device.get("address"), str)
    }


@dataclass(frozen=True, kw_only=True)
class MaxCubeSensorDescription(SensorEntityDescription):
    """Describe a diagnostic sensor on the MAX! Cube device."""

    value_fn: Callable[[dict[str, Any]], Any]
    attributes_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def _command_status_attributes(data: dict[str, Any]) -> dict[str, Any]:
    radio = data.get("radio") or {}
    attrs: dict[str, Any] = {}
    updated_at = _format_timestamp(radio.get("updated_at"))
    if updated_at is not None:
        attrs["updated_at"] = updated_at
    return attrs


def _command_error_attributes(data: dict[str, Any]) -> dict[str, Any]:
    radio = data.get("radio") or {}
    attrs: dict[str, Any] = {}
    for key in ("last_error", "last_rejection_error"):
        value = radio.get(key)
        if isinstance(value, str) and value:
            attrs[key] = value
    for key in ("last_rejection_at", "updated_at"):
        formatted = _format_timestamp(radio.get(key))
        if formatted is not None:
            attrs[key] = formatted
    return attrs


CUBE_SENSORS: tuple[MaxCubeSensorDescription, ...] = (
    MaxCubeSensorDescription(
        key="duty_cycle",
        name="Duty cycle",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:radio-tower",
        value_fn=_duty_cycle,
    ),
    MaxCubeSensorDescription(
        key="free_slots",
        name="Queue free slots",
        native_unit_of_measurement="slots",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:tray-full",
        value_fn=_free_slots,
    ),
    MaxCubeSensorDescription(
        key="last_command_status",
        name="Last command status",
        device_class=SensorDeviceClass.ENUM,
        options=["accepted", "rejected"],
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:swap-horizontal",
        value_fn=_last_command_status,
        attributes_fn=_command_status_attributes,
    ),
    MaxCubeSensorDescription(
        key="last_command_rejection_error",
        name="Last command rejection error",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:alert-circle-outline",
        value_fn=_last_command_error,
        attributes_fn=_command_error_attributes,
    ),
    MaxCubeSensorDescription(
        key="paired_thermostats",
        name="Paired thermostats",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:thermostat",
        value_fn=_paired_thermostats,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MaxCubeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            *(MaxCubeSensor(coordinator, description) for description in CUBE_SENSORS),
            MaxCubeMaintenanceDevicesSensor(coordinator),
        ]
    )
    known_addresses: set[str] = set()

    def add_new_valve_sensors() -> None:
        devices = _thermostats(coordinator)
        new_addresses = set(devices) - known_addresses
        if new_addresses:
            known_addresses.update(new_addresses)
            async_add_entities(
                entity
                for address in sorted(new_addresses)
                for entity in (
                    MaxCubeValvePositionSensor(coordinator, address),
                    MaxCubeThermostatModeSensor(coordinator, address),
                )
            )

    add_new_valve_sensors()
    entry.async_on_unload(coordinator.async_add_listener(add_new_valve_sensors))


class MaxCubeSensor(CoordinatorEntity[MaxCubeCoordinator], SensorEntity):
    """Diagnostic sensor for the MAX! Cube gateway."""

    _attr_has_entity_name = True
    entity_description: MaxCubeSensorDescription

    def __init__(
        self,
        coordinator: MaxCubeCoordinator,
        description: MaxCubeSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.serial}_{description.key}"

    @property
    def device_info(self) -> DeviceInfo:
        cube = (self.coordinator.data or {}).get("cube") or {}
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.serial)},
            name=f"MAX! Cube {self.coordinator.serial}",
            manufacturer="eQ-3",
            model="MAX! Cube LAN Gateway",
            serial_number=self.coordinator.serial,
            sw_version=cube.get("firmware"),
        )

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data or {})

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.coordinator.data or {})


class MaxCubeValvePositionSensor(CoordinatorEntity[MaxCubeCoordinator], SensorEntity):
    """Report a thermostat's valve position as a percentage sensor."""

    _attr_has_entity_name = True
    _attr_name = "Valve position"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:valve"

    def __init__(self, coordinator: MaxCubeCoordinator, address: str) -> None:
        super().__init__(coordinator)
        self._address = address
        self._attr_unique_id = f"{coordinator.serial}_{address}_valve_position"

    @property
    def _device(self) -> dict[str, Any] | None:
        return _thermostats(self.coordinator).get(self._address)

    @property
    def available(self) -> bool:
        return super().available and self._device is not None

    @property
    def device_info(self) -> DeviceInfo:
        device = self._device or {}
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self.coordinator.serial}_{self._address}")},
            name=device.get("name") or device.get("serial") or self._address,
            manufacturer="eQ-3",
            model=device.get("type"),
            serial_number=device.get("serial"),
            via_device_id=self.coordinator.cube_device_id,
        )

    @property
    def native_value(self) -> float | None:
        value = (self._device or {}).get("status", {}).get("valve_position")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        return None


class MaxCubeThermostatModeSensor(CoordinatorEntity[MaxCubeCoordinator], SensorEntity):
    """Report a thermostat's current operating mode."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["auto", "manual", "vacation", "boost"]
    _attr_translation_key = "thermostat_mode"

    def __init__(self, coordinator: MaxCubeCoordinator, address: str) -> None:
        super().__init__(coordinator)
        self._address = address
        self._attr_unique_id = f"{coordinator.serial}_{address}_mode"

    @property
    def _device(self) -> dict[str, Any] | None:
        return _thermostats(self.coordinator).get(self._address)

    @property
    def available(self) -> bool:
        return super().available and self._device is not None

    @property
    def device_info(self) -> DeviceInfo:
        device = self._device or {}
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self.coordinator.serial}_{self._address}")},
            name=device.get("name") or device.get("serial") or self._address,
            manufacturer="eQ-3",
            model=device.get("type"),
            serial_number=device.get("serial"),
            via_device_id=self.coordinator.cube_device_id,
        )

    @property
    def native_value(self) -> str | None:
        status = (self._device or {}).get("status")
        mode = status.get("mode") if isinstance(status, dict) else None
        return mode if mode in self._attr_options else None


class MaxCubeMaintenanceDevicesSensor(
    CoordinatorEntity[MaxCubeCoordinator],
    SensorEntity,
):
    """List previously registered thermostats requiring maintenance."""

    _attr_has_entity_name = True
    _attr_translation_key = "maintenance_devices"
    _attr_native_unit_of_measurement = "devices"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:tools"

    def __init__(self, coordinator: MaxCubeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.serial}_maintenance_devices"

    @property
    def device_info(self) -> DeviceInfo:
        cube = (self.coordinator.data or {}).get("cube") or {}
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.serial)},
            name=f"MAX! Cube {self.coordinator.serial}",
            manufacturer="eQ-3",
            model="MAX! Cube LAN Gateway",
            serial_number=self.coordinator.serial,
            sw_version=cube.get("firmware"),
        )

    @property
    def native_value(self) -> int:
        return len(self.coordinator.maintenance_devices)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"devices": self.coordinator.maintenance_devices}
