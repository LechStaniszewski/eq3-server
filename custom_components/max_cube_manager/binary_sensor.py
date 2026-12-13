"""Status binary sensors for MAX! Cube thermostats."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MaxCubeCoordinator
from .const import DOMAIN
from .maintenance import thermostat_error_state


def _thermostats(coordinator: MaxCubeCoordinator) -> dict[str, dict[str, Any]]:
    return {
        device["address"]: device
        for device in coordinator.data.get("thermostats", [])
        if isinstance(device, dict)
        and device.get("type_code") in {1, 2, 3}
        and isinstance(device.get("address"), str)
    }


@dataclass(frozen=True, kw_only=True)
class MaxCubeThermostatBinarySensorDescription(BinarySensorEntityDescription):
    """Describe a binary status sensor for a MAX! thermostat."""

    status_key: str
    inverted: bool = False


THERMOSTAT_BINARY_SENSORS: tuple[MaxCubeThermostatBinarySensorDescription, ...] = (
    MaxCubeThermostatBinarySensorDescription(
        key="battery_low",
        translation_key="battery_low",
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        status_key="battery_low",
    ),
    MaxCubeThermostatBinarySensorDescription(
        key="device_error",
        translation_key="device_error",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        status_key="device_error",
    ),
    MaxCubeThermostatBinarySensorDescription(
        key="panel_locked",
        translation_key="panel_locked",
        device_class=BinarySensorDeviceClass.LOCK,
        entity_category=EntityCategory.DIAGNOSTIC,
        status_key="panel_locked",
    ),
    MaxCubeThermostatBinarySensorDescription(
        key="radio_link",
        translation_key="radio_link",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        status_key="link_error",
        inverted=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MaxCubeCoordinator = hass.data[DOMAIN][entry.entry_id]
    known_addresses: set[str] = set()
    registered_thermostats = coordinator.registered_thermostats()

    def add_new_status_sensors() -> None:
        devices = _thermostats(coordinator)
        new_addresses = (set(devices) | set(registered_thermostats)) - known_addresses
        if new_addresses:
            known_addresses.update(new_addresses)
            async_add_entities(
                MaxCubeThermostatBinarySensor(
                    coordinator,
                    address,
                    description,
                    registered_thermostats.get(address),
                )
                for address in sorted(new_addresses)
                for description in THERMOSTAT_BINARY_SENSORS
            )

    add_new_status_sensors()
    entry.async_on_unload(coordinator.async_add_listener(add_new_status_sensors))


class MaxCubeThermostatBinarySensor(
    CoordinatorEntity[MaxCubeCoordinator],
    BinarySensorEntity,
):
    """Represent one binary status flag for a MAX! thermostat."""

    _attr_has_entity_name = True
    entity_description: MaxCubeThermostatBinarySensorDescription

    def __init__(
        self,
        coordinator: MaxCubeCoordinator,
        address: str,
        description: MaxCubeThermostatBinarySensorDescription,
        registered_name: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._address = address
        self.entity_description = description
        self._registered_name = registered_name
        self._attr_unique_id = f"{coordinator.serial}_{address}_{description.key}"

    @property
    def _device(self) -> dict[str, Any] | None:
        return _thermostats(self.coordinator).get(self._address)

    @property
    def available(self) -> bool:
        return super().available and (
            self._device is not None
            or (
                self.entity_description.status_key == "device_error"
                and thermostat_error_state(
                    None,
                    self._address,
                    self.coordinator.maintenance_devices,
                )
                is True
            )
        )

    @property
    def device_info(self) -> DeviceInfo:
        device = self._device or {}
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self.coordinator.serial}_{self._address}")},
            name=(
                device.get("name")
                or device.get("serial")
                or self._registered_name
                or self._address
            ),
            manufacturer="eQ-3",
            model=device.get("type"),
            serial_number=device.get("serial"),
            via_device_id=self.coordinator.cube_device_id,
        )

    @property
    def is_on(self) -> bool | None:
        if self.entity_description.status_key == "device_error":
            return thermostat_error_state(
                self._device,
                self._address,
                self.coordinator.maintenance_devices,
            )

        status = (self._device or {}).get("status")
        value = status.get(self.entity_description.status_key) if isinstance(status, dict) else None
        if not isinstance(value, bool):
            return None
        return not value if self.entity_description.inverted else value
