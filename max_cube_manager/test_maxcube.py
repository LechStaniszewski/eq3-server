import base64
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call, patch

from .maxcube import (
    CubeClient,
    CubeError,
    DAY_ORDER,
    _current_schedule_temperature,
    _encode_day_program,
    apply_schedule,
    parse_schedule,
)


class MemoryCubeClient(CubeClient):
    def __init__(self):
        super().__init__("192.0.2.1")
        self.sent = []

    def _send_line(self, line):
        self.sent.append(line)

    def _wait_for(self, prefix, timeout=None):
        if prefix == b"S:":
            return b"00,0,31"
        return b""


class CubeMetadataTests(unittest.TestCase):
    def test_room_and_device_metadata_round_trip(self):
        cube = MemoryCubeClient()
        cube.rooms[7] = {"id": 7, "name": "Office", "address": "010203"}
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "serial": "OEQ165628",
            "name": "North",
            "room_id": 7,
        }

        cube._write_metadata()

        payload = cube.sent[0].split(b",", 1)[1]
        restored = MemoryCubeClient()
        restored._parse_metadata(base64.b64decode(payload))
        self.assertEqual(restored.rooms[7]["name"], "Office")
        self.assertEqual(restored.devices["19EF41"]["name"], "North")
        self.assertEqual(restored.devices["19EF41"]["room_id"], 7)

    def test_room_delete_rejects_nonempty_room(self):
        cube = MemoryCubeClient()
        cube.rooms[7] = {"id": 7, "name": "Office", "address": "000000"}
        cube.devices["19EF41"] = {"address": "19EF41", "room_id": 7}
        with self.assertRaises(CubeError):
            cube.delete_room(7)
        self.assertIn(7, cube.rooms)

    def test_pair_thermostat_can_remain_unassigned(self):
        cube = MemoryCubeClient()
        pairing = bytes([2]) + bytes.fromhex("19EF41") + b"SERIAL1234" + b"\x00"
        cube._wait_for = Mock(side_effect=[base64.b64encode(pairing), b""])

        device = cube.pair_thermostat(0)

        self.assertEqual(device["room_id"], 0)
        self.assertEqual(device["address"], "19EF41")
        self.assertEqual(len(cube.sent), 2)
        self.assertEqual(cube.sent[0], b"n:")
        self.assertTrue(cube.sent[1].startswith(b"m:"))

    def test_pair_thermostat_reports_decoded_size_of_incomplete_response(self):
        cube = MemoryCubeClient()
        cube._wait_for = Mock(return_value=base64.b64encode(bytes(14)))

        with self.assertRaisesRegex(CubeError, "14 decoded bytes; expected at least 15"):
            cube.pair_thermostat(0)

        self.assertEqual(cube.sent, [b"n:"])


