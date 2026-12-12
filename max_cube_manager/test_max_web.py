import io
import threading
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

from .max_web import (
    CubeAutoDiscoveryJob,
    Handler,
    HourlyAutoModeJob,
    PAGE,
    main as web_main,
)
from .maxcube import CubeError, DAY_ORDER


class FakeCube:
    def __init__(self):
        self.saved_schedules = []
        self.updates = []
        self.snapshot_count = 0
        self.refresh_count = 0
        self.radio_state = {"duty_cycle": 100, "status": 1, "free_slots": 0, "updated_at": 1}
        self.rooms = {1: {"id": 1}, 7: {"id": 7}}
        self.devices = {
            "19EF41": {"address": "19EF41", "type_code": 2, "room_id": 7}
        }

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return None

    def snapshot(self):
        self.snapshot_count += 1
        return {"thermostats": [
            {"address": addr, "status": {"mode": "manual"}}
            for addr in self.devices
        ]}

    def refresh(self):
        self.refresh_count += 1

    def set_schedule(self, address, schedule):
        self.saved_schedules.append((address, schedule))

    def assign_thermostat(self, address, room_id):
        self.updates.append(("room", address, room_id))

    def rename_thermostat(self, address, name):
        self.updates.append(("thermostat_name", address, name))
        return {"address": address, "name": name, "room_id": 7}

    def forget_thermostat(self, address):
        self.updates.append(("forget_thermostat", address))
        self.devices.pop(address, None)

    def rename_room(self, room_id, name):
        self.updates.append(("room_name", room_id, name))
        return {"id": room_id, "name": name}

    def create_room(self, room_id, name):
        self.updates.append(("create_room", room_id, name))
        return {"id": room_id, "name": name}

    def adjust_room_setpoint(self, room_id, delta, address=None):
        self.updates.append(("setpoint", room_id, delta, address))
        return {
            "room_id": room_id,
            "temperature": 21.5,
            "thermostats": ["19EF41", "1A6878"],
        }

    def pair_thermostat(self, room_id):
        self.updates.append(("pair", room_id))
        return {"address": "19EF41", "room_id": room_id}

    def set_thermostat_mode(self, address, mode):
        self.updates.append(("thermostat_mode", address, mode))
        return {"address": address, "mode": mode, "thermostats": [address]}

    def set_room_mode(self, room_id, mode):
        self.updates.append(("room_mode", room_id, mode))
        return {"room_id": room_id, "mode": mode, "thermostats": ["19EF41"]}

    def set_all_thermostats_mode(self, mode):
        self.updates.append(("all_mode", mode))
        return {"mode": mode, "thermostats": ["19EF41", "1A6878"]}


