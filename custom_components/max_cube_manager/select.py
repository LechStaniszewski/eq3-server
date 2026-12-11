"""Connection settings for the MAX! Cube Manager."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MaxCubeCoordinator
from .const import CONNECTION_MODE_AD_HOC, CONNECTION_MODE_PERSISTENT, DOMAIN

_CONNECTION_MODES = (CONNECTION_MODE_PERSISTENT, CONNECTION_MODE_AD_HOC)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MaxCubeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([MaxCubeConnectionModeSelect(coordinator)])


class MaxCubeConnectionModeSelect(CoordinatorEntity[MaxCubeCoordinator], SelectEntity):
    """Select whether Cube requests reuse the manager's TCP connection."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    _attr_icon = "mdi:lan-connect"
    _attr_options = list(_CONNECTION_MODES)
    _attr_translation_key = "connection_mode"

    def __init__(self, coordinator: MaxCubeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.serial}_connection_mode"
        self._connection_mode = coordinator.data["connection_mode"]

    @property
    def available(self) -> bool:
        return True

    @property
    def current_option(self) -> str:
        return self._connection_mode

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.serial)},
            name=f"MAX! Cube {self.coordinator.serial}",
            manufacturer="eQ-3",
            model="MAX! Cube LAN Gateway",
            serial_number=self.coordinator.serial,
        )

    def _handle_coordinator_update(self) -> None:
        state = self.coordinator.data
        if isinstance(state, dict):
            mode = state.get("connection_mode")
            if mode in _CONNECTION_MODES:
                self._connection_mode = mode
        super()._handle_coordinator_update()

    async def async_select_option(self, option: str) -> None:
        if option not in _CONNECTION_MODES:
            raise ValueError(f"Unsupported connection mode: {option}")
        await self.coordinator.api.async_set_connection_mode(option)
        self._connection_mode = option
        self.async_write_ha_state()
