"""MAX! Cube UDP discovery for Home Assistant Core."""

from __future__ import annotations

import socket
import time


DISCOVERY_PORT = 23272
DISCOVERY_PACKET = b"eQ3Max*\x00**********I"


class CubeDiscoveryError(RuntimeError):
    """Raised when no MAX! Cube responds to local-network discovery."""


def discover_cube(timeout: float = 2.0, expected_serial: str | None = None) -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(timeout)
    try:
        sock.bind(("", DISCOVERY_PORT))
        sock.sendto(DISCOVERY_PACKET, ("255.255.255.255", DISCOVERY_PORT))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CubeDiscoveryError("No MAX! Cube found on the local network")
            sock.settimeout(remaining)
            try:
                data, address = sock.recvfrom(1024)
            except socket.timeout as exc:
                raise CubeDiscoveryError(
                    "No MAX! Cube found on the local network"
                ) from exc
            if len(data) == 26 and data.startswith(b"eQ3MaxAp"):
                serial = data[8:18].decode("ascii", errors="replace").rstrip("*\x00")
                if expected_serial is not None and serial != expected_serial:
                    continue
                return address[0]
    finally:
        sock.close()
