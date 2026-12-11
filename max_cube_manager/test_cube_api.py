import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import Mock, patch

from .cube_api import CubeMessageAPIServer, merge_radio_state


class FakeCube:
    def __init__(self):
        self.messages = []
        self.temperature_command = None
        self.mode_command = None
        self.refresh_count = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return None

    def exchange_message(self, message):
        self.messages.append(message)
        return "A:accepted"

    def snapshot(self):
        return {"cube": {"serial": "NEQ1234567"}, "rooms": [], "thermostats": []}

    def refresh(self):
        self.refresh_count += 1

    def set_thermostat_temperature(self, address, temperature):
        self.temperature_command = (address, temperature)
        return {"address": address, "temperature": temperature, "mode": "auto"}

    def set_thermostat_mode(self, address, mode):
        self.mode_command = (address, mode)
        return {"address": address, "mode": mode}


class CubeMessageAPITests(unittest.TestCase):
    def setUp(self):
        self.server = CubeMessageAPIServer(
            ("127.0.0.1", 0),
            "192.0.2.10",
            62910,
            threading.Lock(),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.url = f"{self.base_url}/api/cube/message"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def post_message(self, message):
        request = Request(
            self.url,
            data=json.dumps({"message": message}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return urlopen(request, timeout=5)

    def request_json(self, path, method="GET", payload=None):
        request = Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        return urlopen(request, timeout=5)

    def test_forwards_message_to_cube_and_returns_reply_json(self):
        cube = FakeCube()

        with patch("max_cube_manager.cube_api.CubeClient", return_value=cube) as client:
            with self.post_message("m:01,block") as response:
                result = json.loads(response.read())

        self.assertEqual(result, {"reply": "A:accepted"})
        self.assertEqual(cube.messages, ["m:01,block"])
        client.assert_called_once_with("192.0.2.10", 62910)

    def test_state_endpoint_returns_cube_snapshot(self):
        cube = FakeCube()
        with patch("max_cube_manager.cube_api.CubeClient", return_value=cube):
            with self.request_json("/api/state") as response:
                result = json.loads(response.read())

        self.assertEqual(result["cube"]["serial"], "NEQ1234567")
        self.assertEqual(result["connection_mode"], "ad_hoc")
        self.assertEqual(cube.refresh_count, 1)

    def test_connection_mode_can_switch_to_ad_hoc_immediately(self):
        client = Mock()
        client.keep_open = True
        self.server.cube_client = client

        with self.request_json(
            "/api/connection/mode",
            "POST",
            {"mode": "ad_hoc"},
        ) as response:
            result = json.loads(response.read())

        self.assertEqual(result, {"connection_mode": "ad_hoc"})
        self.assertFalse(client.keep_open)
        client.close.assert_called_once()

    def test_connection_mode_can_switch_to_persistent_immediately(self):
        client = Mock()
        client.keep_open = False
        self.server.cube_client = client

        with self.request_json(
            "/api/connection/mode",
            "POST",
            {"mode": "persistent"},
        ) as response:
            result = json.loads(response.read())

        self.assertEqual(result, {"connection_mode": "persistent"})
        self.assertTrue(client.keep_open)
        client.close.assert_not_called()

    def test_connection_mode_rejects_unknown_mode(self):
        with self.assertRaises(HTTPError) as error:
            self.request_json(
                "/api/connection/mode",
                "POST",
                {"mode": "never"},
            )

        self.assertEqual(error.exception.code, 400)

    def test_connection_refusal_notifies_auto_discovery(self):
        on_connection_refused = Mock()
        self.server.on_connection_refused = on_connection_refused
        self.server.auto_discover_cube = True

        with patch(
            "max_cube_manager.cube_api.CubeClient",
            side_effect=ConnectionRefusedError("connection refused"),
        ):
            with self.assertRaises(HTTPError) as error:
                self.request_json("/api/state")

        self.assertEqual(error.exception.code, 502)
        self.assertTrue(json.loads(error.exception.read())["auto_discover_cube"])
        on_connection_refused.assert_called_once()

    def test_cube_host_endpoint_updates_active_web_server_host(self):
        self.server.auto_discover_cube = True
        set_cube_host = Mock()
        self.server.set_cube_host = set_cube_host

        with self.request_json(
            "/api/cube/host",
            "POST",
            {"host": "192.0.2.44"},
        ) as response:
            result = json.loads(response.read())

        self.assertEqual(result, {"host": "192.0.2.44"})
        self.assertEqual(self.server.cube_host, "192.0.2.44")
        set_cube_host.assert_called_once_with("192.0.2.44")

    def test_cube_host_is_not_changed_when_persistence_fails(self):
        self.server.auto_discover_cube = True
        self.server.set_cube_host = Mock(side_effect=OSError("Supervisor unavailable"))

        with self.assertRaises(HTTPError) as error:
            self.request_json(
                "/api/cube/host",
                "POST",
                {"host": "192.0.2.44"},
            )

        self.assertEqual(error.exception.code, 502)
        self.assertEqual(self.server.cube_host, "192.0.2.10")

    def test_cube_host_endpoint_rejects_non_ipv4_addresses(self):
        self.server.auto_discover_cube = True

        with self.assertRaises(HTTPError) as error:
            self.request_json(
                "/api/cube/host",
                "POST",
                {"host": "cube.local"},
            )

        self.assertEqual(error.exception.code, 400)

    def test_thermostat_setpoint_endpoint_forwards_temperature(self):
        cube = FakeCube()
        with patch("max_cube_manager.cube_api.CubeClient", return_value=cube):
            with self.request_json(
                "/api/thermostats/19EF41/setpoint",
                "POST",
                {"temperature": 21.5},
            ) as response:
                result = json.loads(response.read())

        self.assertEqual(result, {"address": "19EF41", "temperature": 21.5, "mode": "auto"})
        self.assertEqual(cube.temperature_command, ("19EF41", 21.5))

    def test_rejects_multiline_message_without_connecting_to_cube(self):
        with patch("max_cube_manager.cube_api.CubeClient") as client:
            with self.assertRaises(HTTPError) as error:
                self.post_message("m:01\r\nn:")

        self.assertEqual(error.exception.code, 400)
        self.assertFalse(client.called)

    def test_merge_radio_state_retains_last_rejection_across_success(self):
        rejected = merge_radio_state(
            None,
            {
                "duty_cycle": 100,
                "status": 1,
                "free_slots": 0,
                "updated_at": 1000.0,
                "last_error": "Cube rejected command",
            },
        )
        self.assertEqual(rejected["last_error"], "Cube rejected command")
        self.assertEqual(rejected["last_rejection_error"], "Cube rejected command")
        self.assertEqual(rejected["last_rejection_at"], 1000.0)

        accepted = merge_radio_state(
            rejected,
            {
                "duty_cycle": 12,
                "status": 0,
                "free_slots": 30,
                "updated_at": 1060.0,
                "last_error": None,
            },
        )
        self.assertIsNone(accepted["last_error"])
        self.assertEqual(accepted["last_rejection_error"], "Cube rejected command")
        self.assertEqual(accepted["last_rejection_at"], 1000.0)

    def test_devices_endpoint_stores_and_exposes_ha_device_ids(self):
        payload = {"cube": "cube-dev-1", "thermostats": {"19EF41": "therm-dev-1"}}
        with self.request_json("/api/devices", "POST", payload) as response:
            result = json.loads(response.read())

        self.assertEqual(result, {"ha_devices": payload})

        cube = FakeCube()
        with patch("max_cube_manager.cube_api.CubeClient", return_value=cube):
            with self.request_json("/api/state") as response:
                state = json.loads(response.read())

        self.assertEqual(state["ha_devices"], payload)


if __name__ == "__main__":
    unittest.main()
