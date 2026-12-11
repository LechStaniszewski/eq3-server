import importlib.util
import socket
import unittest
from pathlib import Path
from unittest.mock import patch


DISCOVERY_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "max_cube_manager"
    / "discovery.py"
)
SPEC = importlib.util.spec_from_file_location("max_cube_ha_discovery", DISCOVERY_PATH)
DISCOVERY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DISCOVERY)


class FakeSocket:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.closed = False

    def setsockopt(self, *_args):
        pass

    def settimeout(self, *_args):
        pass

    def bind(self, *_args):
        pass

    def sendto(self, *_args):
        pass

    def recvfrom(self, *_args):
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        return response, ("192.0.2.44", DISCOVERY.DISCOVERY_PORT)

    def close(self):
        self.closed = True


def cube_packet(serial):
    return (
        b"eQ3MaxAp"
        + serial.encode()
        + b"***"
        + bytes.fromhex("010203")
        + bytes((1, 2))
    )


class HomeAssistantCubeDiscoveryTests(unittest.TestCase):
    def test_discovery_ignores_cubes_with_a_different_serial(self):
        sock = FakeSocket([cube_packet("OTHER12345"), cube_packet("NEQ1234567")])

        with patch.object(DISCOVERY.socket, "socket", return_value=sock):
            host = DISCOVERY.discover_cube(expected_serial="NEQ1234567")

        self.assertEqual(host, "192.0.2.44")
        self.assertTrue(sock.closed)

    def test_discovery_closes_socket_when_no_cube_responds(self):
        sock = FakeSocket([socket.timeout()])

        with patch.object(DISCOVERY.socket, "socket", return_value=sock):
            with self.assertRaises(DISCOVERY.CubeDiscoveryError):
                DISCOVERY.discover_cube(expected_serial="NEQ1234567")

        self.assertTrue(sock.closed)


if __name__ == "__main__":
    unittest.main()