class WebScheduleTests(unittest.TestCase):
    def make_handler(self):
        handler = object.__new__(Handler)
        handler.command = "POST"
        handler.server = SimpleNamespace(
            cube_lock=threading.Lock(),
            cube_host="192.0.2.1",
            cube_port=62910,
            debug=False,
            radio_state=None,
            report_cube_error=lambda _error: None,
        )
        return handler

    def test_cube_operation_publishes_latest_radio_state(self):
        handler = self.make_handler()
        cube = FakeCube()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            handler._with_cube(lambda client: None)

        self.assertEqual(handler.server.radio_state, cube.radio_state)
        self.assertEqual(cube.refresh_count, 1)

    def test_radio_state_route_returns_last_cube_response(self):
        handler = object.__new__(Handler)
        handler.path = "/api/radio/state"
        handler.server = SimpleNamespace(
            radio_state={"duty_cycle": 100, "status": 1, "free_slots": 0}
        )
        handler._check_origin = lambda: True
        handler._send_json = lambda status, data: setattr(handler, "sent", (status, data))

        handler.do_GET()

        self.assertEqual(handler.sent, (200, {"radio": handler.server.radio_state}))

    def test_schedule_route_saves_only_the_named_thermostat(self):
        cube = FakeCube()
        handler = self.make_handler()
        schedule = {
            day: [{"time": "24:00", "temperature": 18}]
            for day in DAY_ORDER
        }

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation(
                "/api/schedules/apply",
                {"address": "19EF41", "schedule": schedule},
            )

        self.assertEqual(result["address"], "19EF41")
        self.assertIn("Schedule sent", result["message"])
        self.assertEqual(len(cube.saved_schedules), 1)
        self.assertEqual(cube.saved_schedules[0][0], "19EF41")

    def test_schedule_route_rejects_broad_target_payloads(self):
        handler = self.make_handler()

        with self.assertRaisesRegex(ValueError, "thermostat address is required"):
            handler._route_mutation(
                "/api/schedules/apply",
                {"target": {"scope": "all"}, "schedule": {}},
            )

    def test_pair_route_defaults_new_thermostat_to_unassigned(self):
        cube = FakeCube()
        handler = self.make_handler()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation("/api/thermostats/pair", {})

        self.assertEqual(result["thermostat"]["room_id"], 0)
        self.assertIn("Unassigned", result["message"])
        self.assertEqual(cube.updates, [("pair", 0)])

    def test_thermostat_update_saves_name_and_room(self):
        cube = FakeCube()
        handler = self.make_handler()
        handler.command = "PATCH"

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation(
                "/api/thermostats/19EF41",
                {"name": "North", "room_id": 7},
            )

        self.assertEqual(result["thermostat"]["name"], "North")
        self.assertEqual(
            cube.updates,
            [("room", "19EF41", 7), ("thermostat_name", "19EF41", "North")],
        )

    def test_thermostat_delete_forgets_thermostat_from_cube(self):
        cube = FakeCube()
        handler = self.make_handler()
        handler.command = "DELETE"

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation("/api/thermostats/19ef41", {})

        self.assertEqual(result["address"], "19EF41")
        self.assertIn("removed from the Cube", result["message"])
        self.assertEqual(cube.updates, [("forget_thermostat", "19EF41")])
        self.assertNotIn("19EF41", cube.devices)

    def test_room_update_saves_name(self):
        cube = FakeCube()
        handler = self.make_handler()
        handler.command = "PATCH"

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation("/api/rooms/7", {"name": "Office"})

        self.assertEqual(result["room"]["name"], "Office")
        self.assertEqual(cube.updates, [("room_name", 7, "Office")])

    def test_room_create_route_uses_first_available_room_id(self):
        cube = FakeCube()
        handler = self.make_handler()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation("/api/rooms", {"name": "Kitchen"})

        self.assertEqual(result["room"], {"id": 2, "name": "Kitchen"})
        self.assertEqual(cube.updates, [("create_room", 2, "Kitchen")])

    def test_room_create_route_requires_a_name(self):
        handler = self.make_handler()

        with self.assertRaisesRegex(ValueError, "room name is required"):
            handler._route_mutation("/api/rooms", {"name": "  "})

    def test_room_temperature_route_reports_shared_effect(self):
        cube = FakeCube()
        handler = self.make_handler()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation(
                "/api/rooms/7/setpoint",
                {"delta": 0.5},
            )

        self.assertIn("affects all 2 thermostat(s)", result["message"])
        self.assertEqual(cube.updates, [("setpoint", 7, 0.5, None)])

    def test_thermostat_temperature_route_uses_its_room_setpoint(self):
        cube = FakeCube()
        handler = self.make_handler()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation(
                "/api/thermostats/19EF41/setpoint",
                {"delta": -0.5},
            )

        self.assertEqual(result["room_id"], 7)
        self.assertEqual(cube.updates, [("setpoint", 7, -0.5, "19EF41")])

    def test_thermostat_mode_route_sets_one_thermostat(self):
        cube = FakeCube()
        handler = self.make_handler()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation(
                "/api/thermostats/19EF41/mode",
                {"mode": "auto"},
            )

        self.assertEqual(result["thermostats"], ["19EF41"])
        self.assertIn("auto", result["message"])
        self.assertEqual(cube.updates, [("thermostat_mode", "19EF41", "auto")])

    def test_room_mode_route_sets_room_thermostats(self):
        cube = FakeCube()
        handler = self.make_handler()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation("/api/rooms/7/mode", {"mode": "manual"})

        self.assertEqual(result["thermostats"], ["19EF41"])
        self.assertIn("room 7", result["message"])
        self.assertEqual(cube.updates, [("room_mode", 7, "manual")])

    def test_all_mode_route_sets_every_thermostat(self):
        cube = FakeCube()
        handler = self.make_handler()

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            result = handler._route_mutation("/api/thermostats/mode", {"mode": "auto"})

        self.assertEqual(result["thermostats"], ["19EF41", "1A6878"])
        self.assertIn("all 2 thermostat(s)", result["message"])
        self.assertEqual(cube.updates, [("all_mode", "auto")])

    def test_debug_mode_logs_cube_operation_timing(self):
        handler = self.make_handler()
        handler.server.debug = True

        with patch("max_cube_manager.max_web.CubeClient", return_value=FakeCube()):
            with self.assertLogs("max_cube_manager.max_web", level="DEBUG") as captured:
                handler._with_cube(lambda cube: None)

        self.assertTrue(any("completed in" in message for message in captured.output))

    def test_debug_mode_logs_cube_operation_errors(self):
        handler = self.make_handler()
        handler.server.debug = True

        with patch(
            "max_cube_manager.max_web.CubeClient",
            side_effect=CubeError("Cube timeout"),
        ):
            with self.assertLogs("max_cube_manager.max_web", level="DEBUG") as captured:
                with self.assertRaisesRegex(CubeError, "Cube timeout"):
                    handler._with_cube(lambda cube: None)

        self.assertTrue(any("failed after" in message for message in captured.output))


