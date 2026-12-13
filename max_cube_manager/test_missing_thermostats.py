import importlib.util
from pathlib import Path
import unittest


_TRACKER_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "max_cube_manager"
    / "maintenance.py"
)
_TRACKER_SPEC = importlib.util.spec_from_file_location(
    "max_cube_maintenance",
    _TRACKER_PATH,
)
if _TRACKER_SPEC is None or _TRACKER_SPEC.loader is None:
    raise ImportError(f"Unable to load maintenance tracker from {_TRACKER_PATH}")
_TRACKER_MODULE = importlib.util.module_from_spec(_TRACKER_SPEC)
_TRACKER_SPEC.loader.exec_module(_TRACKER_MODULE)
MissingThermostatTracker = _TRACKER_MODULE.MissingThermostatTracker
thermostat_error_state = _TRACKER_MODULE.thermostat_error_state
thermostat_availability = _TRACKER_MODULE.thermostat_availability


class MissingThermostatTrackerTests(unittest.TestCase):
    def test_device_is_added_after_three_successful_missing_refreshes(self):
        tracker = MissingThermostatTracker()
        registered = {"1A6878": "okno lewe"}

        self.assertEqual(tracker.update(registered, set()), ([], []))
        self.assertEqual(tracker.update(registered, set()), ([], []))
        newly_missing, recovered = tracker.update(registered, set())

        self.assertEqual(
            newly_missing,
            [{
                "address": "1A6878",
                "name": "okno lewe",
                "reason": "not reported by Cube",
            }],
        )
        self.assertEqual(recovered, [])
        self.assertEqual(tracker.devices, {"1A6878": newly_missing[0]})
        self.assertEqual(tracker.update(registered, set()), ([], []))

    def test_reappearing_device_is_removed_from_maintenance_list(self):
        tracker = MissingThermostatTracker()
        registered = {"1A6878": "okno lewe"}
        for _ in range(3):
            tracker.update(registered, set())

        newly_missing, recovered = tracker.update(registered, {"1A6878"})

        self.assertEqual(newly_missing, [])
        self.assertEqual(recovered, ["1A6878"])
        self.assertEqual(tracker.devices, {})

    def test_present_refresh_resets_missing_confirmation_count(self):
        tracker = MissingThermostatTracker()
        registered = {"1A6878": "okno lewe"}

        tracker.update(registered, set())
        tracker.update(registered, set())
        self.assertEqual(tracker.update(registered, {"1A6878"}), ([], []))
        tracker.update(registered, set())
        tracker.update(registered, set())

        self.assertEqual(tracker.devices, {})
        newly_missing, _ = tracker.update(registered, set())
        self.assertEqual(
            newly_missing,
            [{
                "address": "1A6878",
                "name": "okno lewe",
                "reason": "not reported by Cube",
            }],
        )

    def test_confirmed_maintenance_devices_can_be_restored(self):
        device = {
            "address": "1A6878",
            "name": "okno lewe",
            "reason": "radio link error",
        }
        tracker = MissingThermostatTracker([device])

        self.assertEqual(tracker.devices, {"1A6878": device})
        self.assertEqual(tracker.update({"1A6878": "okno lewe"}, set()), ([], []))

    def test_restored_device_is_removed_even_if_entity_was_deleted(self):
        device = {"address": "1A6878", "name": "okno lewe"}
        tracker = MissingThermostatTracker([device])

        self.assertEqual(tracker.update({}, {"1A6878"}), ([], ["1A6878"]))
        self.assertEqual(tracker.devices, {})

    def test_radio_link_error_counts_as_unavailable(self):
        available, reasons = thermostat_availability([
            {
                "address": "1A6878",
                "type_code": 1,
                "status": {"link_error": True},
            },
            {
                "address": "19EF41",
                "type_code": 2,
                "status": {"link_error": False},
            },
        ])

        self.assertEqual(available, {"19EF41"})
        self.assertEqual(reasons, {"1A6878": "radio link error"})
        tracker = MissingThermostatTracker()
        registered = {"1A6878": "okno lewe"}
        for _ in range(2):
            tracker.update(registered, available, reasons)
        newly_missing, _ = tracker.update(registered, available, reasons)
        self.assertEqual(newly_missing[0]["reason"], "radio link error")

    def test_status_without_link_flag_does_not_mark_device_unavailable(self):
        available, reasons = thermostat_availability([
            {"address": "1A6878", "type_code": 1, "status": {}},
        ])

        self.assertEqual(available, {"1A6878"})
        self.assertEqual(reasons, {})

    def test_missing_thermostat_is_a_problem_after_maintenance_confirmation(self):
        tracker = MissingThermostatTracker()
        registered = {"1A6878": "okno lewe"}

        for _ in range(2):
            tracker.update(registered, set())
            self.assertIsNone(
                thermostat_error_state(None, "1A6878", list(tracker.devices.values()))
            )

        tracker.update(registered, set())
        self.assertIs(
            thermostat_error_state(
                None,
                "1a6878",
                list(tracker.devices.values()),
            ),
            True,
        )

    def test_present_thermostat_error_uses_cube_status_flag(self):
        self.assertIs(
            thermostat_error_state(
                {"status": {"device_error": True}},
                "1A6878",
                [],
            ),
            True,
        )
        self.assertIs(
            thermostat_error_state(
                {"status": {"device_error": False}},
                "1A6878",
                [],
            ),
            False,
        )
