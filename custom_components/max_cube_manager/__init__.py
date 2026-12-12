"""MAX! Cube Manager Home Assistant integration."""

from __future__ import annotations

import logging
import time
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import slugify

from .api import MaxCubeApi, MaxCubeApiError
from .const import (
    CONNECTION_MODE_PERSISTENT,
    CONNECTION_MODES,
    CUBE_DISCOVERY_RETRY_INTERVAL,
    DOMAIN,
    MAINTENANCE_DASHBOARD_URL,
    PLATFORMS,
    UPDATE_INTERVAL,
)
from .discovery import CubeDiscoveryError, discover_cube
from .maintenance import MissingThermostatTracker
from .naming import thermostat_names

_LOGGER = logging.getLogger(__name__)


class MaxCubeCoordinator(DataUpdateCoordinator[dict]):
    """Fetch thermostat states from the MAX! Cube Manager app."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: MaxCubeApi,
        serial: str,
        config_entry_id: str,
        maintenance_store: Store,
        maintenance_devices: list[dict[str, Any]] | None = None,
    ) -> None:
        self.api = api
        self.serial = serial
        self.config_entry_id = config_entry_id
        self._maintenance_store = maintenance_store
        self.cube_device_id: str | None = None
        self._last_cube_discovery_attempt: float | None = None
        self._missing_thermostats = MissingThermostatTracker(maintenance_devices)
        super().__init__(
            hass,
            logger=_LOGGER,
            name="MAX! Cube Manager",
            update_interval=UPDATE_INTERVAL,
        )

    async def _async_update_data(self) -> dict:
        try:
            state = await self.api.async_get_state()
        except MaxCubeApiError as exc:
            if exc.auto_discover_cube:
                state = await self._async_discover_cube()
                if state is not None:
                    state = self._validate_cube_state(state)
                    await self.async_track_missing_thermostats(state)
                    return state
            raise UpdateFailed(str(exc)) from exc
        state = self._validate_cube_state(state)
        await self.async_track_missing_thermostats(state)
        return state

    def _validate_cube_state(self, state: dict[str, Any]) -> dict[str, Any]:
        if state["cube"].get("serial") != self.serial:
            raise UpdateFailed("The configured app is now connected to a different MAX! Cube")
        connection_mode = state.get("connection_mode", CONNECTION_MODE_PERSISTENT)
        if not isinstance(connection_mode, str) or connection_mode not in CONNECTION_MODES:
            raise UpdateFailed("The app returned an invalid Cube connection mode")
        state["connection_mode"] = connection_mode
        if self.data is not None and state.get("ha_devices") != self._current_ha_devices(state):
            self.hass.async_create_task(self.async_sync_device_ids(state))
        sync_names = state.get("sync_thermostat_names", False)
        _LOGGER.debug(
            "Received sync_thermostat_names=%r from MAX! Cube Manager app",
            sync_names,
        )
        if sync_names:
            self.sync_thermostat_names(state)
        return state

    @property
    def maintenance_devices(self) -> list[dict[str, str]]:
        return sorted(
            self._missing_thermostats.devices.values(),
            key=lambda device: device["address"],
        )

    def _registered_thermostats(self) -> dict[str, str]:
        prefix = f"{self.serial}_"
        device_registry = dr.async_get(self.hass)
        registered: dict[str, str] = {}

        for entity in er.async_get(self.hass).entities.values():
            if (
                entity.domain != "climate"
                or entity.platform != DOMAIN
                or entity.config_entry_id != self.config_entry_id
                or not entity.unique_id.startswith(prefix)
            ):
                continue

            address = entity.unique_id[len(prefix):].upper()
            if len(address) != 6 or any(
                character not in "0123456789ABCDEF" for character in address
            ):
                continue

            device = device_registry.async_get_device_by_identifier(
                (DOMAIN, f"{self.serial}_{address}"),
                self.config_entry_id,
            )
            device_name = (
                (device.name_by_user or device.name) if device is not None else None
            )
            registered[address] = (
                device_name
                or entity.name
                or getattr(entity, "original_name", None)
                or address
            )

        return registered

    async def async_track_missing_thermostats(self, state: dict[str, Any]) -> None:
        available_addresses = {
            device["address"].upper()
            for device in state.get("thermostats", [])
            if isinstance(device, dict)
            and device.get("type_code") in {1, 2, 3}
            and isinstance(device.get("address"), str)
        }
        newly_missing, recovered = self._missing_thermostats.update(
            self._registered_thermostats(),
            available_addresses,
        )

        if newly_missing or recovered:
            try:
                await self._maintenance_store.async_save(self.maintenance_devices)
            except (HomeAssistantError, OSError):
                _LOGGER.exception("Could not save the MAX! thermostat maintenance list")

        for device in newly_missing:
            await self._async_create_maintenance_notification(device)
        for address in recovered:
            await self._async_dismiss_maintenance_notification(address)

    def _maintenance_notification_id(self, address: str) -> str:
        return f"{DOMAIN}_missing_{self.serial}_{address}"

    async def _async_create_maintenance_notification(
        self,
        device: dict[str, str],
    ) -> None:
        address = device["address"]
        message = (
            f"{device['name']} ({address}) has been absent from three consecutive "
            "successful MAX! Cube state refreshes. Check its batteries, radio link, "
            "and pairing.\n\n"
            f"[Open the maintenance dashboard]({MAINTENANCE_DASHBOARD_URL})"
        )
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "MAX! thermostat requires maintenance",
                    "message": message,
                    "notification_id": self._maintenance_notification_id(address),
                },
                blocking=True,
            )
        except HomeAssistantError:
            _LOGGER.exception(
                "Could not create maintenance notification for thermostat %s",
                address,
            )

    async def _async_dismiss_maintenance_notification(self, address: str) -> None:
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "dismiss",
                {"notification_id": self._maintenance_notification_id(address)},
                blocking=True,
            )
        except HomeAssistantError:
            _LOGGER.exception(
                "Could not dismiss maintenance notification for thermostat %s",
                address,
            )

    async def _async_discover_cube(self) -> dict[str, Any] | None:
        now = time.monotonic()
        if (
            self._last_cube_discovery_attempt is not None
            and now - self._last_cube_discovery_attempt
            < CUBE_DISCOVERY_RETRY_INTERVAL.total_seconds()
        ):
            return None
        self._last_cube_discovery_attempt = now

        try:
            host = await self.hass.async_add_executor_job(
                partial(discover_cube, expected_serial=self.serial)
            )
        except (CubeDiscoveryError, OSError) as exc:
            _LOGGER.warning("Home Assistant could not discover the MAX! Cube: %s", exc)
            return None

        try:
            await self.api.async_set_cube_host(host)
        except MaxCubeApiError as exc:
            _LOGGER.warning("Could not update the app with discovered Cube address: %s", exc)
            return None

        try:
            state = await self.api.async_get_state()
        except MaxCubeApiError as exc:
            _LOGGER.warning("Could not read Cube state after discovery: %s", exc)
            return None

        _LOGGER.info("Updated MAX! Cube address in the app to %s", host)
        return state

    def sync_thermostat_names(self, state: dict[str, Any] | None = None) -> None:
        """Force Home Assistant names to follow Cube thermostat and room names."""
        data = state if state is not None else (self.data or {})
        rooms = {
            room["id"]: str(room.get("name") or "")
            for room in data.get("rooms", [])
            if isinstance(room, dict) and isinstance(room.get("id"), int)
        }
        device_registry = dr.async_get(self.hass)
        entity_registry = er.async_get(self.hass)

        for device in data.get("thermostats", []):
            if not isinstance(device, dict):
                continue
            address = device.get("address")
            if not isinstance(address, str):
                continue
            device_name, entity_name = thermostat_names(device, rooms)
            ha_device = device_registry.async_get_device_by_identifier(
                (DOMAIN, f"{self.serial}_{address}"),
                self.config_entry_id,
            )
            _LOGGER.debug(
                "Thermostat %s name sync: Cube device name=%r, room name=%r, "
                "desired entity name=%r",
                address,
                device.get("name"),
                rooms.get(device.get("room_id")),
                entity_name,
            )
            if ha_device is not None and (
                ha_device.name != device_name or ha_device.name_by_user is not None
            ):
                _LOGGER.debug(
                    "Thermostat %s device registry has name=%r and user name=%r; "
                    "updating device name to %r",
                    address,
                    ha_device.name,
                    ha_device.name_by_user,
                    device_name,
                )
                device_registry.async_update_device(
                    ha_device.id,
                    name=device_name,
                    name_by_user=None,
                )
                _LOGGER.info(
                    "Updated Home Assistant device name for MAX! Cube thermostat %s to %s",
                    address,
                    device_name,
                )

            entity_id = entity_registry.async_get_entity_id(
                "climate",
                DOMAIN,
                f"{self.serial}_{address}",
            )
            if entity_id is not None:
                entity = entity_registry.async_get(entity_id)
                if entity is not None:
                    new_entity_id = f"climate.{slugify(entity_name)}"
                    entity_at_target = entity_registry.async_get(new_entity_id)
                    if (
                        entity_at_target is not None
                        and entity_at_target.unique_id != entity.unique_id
                    ):
                        new_entity_id = f"{new_entity_id}_{slugify(address)}"
                    entity_at_target = entity_registry.async_get(new_entity_id)
                    if (
                        entity_at_target is not None
                        and entity_at_target.unique_id != entity.unique_id
                    ):
                        new_entity_id = (
                            f"{new_entity_id}_{slugify(entity.unique_id)}"
                        )
                    _LOGGER.debug(
                        "Thermostat %s entity registry has id=%s and name=%r; "
                        "desired id=%s and name=%r",
                        address,
                        entity_id,
                        entity.name,
                        new_entity_id,
                        entity_name,
                    )
                    if entity.name != entity_name or entity_id != new_entity_id:
                        entity_registry.async_update_entity(
                            entity_id,
                            name=entity_name,
                            new_entity_id=new_entity_id,
                        )
                        if entity_id != new_entity_id:
                            _LOGGER.info(
                                "Renamed climate entity ID %s to %s from MAX! Cube names",
                                entity_id,
                                new_entity_id,
                            )
                        elif entity.name != entity_name:
                            _LOGGER.info(
                                "Updated Home Assistant climate entity name for thermostat %s to %s",
                                address,
                                entity_name,
                            )
                else:
                    _LOGGER.debug(
                        "Entity registry returned no climate entity for thermostat %s "
                        "and ID %s",
                        address,
                        entity_id,
                    )
            else:
                _LOGGER.debug(
                    "No registered climate entity found yet for thermostat %s",
                    address,
                )

    def _current_ha_devices(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        data = state if state is not None else (self.data or {})
        registry = dr.async_get(self.hass)
        cube_device = registry.async_get_device_by_identifier(
            (DOMAIN, self.serial),
            self.config_entry_id,
        )
        thermostats: dict[str, str] = {}
        for device in data.get("thermostats", []):
            if not isinstance(device, dict):
                continue
            address = device.get("address")
            if not isinstance(address, str):
                continue
            ha_device = registry.async_get_device_by_identifier(
                (DOMAIN, f"{self.serial}_{address}"),
                self.config_entry_id,
            )
            if ha_device is not None:
                thermostats[address] = ha_device.id
        return {
            "cube": cube_device.id if cube_device is not None else None,
            "thermostats": thermostats,
        }

    async def async_sync_device_ids(self, state: dict[str, Any] | None = None) -> None:
        devices = self._current_ha_devices(state)
        if devices["cube"] is None and not devices["thermostats"]:
            return
        try:
            await self.api.async_set_ha_devices(devices)
        except MaxCubeApiError as exc:
            self.logger.debug("Could not publish Home Assistant device IDs: %s", exc)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = MaxCubeApi(
        async_get_clientsession(hass),
        entry.data["host"],
        entry.data.get("port", 62910),
    )
    maintenance_store = Store(
        hass,
        1,
        f"{DOMAIN}_{entry.entry_id}_maintenance",
    )
    try:
        maintenance_devices = await maintenance_store.async_load()
    except (HomeAssistantError, OSError):
        _LOGGER.exception("Could not load the MAX! thermostat maintenance list")
        maintenance_devices = None
    if maintenance_devices is not None and not isinstance(maintenance_devices, list):
        _LOGGER.warning("Stored MAX! thermostat maintenance list is invalid")
        maintenance_devices = None

    coordinator = MaxCubeCoordinator(
        hass,
        api,
        entry.data["serial"],
        entry.entry_id,
        maintenance_store,
        maintenance_devices,
    )
    await coordinator.async_config_entry_first_refresh()
    cube_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, coordinator.serial)},
        name=f"MAX! Cube {coordinator.serial}",
        manufacturer="eQ-3",
        model="MAX! Cube LAN Gateway",
        serial_number=coordinator.serial,
    )
    coordinator.cube_device_id = cube_device.id
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await coordinator.async_sync_device_ids()
    if coordinator.data.get("sync_thermostat_names"):
        _LOGGER.info("MAX! Cube thermostat name synchronization is enabled")
        coordinator.sync_thermostat_names()
    else:
        _LOGGER.info(
            "MAX! Cube thermostat name synchronization is disabled; "
            "enable it in the app configuration to replace Home Assistant names and entity IDs"
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    hass.data[DOMAIN].pop(entry.entry_id)
    return True