class IngressSecurityTests(unittest.TestCase):
    def make_handler(
        self,
        client_ip="172.30.32.2",
        host="ha.local:8123",
        origin="http://ha.local:8123",
    ):
        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(allow_home_assistant_ingress=True)
        handler.client_address = (client_ip, 1234)
        handler.headers = {"Host": host}
        if origin is not None:
            handler.headers["Origin"] = origin
        return handler

    def test_allows_same_origin_supervisor_ingress_request(self):
        handler = self.make_handler()

        self.assertTrue(handler._check_origin())

    def test_rejects_requests_not_from_supervisor_ingress(self):
        handler = self.make_handler(client_ip="192.0.2.10")

        with patch.object(handler, "_send_json") as send_json:
            self.assertFalse(handler._check_origin())

        send_json.assert_called_once_with(
            403, {"error": "Only Home Assistant ingress requests are allowed"}
        )

    def test_rejects_cross_origin_supervisor_ingress_request(self):
        handler = self.make_handler(origin="http://attacker.example")

        with patch.object(handler, "_send_json") as send_json:
            self.assertFalse(handler._check_origin())

        send_json.assert_called_once_with(
            403, {"error": "Cross-origin requests are not allowed"}
        )

    def test_rejects_supervisor_ingress_origin_with_different_port(self):
        handler = self.make_handler(origin="http://ha.local:8124")

        with patch.object(handler, "_send_json") as send_json:
            self.assertFalse(handler._check_origin())

        send_json.assert_called_once_with(
            403, {"error": "Cross-origin requests are not allowed"}
        )

    def test_non_loopback_bind_requires_home_assistant_ingress_mode(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            web_main(["--bind", "0.0.0.0"])

        self.assertEqual(error.exception.code, 2)


class IngressFrontendTests(unittest.TestCase):
    def test_app_config_link_is_available_before_cube_state_loads(self):
        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(addon_slug="local/max_cube_manager")
        handler.wfile = io.BytesIO()

        with patch.object(handler, "send_response"), patch.object(
            handler, "send_header"
        ), patch.object(handler, "end_headers"):
            handler._send_page()

        page = handler.wfile.getvalue().decode("utf-8")
        self.assertIn(
            'id="addon-config-link" class="button-link" '
            'href="/config/app/local%2Fmax_cube_manager/config"',
            page,
        )

    def test_api_requests_resolve_under_the_current_ingress_path(self):
        self.assertIn(
            'new URL(path.replace(/^\\/+/',
            PAGE,
        )
        self.assertIn("document.baseURI)", PAGE)
        self.assertIn("fetch(requestUrl", PAGE)

    def test_connection_errors_replace_the_connecting_indicator(self):
        self.assertIn("Connection failed · ${error.message}", PAGE)

    def test_mode_controls_use_refreshed_status_and_highlight_active_mode(self):
        self.assertIn('mode==="auto"?"Auto":"Manual"', PAGE)
        self.assertIn("function activeMode(devices)", PAGE)
        self.assertIn("device.status?.mode===mode", PAGE)
        self.assertIn("activeMode(state.thermostats)", PAGE)
        self.assertIn("if(await refreshAfterUpdate())setStatus(result.message)", PAGE)
        self.assertIn(
            ".mode-button.active,.mode-button.active:hover{background:#1769d2",
            PAGE,
        )

    def test_ui_polls_status_and_waits_after_cube_updates(self):
        self.assertNotIn('id="force-auto-hourly"', PAGE)
        self.assertIn('id="add-thermostat" class="primary">Add thermostat</button><button id="add-room">Add room', PAGE)
        self.assertIn('api("/api/rooms",{method:"POST"', PAGE)
        self.assertIn("setInterval(()=>refresh(),STATUS_REFRESH_INTERVAL_SECONDS*1000)", PAGE)
        self.assertIn("renderRadioStatus(state.radio)", PAGE)
        self.assertNotIn("setInterval(refreshRadioStatus,2000)", PAGE)
        self.assertIn("setTimeout(resolve,5000)", PAGE)
        self.assertIn(".menu-content>input,.menu-content>select{grid-column:1}", PAGE)
        self.assertIn(
            ".menu-content>button:nth-of-type(3),.menu-content>button.danger{grid-column:1/-1}",
            PAGE,
        )

    def test_thermostat_options_include_confirmed_delete_action(self):
        self.assertIn(
            'window.confirm(`Delete ${name} (${device.address}) from the MAX! Cube? It will be unpaired;',
            PAGE,
        )
        self.assertIn(
            'mutate(`/api/thermostats/${device.address}`,"DELETE",{})',
            PAGE,
        )
        self.assertIn('button("Delete thermostat",()=>deleteThermostat(device),"danger")', PAGE)


class HourlyAutoModeJobTests(unittest.TestCase):
    def test_hourly_job_switches_to_auto_then_refreshes_status(self):
        cube = FakeCube()
        server = SimpleNamespace(
            cube_lock=threading.Lock(),
            cube_host="192.0.2.1",
            cube_port=62910,
            radio_state=None,
        )
        job = HourlyAutoModeJob(server, enabled=True, interval_seconds=3600)

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            with patch.object(job._stop, "wait", return_value=False) as wait:
                with self.assertLogs("max_cube_manager.max_web", level="INFO") as captured:
                    job._switch_all_to_auto()

        self.assertEqual(cube.updates, [("all_mode", "auto")])
        self.assertEqual(cube.snapshot_count, 2)
        wait.assert_called_once_with(5)
        self.assertTrue(any("Hourly Auto mode job started" in line for line in captured.output))
        self.assertTrue(any("job completed; switched 1 thermostat(s)" in line for line in captured.output))

    def test_hourly_job_skips_when_all_already_auto(self):
        cube = FakeCube()
        # Override snapshot to return thermostats already in auto
        cube.snapshot = lambda: (
            setattr(cube, 'snapshot_count', getattr(cube, 'snapshot_count', 0) + 1) or
            {"thermostats": [{"address": "19EF41", "status": {"mode": "auto"}}]}
        )
        cube.snapshot_count = 0
        server = SimpleNamespace(
            cube_lock=threading.Lock(),
            cube_host="192.0.2.1",
            cube_port=62910,
            radio_state=None,
        )
        job = HourlyAutoModeJob(server, enabled=True, interval_seconds=3600)

        with patch("max_cube_manager.max_web.CubeClient", return_value=cube):
            with patch.object(job._stop, "wait", return_value=False) as wait:
                with self.assertLogs("max_cube_manager.max_web", level="INFO") as captured:
                    job._switch_all_to_auto()

        self.assertEqual(cube.updates, [])
        self.assertEqual(cube.snapshot_count, 1)
        wait.assert_not_called()
        self.assertTrue(any("Hourly Auto mode job started" in line for line in captured.output))
        self.assertTrue(any("all thermostats are already in Auto" in line for line in captured.output))

    def test_hourly_job_notifies_home_assistant_when_mode_change_partially_fails(self):
        failure = CubeError("Mode change partially applied to 19EF41; failed for 1A6878")
        server = SimpleNamespace(
            report_cube_error=lambda _error: None,
            on_auto_mode_failure=unittest.mock.Mock(),
        )
        job = HourlyAutoModeJob(server, enabled=True, interval_seconds=3600)
        job._switch_all_to_auto = unittest.mock.Mock(side_effect=failure)

        with patch.object(job._stop, "wait", side_effect=[False, True]):
            job._run()

        server.on_auto_mode_failure.assert_called_once_with(failure)

    def test_web_ui_includes_schedule_copy_controls(self):
        from .max_web import PAGE

        self.assertIn('id="copy-schedule-target"', PAGE)
        self.assertIn('id="copy-schedule-button"', PAGE)
        self.assertIn("copyDaySchedule", PAGE)
        self.assertIn('"Copy day"', PAGE)


class CubeAutoDiscoveryJobTests(unittest.TestCase):
    def test_connection_refusal_triggers_discovery_and_updates_cube_host(self):
        server = SimpleNamespace(cube_lock=threading.Lock(), cube_host="192.0.2.1")
        host_updated = threading.Event()
        changed_hosts = []

        def update_host(host):
            changed_hosts.append(host)
            host_updated.set()

        job = CubeAutoDiscoveryJob(
            server,
            interval_seconds=1,
            on_host_change=update_host,
        )

        with patch(
            "max_cube_manager.max_web.discover_cube",
            return_value=("192.0.2.2", {}),
        ) as discover:
            job.start()
            job.notify_connection_refused()
            try:
                self.assertTrue(host_updated.wait(1))
            finally:
                job.stop()

        discover.assert_called_once_with()
        self.assertEqual(server.cube_host, "192.0.2.2")
        self.assertEqual(changed_hosts, ["192.0.2.2"])

    def test_discovery_retries_after_the_configured_interval(self):
        server = SimpleNamespace(cube_lock=threading.Lock(), cube_host="192.0.2.1")
        attempts = 0
        host_updated = threading.Event()

        def discover():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise CubeError("No MAX! Cube found")
            return "192.0.2.2", {}

        job = CubeAutoDiscoveryJob(
            server,
            interval_seconds=0.01,
            on_host_change=lambda _host: host_updated.set(),
        )
        with patch("max_cube_manager.max_web.discover_cube", side_effect=discover):
            job.start()
            job.notify_connection_refused()
            try:
                self.assertTrue(host_updated.wait(1))
            finally:
                job.stop()

        self.assertEqual(attempts, 2)


if __name__ == "__main__":
    unittest.main()