class CubeMessageTests(unittest.TestCase):
    def test_exchange_message_sends_one_crlf_line_and_returns_reply(self):
        cube = CubeClient("192.0.2.1")
        cube.sock = Mock()
        cube._file = Mock()
        cube._file.readline.return_value = b"A:accepted\r\n"

        reply = cube.exchange_message("m:01,block")

        self.assertEqual(reply, "A:accepted")
        cube.sock.sendall.assert_called_once_with(b"m:01,block\r\n")

    def test_exchange_message_rejects_line_breaks_and_non_ascii(self):
        cube = CubeClient("192.0.2.1")

        for message in ("m:01\r\nn:", "é"):
            with self.subTest(message=message), self.assertRaises(ValueError):
                cube.exchange_message(message)

    def test_persistent_client_refreshes_without_reconnecting(self):
        cube_socket = Mock()
        cube_file = Mock()
        cube_socket.makefile.return_value = cube_file
        cube_file.readline.side_effect = [
            b"H:SERIAL,000000,0102\r\n",
            b"L:\r\n",
            b"L:\r\n",
            b"L:\r\n",
        ]
        cube = CubeClient("192.0.2.1", keep_open=True)

        with patch(
            "max_cube_manager.maxcube.socket.create_connection",
            return_value=cube_socket,
        ) as create_connection:
            with cube:
                cube.refresh()
            with cube:
                cube.refresh()

            create_connection.assert_called_once_with(
                ("192.0.2.1", 62910),
                timeout=5.0,
            )
            self.assertEqual(
                cube_socket.sendall.call_args_list,
                [call(b"l:\r\n"), call(b"l:\r\n")],
            )
            cube_file.close.assert_not_called()
            cube.close()

        cube_file.close.assert_called_once()

    def test_persistent_client_reconnects_after_cube_closes_socket(self):
        first_socket = Mock()
        first_file = Mock()
        first_socket.makefile.return_value = first_file
        first_file.readline.side_effect = [
            b"H:OLD,000000,0102\r\n",
            b"L:\r\n",
            b"",
        ]
        second_socket = Mock()
        second_file = Mock()
        second_socket.makefile.return_value = second_file
        second_file.readline.side_effect = [
            b"H:NEW,000000,0102\r\n",
            b"L:\r\n",
            b"L:\r\n",
        ]
        cube = CubeClient("192.0.2.1", keep_open=True)

        with patch(
            "max_cube_manager.maxcube.socket.create_connection",
            side_effect=[first_socket, second_socket],
        ) as create_connection:
            with self.assertRaisesRegex(CubeError, "closed the connection"):
                with cube:
                    cube.refresh()

            cube.devices["STALE"] = {"address": "STALE"}
            with cube:
                cube.refresh()

        self.assertEqual(create_connection.call_count, 2)
        self.assertEqual(cube.info["serial"], "NEW")
        self.assertNotIn("STALE", cube.devices)


