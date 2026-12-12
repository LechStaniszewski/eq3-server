"""Track thermostats that are repeatedly absent from Cube state."""

from __future__ import annotations

from typing import Any

MISSING_THERMOSTAT_REFRESHES = 3


class MissingThermostatTracker:
    def __init__(
        self,
        devices: list[dict[str, Any]] | None = None,
    ) -> None:
        self._missing_refreshes: dict[str, int] = {}
        self.devices = {
            device["address"].upper(): {
                "address": device["address"].upper(),
                "name": device["name"],
            }
            for device in devices or []
            if isinstance(device, dict)
            and isinstance(device.get("address"), str)
            and isinstance(device.get("name"), str)
        }

    def update(
        self,
        registered_devices: dict[str, str],
        available_addresses: set[str],
    ) -> tuple[list[dict[str, str]], list[str]]:
        newly_missing: list[dict[str, str]] = []
        recovered: list[str] = []
        tracked_devices = dict(registered_devices)
        for address, device in self.devices.items():
            tracked_devices.setdefault(address, device["name"])

        for address, name in tracked_devices.items():
            if address in available_addresses:
                self._missing_refreshes.pop(address, None)
                if self.devices.pop(address, None) is not None:
                    recovered.append(address)
                continue

            refreshes = self._missing_refreshes.get(address, 0) + 1
            self._missing_refreshes[address] = refreshes
            if (
                refreshes >= MISSING_THERMOSTAT_REFRESHES
                and address not in self.devices
            ):
                device = {"address": address, "name": name}
                self.devices[address] = device
                newly_missing.append(device)

        return newly_missing, recovered
