"""Name MAX! Cube thermostats for Home Assistant."""

from __future__ import annotations

from typing import Any


def thermostat_names(
    device: dict[str, Any],
    rooms: dict[int, str],
) -> tuple[str, str]:
    """Return the thermostat's device name and its room-qualified entity name."""
    address = str(device.get("address") or "Thermostat")
    device_name = str(device.get("name") or device.get("serial") or address).strip()
    room_id = device.get("room_id")
    room_name = rooms.get(room_id, "").strip() if isinstance(room_id, int) else ""

    if not room_name:
        return device_name, device_name
    if room_name.casefold() == device_name.casefold():
        return device_name, room_name
    return device_name, f"{room_name}_{device_name}"
