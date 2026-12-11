"""Internal HTTP API for Home Assistant integrations and trusted apps."""

from __future__ import annotations

import ipaddress
import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict
from urllib.parse import urlsplit

if __package__:
    from .maxcube import CubeClient, CubeError, encode_cube_message
else:
    from maxcube import CubeClient, CubeError, encode_cube_message


CUBE_MESSAGE_API_PORT = 62910
CONNECTION_MODE_PERSISTENT = "persistent"
CONNECTION_MODE_AD_HOC = "ad_hoc"
CONNECTION_MODES = {CONNECTION_MODE_PERSISTENT, CONNECTION_MODE_AD_HOC}
_LOGGER = logging.getLogger(__name__)


def merge_radio_state(
    previous: Dict[str, Any] | None,
    current: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge the latest Cube radio state while retaining the last rejection details."""
    merged = dict(current)
    if current.get("last_error"):
        merged["last_rejection_error"] = current["last_error"]
        merged["last_rejection_at"] = current.get("updated_at", time.time())
    elif previous:
        if "last_rejection_error" in previous:
            merged["last_rejection_error"] = previous["last_rejection_error"]
        if "last_rejection_at" in previous:
            merged["last_rejection_at"] = previous["last_rejection_at"]
    return merged


class CubeMessageAPIHandler(BaseHTTPRequestHandler):
    server: "CubeMessageAPIServer"

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Invalid Content-Length") from exc
        if length < 0 or length > 4096:
            raise ValueError("Request body must be at most 4 KiB")
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Request body must use application/json")
        try:
            data = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            raise ValueError("Request body must contain valid JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("Request body must be a JSON object")
        return data

    def _read_message(self) -> str:
        data = self._read_json()
        message = data.get("message")
        if not isinstance(message, str):
            raise ValueError("The message field must be a string")
        encode_cube_message(message)
        return message

    def do_GET(self) -> None:
        if urlsplit(self.path).path != "/api/state":
            self._send_json(404, {"error": "Not found"})
            return
        try:
            with self.server.cube_lock:
                with self.server.get_cube_client() as cube:
                    cube.refresh()
                    snapshot = cube.snapshot()
                    connection_mode = self.server.connection_mode
                radio = self.server.get_radio_state()
                ha_devices = self.server.get_ha_devices()
        except (CubeError, OSError) as exc:
            self.server.report_cube_error(exc)
            payload: Dict[str, Any] = {"error": str(exc)}
            if isinstance(exc, ConnectionRefusedError):
                payload["auto_discover_cube"] = self.server.auto_discover_cube
            self._send_json(502, payload)
            return
        snapshot["radio"] = dict(radio) if radio is not None else None
        snapshot["ha_devices"] = dict(ha_devices) if ha_devices is not None else None
        snapshot["sync_thermostat_names"] = self.server.sync_thermostat_names
        snapshot["connection_mode"] = connection_mode
        self._send_json(200, snapshot)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        try:
            if path == "/api/connection/mode":
                data = self._read_json()
                mode = data.get("mode")
                if not isinstance(mode, str) or mode not in CONNECTION_MODES:
                    raise ValueError("Connection mode must be persistent or ad_hoc")
                with self.server.cube_lock:
                    self.server.set_connection_mode(mode)
                self._send_json(200, {"connection_mode": mode})
                return

            if path == "/api/cube/host":
                if not self.server.auto_discover_cube:
                    self._send_json(403, {"error": "Cube auto-discovery is disabled"})
                    return
                data = self._read_json()
                host = data.get("host")
                if not isinstance(host, str):
                    raise ValueError("A Cube IPv4 address is required")
                try:
                    host = str(ipaddress.IPv4Address(host))
                except ipaddress.AddressValueError as exc:
                    raise ValueError("A valid Cube IPv4 address is required") from exc
                with self.server.cube_lock:
                    if self.server.set_cube_host is not None:
                        self.server.set_cube_host(host)
                    self.server.cube_host = host
                self._send_json(200, {"host": host})
                return

            if path == "/api/cube/message":
                message = self._read_message()
                started = time.monotonic()
                with self.server.cube_lock:
                    with self.server.get_cube_client() as cube:
                        cube.refresh()
                        reply = cube.exchange_message(message)
                if self.server.debug:
                    _LOGGER.debug(
                        "Cube message API exchange completed: request_bytes=%d reply_bytes=%d elapsed=%.3fs",
                        len(message.encode("ascii")),
                        len(reply.encode("ascii", errors="replace")),
                        time.monotonic() - started,
                    )
                self._send_json(200, {"reply": reply})
                return

            if path == "/api/devices":
                data = self._read_json()
                cube_id = data.get("cube")
                if cube_id is not None and not isinstance(cube_id, str):
                    raise ValueError("The cube field must be a string or null")
                raw_thermostats = data.get("thermostats", {})
                if not isinstance(raw_thermostats, dict) or not all(
                    isinstance(k, str) and isinstance(v, str)
                    for k, v in raw_thermostats.items()
                ):
                    raise ValueError("The thermostats field must map addresses to device IDs")
                ha_devices = {
                    "cube": cube_id,
                    "thermostats": dict(raw_thermostats),
                }
                with self.server.cube_lock:
                    self.server.record_ha_devices(ha_devices)
                self._send_json(200, {"ha_devices": ha_devices})
                return

            parts = path.strip("/").split("/")
            if len(parts) != 4 or parts[:2] != ["api", "thermostats"]:
                self._send_json(404, {"error": "Not found"})
                return
            address, action = parts[2], parts[3]
            if action not in {"setpoint", "mode"}:
                self._send_json(404, {"error": "Not found"})
                return
            data = self._read_json()
            with self.server.cube_lock:
                with self.server.get_cube_client() as cube:
                    cube.refresh()
                    try:
                        if action == "setpoint":
                            result = cube.set_thermostat_temperature(
                                address,
                                data.get("temperature"),
                            )
                        elif action == "mode":
                            result = cube.set_thermostat_mode(address, data.get("mode"))
                    finally:
                        radio_state = getattr(cube, "radio_state", None)
                        if radio_state is not None:
                            self.server.record_radio_state(radio_state)
            self._send_json(200, result)
        except ValueError as exc:
            if self.server.debug:
                _LOGGER.debug("Rejected Cube API request: %s", exc)
            self._send_json(400, {"error": str(exc)})
        except (CubeError, OSError) as exc:
            self.server.report_cube_error(exc)
            if self.server.debug:
                _LOGGER.debug("Cube API operation failed", exc_info=True)
            self._send_json(502, {"error": str(exc)})


class CubeMessageAPIServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address,
        cube_host: str,
        cube_port: int,
        cube_lock,
        debug: bool = False,
        get_radio_state=None,
        set_radio_state=None,
        get_ha_devices=None,
        set_ha_devices=None,
        sync_thermostat_names: bool = False,
        on_connection_refused: Callable[[BaseException], None] | None = None,
        auto_discover_cube: bool = False,
        set_cube_host: Callable[[str], None] | None = None,
        cube_client: CubeClient | None = None,
    ) -> None:
        super().__init__(address, CubeMessageAPIHandler)
        self.cube_host = cube_host
        self.cube_port = cube_port
        self.cube_lock = cube_lock
        self.debug = debug
        self.radio_state: Dict[str, Any] | None = None
        self.ha_devices: Dict[str, Any] | None = None
        self._get_radio_state = get_radio_state
        self._set_radio_state = set_radio_state
        self._get_ha_devices = get_ha_devices
        self._set_ha_devices = set_ha_devices
        self.sync_thermostat_names = sync_thermostat_names
        self.on_connection_refused = on_connection_refused
        self.auto_discover_cube = auto_discover_cube
        self.set_cube_host = set_cube_host
        self.cube_client = cube_client

    def get_cube_client(self) -> CubeClient:
        if self.cube_client is not None:
            return self.cube_client
        return CubeClient(self.cube_host, self.cube_port)

    @property
    def connection_mode(self) -> str:
        if self.cube_client is not None and self.cube_client.keep_open:
            return CONNECTION_MODE_PERSISTENT
        return CONNECTION_MODE_AD_HOC

    def set_connection_mode(self, mode: str) -> None:
        if not isinstance(mode, str) or mode not in CONNECTION_MODES:
            raise ValueError("Connection mode must be persistent or ad_hoc")
        if self.cube_client is None:
            self.cube_client = CubeClient(
                self.cube_host,
                self.cube_port,
                keep_open=mode == CONNECTION_MODE_PERSISTENT,
            )
        else:
            self.cube_client.keep_open = mode == CONNECTION_MODE_PERSISTENT
        if mode == CONNECTION_MODE_AD_HOC:
            self.cube_client.close()

    def report_cube_error(self, error: BaseException) -> None:
        if isinstance(error, ConnectionRefusedError) and self.on_connection_refused:
            self.on_connection_refused(error)

    def get_radio_state(self) -> Dict[str, Any] | None:
        if self._get_radio_state is not None:
            return self._get_radio_state()
        return self.radio_state

    def record_radio_state(self, state: Dict[str, Any]) -> None:
        merged = merge_radio_state(self.get_radio_state(), state)
        if self._set_radio_state is not None:
            self._set_radio_state(merged)
        else:
            self.radio_state = merged

    def get_ha_devices(self) -> Dict[str, Any] | None:
        if self._get_ha_devices is not None:
            return self._get_ha_devices()
        return self.ha_devices

    def record_ha_devices(self, devices: Dict[str, Any]) -> None:
        if self._set_ha_devices is not None:
            self._set_ha_devices(devices)
        else:
            self.ha_devices = dict(devices)