class CubeStatusTests(unittest.TestCase):
    def test_status_parses_target_and_marks_unreported_radiator_temperature(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {"address": "19EF41", "type_code": 2}
        record = bytes.fromhex("19ef410112190f2f000000")

        cube._parse_status(base64.b64encode(bytes([len(record)]) + record))

        status = cube.devices["19EF41"]["status"]
        self.assertEqual(status["target_temperature"], 23.5)
        self.assertEqual(status["mode"], "manual")
        self.assertEqual(status["valve_position"], 15)
        self.assertFalse(status["device_error"])
        self.assertFalse(status["panel_locked"])
        self.assertFalse(status["link_error"])
        self.assertFalse(status["battery_low"])
        self.assertIsNone(status["current_temperature"])

    def test_status_reports_error_lock_link_and_battery_flags(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {"address": "19EF41", "type_code": 2}
        record = bytes.fromhex("19ef41011af90f2f000000")

        cube._parse_status(base64.b64encode(bytes([len(record)]) + record))

        status = cube.devices["19EF41"]["status"]
        self.assertEqual(status["mode"], "manual")
        self.assertTrue(status["device_error"])
        self.assertTrue(status["panel_locked"])
        self.assertTrue(status["link_error"])
        self.assertTrue(status["battery_low"])

    def test_status_parses_measured_temperature_when_present(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {"address": "19EF41", "type_code": 3}
        record = bytes.fromhex("19ef410112390faf00000020")

        cube._parse_status(base64.b64encode(bytes([len(record)]) + record))

        status = cube.devices["19EF41"]["status"]
        self.assertEqual(status["target_temperature"], 23.5)
        self.assertEqual(status["current_temperature"], 28.8)

    def test_status_decodes_cube_actual_temperature(self):
        cube = MemoryCubeClient()
        cube.devices["19F5E8"] = {"address": "19F5E8", "type_code": 2}
        record = bytes.fromhex("19f5e80000003c2800a9")

        cube._parse_status(base64.b64encode(bytes([len(record)]) + record))

        status = cube.devices["19F5E8"]["status"]
        self.assertEqual(status["mode"], "auto")
        self.assertEqual(status["current_temperature"], 16.9)
        self.assertEqual(status["target_temperature"], 20.0)
        self.assertEqual(status["valve_position"], 60)


class SetpointTests(unittest.TestCase):
    def test_set_thermostat_temperature_sends_absolute_setpoint(self):
        cube = MemoryCubeClient()
        cube.rooms[7] = {"id": 7, "name": "Office"}
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "room_id": 7,
            "status": {"mode": "auto"},
        }
        with patch.object(cube, "_send_radio_command") as send_command:
            result = cube.set_thermostat_temperature("19ef41", 21.5)

        self.assertEqual(result, {"address": "19EF41", "temperature": 21.5, "mode": "auto"})
        self.assertEqual(
            send_command.call_args.args[0],
            bytes.fromhex("00004000000019ef41072b"),
        )

    def test_set_thermostat_temperature_rejects_values_outside_device_range(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "status": {"mode": "auto"},
            "minimum temperature": 5.0,
            "maximum temperature": 28.0,
        }

        with self.assertRaises(CubeError):
            cube.set_thermostat_temperature("19EF41", 30.0)

    def test_radio_command_retries_when_cube_queue_is_full(self):
        cube = MemoryCubeClient()
        cube._wait_for = Mock(side_effect=[b"64,1,00", b"00,0,31"])

        with patch("max_cube_manager.maxcube.time.sleep") as sleep:
            cube._send_radio_command(b"command", "test command")

        self.assertEqual(len(cube.sent), 2)
        self.assertEqual(cube.radio_state["duty_cycle"], 0)
        self.assertEqual(cube.radio_state["status"], 0)
        self.assertEqual(cube.radio_state["free_slots"], 49)
        self.assertIsInstance(cube.radio_state["updated_at"], float)
        sleep.assert_called_once_with(10.0)

    def test_radio_command_retries_when_no_slots_below_duty_limit(self):
        cube = MemoryCubeClient()
        cube._wait_for = Mock(side_effect=[b"13,1,00", b"00,0,31"])

        with patch("max_cube_manager.maxcube.time.sleep") as sleep:
            cube._send_radio_command(b"command", "test command")

        self.assertEqual(len(cube.sent), 2)
        sleep.assert_called_once_with(10.0)

    def test_radio_command_reports_rejection_when_queue_stays_full(self):
        cube = MemoryCubeClient()
        cube._wait_for = Mock(return_value=b"64,1,00")

        with patch("max_cube_manager.maxcube.RADIO_QUEUE_RETRY_SECONDS", 0):
            with self.assertRaisesRegex(CubeError, "queue stayed full.*S:64,1,00"):
                cube._send_radio_command(b"command", "test command")

        self.assertEqual(len(cube.sent), 1)

    def test_manual_thermostat_mode_uses_device_address_and_preserves_target(self):
        cube = MemoryCubeClient()
        cube.rooms[7] = {"id": 7}
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "room_id": 7,
            "status": {"target_temperature": 23.5},
        }

        result = cube.set_thermostat_mode("19ef41", "manual")

        self.assertEqual(result, {"mode": "manual", "thermostats": ["19EF41"], "address": "19EF41"})
        packet = base64.b64decode(cube.sent[0][2:])
        self.assertEqual(packet, bytes.fromhex("00004000000019EF41") + bytes([7, 111]))

    def test_auto_mode_applies_current_schedule_temperature(self):
        cube = MemoryCubeClient()
        cube.rooms[7] = {"id": 7}
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "room_id": 7,
            "status": {"mode": "auto", "target_temperature": 20.0},
            "schedule": {
                "Su": [
                    {"time": 21600, "temperature": 17.0},
                    {"time": 79200, "temperature": 21.0},
                    {"time": 86400, "temperature": 17.0},
                ],
            },
        }
        now = datetime(2026, 12, 13, 0, 7, tzinfo=timezone(timedelta(hours=1)))

        result = cube._set_thermostat_modes(["19EF41"], "auto", now)

        self.assertEqual(result, {"mode": "auto", "thermostats": ["19EF41"]})
        packet = base64.b64decode(cube.sent[0][2:])
        self.assertEqual(packet, bytes.fromhex("00004000000019EF41") + bytes([7, 34]))

    def test_current_schedule_temperature_uses_end_time_intervals(self):
        device = {
            "address": "19EF41",
            "schedule": {
                "Su": [
                    {"time": 21600, "temperature": 17.0},
                    {"time": 79200, "temperature": 21.0},
                    {"time": 86400, "temperature": 17.0},
                ],
            },
        }

        for now, expected in (
            (datetime(2026, 12, 13, 0, 7), 17.0),
            (datetime(2026, 12, 13, 6, 0), 21.0),
            (datetime(2026, 12, 13, 22, 0), 17.0),
        ):
            with self.subTest(now=now):
                self.assertEqual(_current_schedule_temperature(device, now), expected)

    def test_auto_mode_skips_command_when_schedule_target_is_already_active(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "room_id": 0,
            "status": {"mode": "auto", "target_temperature": 17.0},
            "schedule": {"Su": [{"time": 86400, "temperature": 17.0}]},
        }

        result = cube._set_thermostat_modes(
            ["19EF41"], "auto", datetime(2026, 12, 13, 0, 7)
        )

        self.assertEqual(result, {"mode": "auto", "thermostats": ["19EF41"]})
        self.assertEqual(cube.sent, [])

    def test_auto_mode_requires_schedule_instead_of_preserving_old_target(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "room_id": 0,
            "status": {"mode": "manual", "target_temperature": 20.0},
        }

        with self.assertRaisesRegex(CubeError, "usable Su schedule"):
            cube._set_thermostat_modes(
                ["19EF41"], "auto", datetime(2026, 12, 13, 0, 7)
            )

        self.assertEqual(cube.sent, [])

    def test_room_mode_sends_individual_commands_and_preserves_each_target(self):
        cube = MemoryCubeClient()
        cube.rooms[7] = {"id": 7}
        cube.devices = {
            "19EF41": {
                "address": "19EF41",
                "type_code": 2,
                "room_id": 7,
                "status": {"target_temperature": 21.0},
            },
            "1A6878": {
                "address": "1A6878",
                "type_code": 1,
                "room_id": 7,
                "status": {"target_temperature": 23.0},
            },
            "1B6878": {
                "address": "1B6878",
                "type_code": 1,
                "room_id": 8,
                "status": {"target_temperature": 19.0},
            },
        }

        result = cube.set_room_mode(7, "manual")

        self.assertEqual(result, {"room_id": 7, "mode": "manual", "thermostats": ["19EF41", "1A6878"]})
        packets = [base64.b64decode(line[2:]) for line in cube.sent]
        self.assertEqual([packet[6:9].hex().upper() for packet in packets], ["19EF41", "1A6878"])
        self.assertEqual([packet[-1] for packet in packets], [0x6A, 0x6E])

    def test_all_thermostats_mode_includes_unassigned_thermostats(self):
        cube = MemoryCubeClient()
        cube.rooms[7] = {"id": 7}
        cube.devices = {
            "19EF41": {
                "address": "19EF41",
                "type_code": 2,
                "room_id": 0,
                "status": {"target_temperature": 20.0},
                "schedule": {
                    day: [{"time": 86400, "temperature": 20.0}]
                    for day in DAY_ORDER
                },
            },
            "1A6878": {
                "address": "1A6878",
                "type_code": 1,
                "room_id": 7,
                "status": {"target_temperature": 22.0},
                "schedule": {
                    day: [{"time": 86400, "temperature": 20.0}]
                    for day in DAY_ORDER
                },
            },
        }

        result = cube.set_all_thermostats_mode("auto")

        self.assertEqual(result, {"mode": "auto", "thermostats": ["19EF41", "1A6878"]})
        self.assertEqual(len(cube.sent), 2)

    def test_room_setpoint_error_includes_cube_rejection_response(self):
        cube = MemoryCubeClient()
        cube.rooms[19] = {"id": 19}
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "room_id": 19,
            "minimum temperature": 4.5,
            "maximum temperature": 30.5,
            "status": {"target_temperature": 21.0},
        }
        cube._wait_for = Mock(return_value=b"00,1,31")

        with self.assertRaisesRegex(CubeError, r"response S:00,1,31"):
            cube.adjust_room_setpoint(19, 0.5, address="19EF41")

    def test_room_setpoint_adjustment_broadcasts_to_all_room_thermostats(self):
        cube = MemoryCubeClient()
        cube.rooms[19] = {"id": 19}
        cube.devices = {
            "19EF41": {
                "address": "19EF41",
                "type_code": 2,
                "room_id": 19,
                "minimum temperature": 4.5,
                "maximum temperature": 30.5,
                "status": {"target_temperature": 21.0},
            },
            "1A6878": {
                "address": "1A6878",
                "type_code": 1,
                "room_id": 19,
                "status": {"target_temperature": 21.0},
            },
        }

        result = cube.adjust_room_setpoint(19, 0.5)

        self.assertEqual(result["temperature"], 21.5)
        self.assertEqual(result["thermostats"], ["19EF41", "1A6878"])
        packet = base64.b64decode(cube.sent[0][2:])
        self.assertEqual(packet, b"\x00\x04\x40" + b"\x00" * 6 + bytes([19, 0x6B]))

    def test_room_setpoint_adjustment_respects_device_limits(self):
        cube = MemoryCubeClient()
        cube.rooms[19] = {"id": 19}
        cube.devices["19EF41"] = {
            "address": "19EF41",
            "type_code": 2,
            "room_id": 19,
            "minimum temperature": 4.5,
            "maximum temperature": 21.0,
            "status": {"target_temperature": 21.0},
        }

        with self.assertRaisesRegex(CubeError, "between 4.5°C and 21°C"):
            cube.adjust_room_setpoint(19, 0.5)
        self.assertEqual(cube.sent, [])

    def test_thermostat_adjustment_uses_its_reported_target(self):
        cube = MemoryCubeClient()
        cube.rooms[19] = {"id": 19}
        cube.devices = {
            "19EF41": {
                "address": "19EF41",
                "type_code": 2,
                "room_id": 19,
                "status": {"target_temperature": 23.5},
            },
            "1A6878": {
                "address": "1A6878",
                "type_code": 1,
                "room_id": 19,
                "status": {"target_temperature": 23.0},
            },
        }

        result = cube.adjust_room_setpoint(19, 0.5, address="1A6878")

        self.assertEqual(result["temperature"], 23.5)
        packet = base64.b64decode(cube.sent[0][2:])
        self.assertEqual(packet[-1], 0x6F)


