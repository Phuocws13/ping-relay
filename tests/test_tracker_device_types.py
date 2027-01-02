from __future__ import annotations

import unittest

from ping_relay.config import ConfigError, _validate_trackers
from ping_relay.trackers import list_trackers


def base_config():
    return {
        "device": {"name": "Main tracker"},
        "location": {"provider": "json_file", "file": "data/current_location.json",
                     "max_age_minutes": 360, "stale_policy": "warn", "coordinate_precision": 6},
    }


class TrackerDeviceTypeTests(unittest.TestCase):
    def test_legacy_single_tracker_defaults_to_generic_find_my_accessory(self):
        self.assertEqual(list_trackers(base_config())[0]["device_type"], "find_my_accessory")

    def test_airtag_and_finetrack_profiles_are_valid(self):
        config = base_config()
        config["trackers"] = [
            {"id": "airtag", "name": "Keys", "device_type": "apple_airtag", "file": "data/trackers/airtag/current_location.json"},
            {"id": "finetrack", "name": "Bag", "device_type": "ugreen_finetrack", "file": "data/trackers/finetrack/current_location.json"},
        ]
        _validate_trackers(config)
        self.assertEqual([x["device_type"] for x in list_trackers(config)], ["apple_airtag", "ugreen_finetrack"])

    def test_unknown_device_type_is_rejected(self):
        config = base_config()
        config["trackers"] = [{"id": "main", "name": "Main", "device_type": "unsupported", "file": "data/trackers/main/current_location.json"}]
        with self.assertRaisesRegex(ConfigError, "device_type"):
            _validate_trackers(config)

    def test_omitted_type_in_explicit_registry_uses_generic_default(self):
        config = base_config()
        config["trackers"] = [{"id": "main", "name": "Main", "file": "data/trackers/main/current_location.json"}]
        _validate_trackers(config)
        self.assertEqual(list_trackers(config)[0]["device_type"], "find_my_accessory")


if __name__ == "__main__":
    unittest.main()
