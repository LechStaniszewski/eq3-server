"""Home Assistant app entry point."""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
from pathlib import Path
from typing import Any, Dict, List
from urllib.error import URLError
from urllib.request import Request, urlopen

if __package__:
    from .cube_api import CUBE_MESSAGE_API_PORT
    from .max_web import main as web_main
else:
    from cube_api import CUBE_MESSAGE_API_PORT
    from max_web import main as web_main


_LOGGER = logging.getLogger(__name__)
SUPERVISOR_DISCOVERY_URL = "http://supervisor/discovery"
INTEGRATION_DOMAIN = "max_cube_manager"


class SupervisorDiscoveryError(RuntimeError):
    """Raised when Supervisor rejects an integration discovery announcement."""


class SupervisorOptionsError(OSError):
    """Raised when Supervisor cannot persist updated app options."""


class HomeAssistantNotificationError(OSError):
    """Raised when Home Assistant cannot create a persistent notification."""


def persist_cube_host(host: str, token: str | None = None) -> None:
    token = token or os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise SupervisorOptionsError("SUPERVISOR_TOKEN is unavailable")

    headers = {"Authorization": f"Bearer {token}"}
    try:
        request = Request(
            "http://supervisor/addons/self/options/config",
            headers=headers,
        )
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read())
        if not isinstance(result, dict) or result.get("result") != "ok":
            message = (
                result.get("message", "Supervisor rejected the options request")
                if isinstance(result, dict)
                else "Invalid Supervisor response"
            )
            raise SupervisorOptionsError(str(message))
        options = result.get("data")
        if not isinstance(options, dict):
            raise SupervisorOptionsError("Supervisor returned invalid app options")
        if options.get("cube_host") == host:
            _LOGGER.debug("Discovered Cube address already matches Supervisor app options")
            return

        updated_options = dict(options)
        updated_options["cube_host"] = host
        request = Request(
            "http://supervisor/addons/self/options",
            data=json.dumps({"options": updated_options}).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read())
        if not isinstance(result, dict) or result.get("result") != "ok":
            message = (
                result.get("message", "Supervisor rejected the updated Cube address")
                if isinstance(result, dict)
                else "Invalid Supervisor response"
            )
            raise SupervisorOptionsError(str(message))
    except SupervisorOptionsError as exc:
        _LOGGER.warning("Could not persist discovered MAX! Cube address: %s", exc)
        raise
    except (OSError, TimeoutError, URLError, json.JSONDecodeError) as exc:
        _LOGGER.warning("Could not persist discovered MAX! Cube address: %s", exc)
        raise SupervisorOptionsError(f"Could not persist the Cube address: {exc}") from exc

    _LOGGER.info("Saved discovered MAX! Cube address %s to Supervisor app options", host)


def notify_auto_mode_failure(error: BaseException, token: str | None = None) -> None:
    token = token or os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise HomeAssistantNotificationError(
            "SUPERVISOR_TOKEN is unavailable; cannot notify Home Assistant"
        )

    request = Request(
        "http://supervisor/core/api/services/persistent_notification/create",
        data=json.dumps({
            "title": "MAX! Cube Auto mode reset failed",
            "message": f"The scheduled Auto-mode reset failed: {error}",
            "notification_id": "max_cube_manager_auto_mode_failure",
        }).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=5):
            pass
    except (OSError, TimeoutError, URLError) as exc:
        raise HomeAssistantNotificationError(
            f"Could not create a Home Assistant notification: {exc}"
        ) from exc