class ScheduleTests(unittest.TestCase):
    def test_schedule_write_updates_cached_schedule(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {"address": "19EF41", "type_code": 2, "room_id": 0}
        schedule = {
            day: [(16 * 60 * 60, 21.0)]
            for day in DAY_ORDER
        }

        cube.set_schedule("19EF41", schedule)

        self.assertEqual(
            cube.devices["19EF41"]["schedule"]["Mo"],
            [
                {"time": 16 * 60 * 60, "temperature": 21.0},
                {"time": 24 * 60 * 60, "temperature": 21.0},
            ],
        )

    def test_schedule_error_includes_cube_rejection_response(self):
        cube = MemoryCubeClient()
        cube.devices["19EF41"] = {"address": "19EF41", "type_code": 2, "room_id": 0}
        cube._wait_for = Mock(return_value=b"00,1,31")
        schedule = {day: [(24 * 3600, 20.0)] for day in DAY_ORDER}

        with self.assertRaisesRegex(CubeError, r"response S:00,1,31"):
            cube.set_schedule("19EF41", schedule)

    def test_program_is_encoded_as_thirteen_words(self):
        program = _encode_day_program([(6 * 3600, 17.0), (22 * 3600, 21.0)])
        self.assertEqual(len(program), 26)

    def test_program_preserves_final_time_and_extends_temperature_to_midnight(self):
        program = _encode_day_program([(16 * 3600, 21.0)])
        points = [
            (
                (int.from_bytes(program[offset:offset + 2], "big") & 0x1FF) * 300,
                (int.from_bytes(program[offset:offset + 2], "big") >> 9) / 2.0,
            )
            for offset in range(0, 4, 2)
        ]

        self.assertEqual(points, [(16 * 3600, 21.0), (24 * 3600, 21.0)])

    def test_program_rejects_non_half_degree_temperatures(self):
        with self.assertRaises(CubeError):
            _encode_day_program([(24 * 3600, 20.25)])

    def test_program_rejects_non_five_minute_final_time(self):
        with self.assertRaisesRegex(CubeError, "five-minute increments"):
            _encode_day_program([(23 * 3600 + 59 * 60, 20.0)])

    def test_schedule_rejects_invalid_json_shapes(self):
        for value in (None, [], {"Mo": None}):
            with self.subTest(value=value):
                with self.assertRaises(CubeError):
                    parse_schedule(value)

    def test_schedule_rejects_times_outside_five_minute_increments(self):
        with self.assertRaisesRegex(CubeError, "five-minute increments"):
            parse_schedule({"Mo": [{"time": "06:01", "temperature": 20.0}]})

    def test_apply_schedule_targets_only_selected_room(self):
        class FakeCube:
            rooms = {1: {}, 2: {}}
            devices = {
                "111111": {"type_code": 1, "room_id": 1},
                "222222": {"type_code": 2, "room_id": 2},
                "333333": {"type_code": 0, "room_id": 1},
            }

            def __init__(self):
                self.applied = []

            def set_schedule(self, address, schedule):
                self.applied.append(address)

        cube = FakeCube()
        schedule = {day: [(24 * 3600, 18.0)] for day in DAY_ORDER}
        applied = apply_schedule(cube, {"scope": "room", "room_id": 1}, schedule)
        self.assertEqual(applied, ["111111"])
        self.assertEqual(cube.applied, ["111111"])


class CubeHelloAndRadioTests(unittest.TestCase):
    def test_parse_hello_extracts_duty_cycle_and_free_slots(self):
        cube = MemoryCubeClient()
        cube._parse_hello(b"NEQ1234567,05a017,0113,00000000,7292e6f1,0a,32,100712,130d,03,0000")

        self.assertEqual(cube.info["serial"], "NEQ1234567")
        self.assertEqual(cube.info["rf_address"], "05a017")
        self.assertEqual(cube.info["firmware"], "0113")
        self.assertEqual(cube.info["duty_cycle"], 10)
        self.assertEqual(cube.info["free_slots"], 50)

    def test_radio_state_records_and_clears_last_error(self):
        cube = MemoryCubeClient()
        cube._wait_for = Mock(return_value=b"64,1,05")
        with self.assertRaises(CubeError):
            cube._send_radio_command(b"packet", "test command")

        self.assertEqual(cube.radio_state["duty_cycle"], 100)
        self.assertEqual(cube.radio_state["status"], 1)
        self.assertEqual(cube.radio_state["free_slots"], 5)
        self.assertIn("Cube rejected test command", cube.radio_state["last_error"])

        cube._wait_for = Mock(return_value=b"10,0,20")
        cube._send_radio_command(b"packet", "test command")
        self.assertEqual(cube.radio_state["status"], 0)
        self.assertIsNone(cube.radio_state["last_error"])


if __name__ == "__main__":
    unittest.main()
