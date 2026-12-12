import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from . import max as max_cli


class MaxCliTests(unittest.TestCase):
    def test_short_list_outputs_room_and_thermostat_identifiers(self):
        cube = MagicMock()
        cube.__enter__.return_value = cube
        cube.snapshot.return_value = {
            "rooms": [{"id": 19, "name": "salon"}],
            "thermostats": [
                {
                    "address": "1A6878",
                    "name": "okno lewe",
                    "room_id": 19,
                    "status": {"target_temperature": 20.0},
                },
                {
                    "address": "ABC123",
                    "name": "unassigned",
                    "room_id": 0,
                    "status": {"target_temperature": 18.0},
                },
            ],
        }
        output = io.StringIO()

        with patch.object(max_cli, "CubeClient", return_value=cube):
            with redirect_stdout(output):
                result = max_cli.main(["--host", "192.0.2.1", "--short-list"])

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            [
                {
                    "room_name": "salon",
                    "room_id": 19,
                    "thermostat_name": "okno lewe",
                    "address": "1A6878",
                },
                {
                    "room_name": None,
                    "room_id": 0,
                    "thermostat_name": "unassigned",
                    "address": "ABC123",
                },
            ],
        )


if __name__ == "__main__":
    unittest.main()
