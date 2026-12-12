import importlib.util
from pathlib import Path
import unittest


_NAMING_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "max_cube_manager"
    / "naming.py"
)
_NAMING_SPEC = importlib.util.spec_from_file_location("max_cube_naming", _NAMING_PATH)
if _NAMING_SPEC is None or _NAMING_SPEC.loader is None:
    raise ImportError(f"Unable to load naming helper from {_NAMING_PATH}")
_NAMING_MODULE = importlib.util.module_from_spec(_NAMING_SPEC)
_NAMING_SPEC.loader.exec_module(_NAMING_MODULE)
thermostat_names = _NAMING_MODULE.thermostat_names


class ThermostatNamingTests(unittest.TestCase):
    def test_room_qualified_entity_name_uses_a_space(self):
        device_name, entity_name = thermostat_names(
            {"address": "1A6878", "name": "okno lewe", "room_id": 19},
            {19: "salon"},
        )

        self.assertEqual(device_name, "okno lewe")
        self.assertEqual(entity_name, "salon okno lewe")