def build_web_args(options: Dict[str, Any]) -> List[str]:
    cube_host = options.get("cube_host")
    if not isinstance(cube_host, str) or not cube_host.strip():
        raise ValueError("Set the MAX! Cube address in the app configuration")

    cube_port = options.get("cube_port", 62910)
    if isinstance(cube_port, bool):
        raise ValueError("The MAX! Cube port must be between 1 and 65535")
    try:
        cube_port = int(cube_port)
    except (TypeError, ValueError) as exc:
        raise ValueError("The MAX! Cube port must be between 1 and 65535") from exc
    if not 1 <= cube_port <= 65535:
        raise ValueError("The MAX! Cube port must be between 1 and 65535")

    debug = options.get("debug", False)
    if not isinstance(debug, bool):
        raise ValueError("Debug logging must be true or false")

    auto_mode_enabled = options.get("auto_mode_enabled", True)
    if not isinstance(auto_mode_enabled, bool):
        raise ValueError("Automatic Auto mode must be true or false")

    auto_mode_interval_hours = options.get("auto_mode_interval_hours", 1)
    if (
        isinstance(auto_mode_interval_hours, bool)
        or not isinstance(auto_mode_interval_hours, int)
        or not 1 <= auto_mode_interval_hours <= 24
    ):
        raise ValueError("Auto mode interval must be between 1 and 24 hours")

    sync_thermostat_names = options.get("sync_thermostat_names", False)
    if not isinstance(sync_thermostat_names, bool):
        raise ValueError("Sync thermostat names must be true or false")

    auto_discover_cube = options.get("auto_discover_cube", False)
    if not isinstance(auto_discover_cube, bool):
        raise ValueError("Auto-discover Cube must be true or false")

    args = [
        "--cube-host",
        cube_host.strip(),
        "--cube-port",
        str(cube_port),
        "--bind",
        "0.0.0.0",
        "--port",
        "8765",
        "--home-assistant-ingress",
        "--auto-mode-interval-hours",
        str(auto_mode_interval_hours),
    ]
    if debug:
        args.append("--debug")
    if not auto_mode_enabled:
        args.append("--disable-auto-mode")
    if sync_thermostat_names:
        args.append("--sync-thermostat-names")
    if auto_discover_cube:
        args.append("--auto-discover-cube")
    return args


def fetch_addon_slug(token: str | None = None) -> str | None:
    """Query the Supervisor API for this add-on's slug."""
    token = token or os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    try:
        request = Request(
            "http://supervisor/addons/self/info",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read())
        if isinstance(result, dict) and result.get("result") == "ok":
            return result.get("data", {}).get("slug")
    except (OSError, TimeoutError, URLError, json.JSONDecodeError):
        _LOGGER.debug("Could not fetch add-on slug from Supervisor")
    return None


def publish_discovery(token: str | None = None, host: str | None = None) -> None:
    token = token or os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        _LOGGER.warning("Cannot announce the integration: SUPERVISOR_TOKEN is unavailable")
        return

    try:
        hostname = host or socket.gethostname()
        payload = json.dumps({
            "service": INTEGRATION_DOMAIN,
            "config": {"host": hostname, "port": CUBE_MESSAGE_API_PORT},
        }).encode("utf-8")
        request = Request(
            SUPERVISOR_DISCOVERY_URL,
            data=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read())
        if not isinstance(result, dict) or result.get("result") != "ok":
            message = (
                result.get("message", "unexpected Supervisor response")
                if isinstance(result, dict)
                else "invalid Supervisor response"
            )
            raise SupervisorDiscoveryError(str(message))
    except (OSError, TimeoutError, URLError, json.JSONDecodeError, SupervisorDiscoveryError) as exc:
        _LOGGER.warning("Could not announce MAX! Cube integration discovery: %s", exc)
        return

    _LOGGER.info("Announced MAX! Cube integration at %s:%d", hostname, CUBE_MESSAGE_API_PORT)


def main() -> int:
    try:
        options = json.loads(Path("/data/options.json").read_text(encoding="utf-8"))
        if not isinstance(options, dict):
            raise ValueError("App options must be a JSON object")
        args = build_web_args(options)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return web_main(
        args,
        on_internal_api_ready=publish_discovery,
        addon_slug=fetch_addon_slug(),
        on_cube_host_changed=persist_cube_host,
        on_auto_mode_failure=notify_auto_mode_failure,
    )


if __name__ == "__main__":
    raise SystemExit(main())
