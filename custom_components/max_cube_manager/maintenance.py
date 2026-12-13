"""Track thermostats that are repeatedly unavailable in Cube state."""

from __future__ import annotations

from typing import Any

MISSING_THERMOSTAT_REFRESHES = 3


def thermostat_availability(
    thermostats: list[Any],
) -> tuple[set[str], dict[str, str]]:
    available_addresses: set[str] = set()
    unavailable_reasons: dict[str, str] = {}

    for device in thermostats:
        if (
            not isinstance(device, dict)
            or device.get("type_code") not in {1, 2, 3}
            or not isinstance(device.get("address"), str)
        ):
            continue

        address = device["address"].upper()
        status = device.get("status")
        if isinstance(status, dict) and status.get("link_error") is True:
            unavailable_reasons[address] = "radio link error"
        else:
            available_addresses.add(address)

    return available_addresses, unavailable_reasons


def thermostat_error_state(
    device: dict[str, Any] | None,
    address: str,
    maintenance_devices: list[dict[str, Any]],
) -> bool | None:
    if device is None:
        normalized_address = address.upper()
        if any(
            item["address"].upper() == normalized_address
            for item in maintenance_devices
            if isinstance(item, dict) and isinstance(item.get("address"), str)
        ):
            return True
        return None

    status = device.get("status")
    value = status.get("device_error") if isinstance(status, dict) else None
    return value if isinstance(value, bool) else None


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
                "reason": (
                    device["reason"]
                    if isinstance(device.get("reason"), str)
                    else "not reported by Cube"
                ),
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
        unavailable_reasons: dict[str, str] | None = None,
    ) -> tuple[list[dict[str, str]], list[str]]:
        newly_missing: list[dict[str, str]] = []
        recovered: list[str] = []
        reasons = unavailable_reasons or {}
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
                device = {
                    "address": address,
                    "name": name,
                    "reason": reasons.get(address, "not reported by Cube"),
                }
                self.devices[address] = device
                newly_missing.append(device)

        return newly_missing, recovered
