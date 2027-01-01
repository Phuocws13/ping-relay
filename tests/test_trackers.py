from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from ping_relay.config import ConfigError, _validate_trackers
from ping_relay.dashboard import (
    _collect_history_once,
    _dashboard_settings_document,
    _dashboard_status_payload,
    _load_dashboard_settings,
    _save_dashboard_settings,
    _validate_settings_update,
)
from ping_relay.history import read_location_history
from ping_relay.trackers import (
    ensure_tracker_storage_safe,
    get_tracker,
    list_trackers,
    tracker_config,
    tracker_history_path,
    validate_tracker_id,
)


def base_config():
    return {
        "device": {"name": "Main tracker"},
        "timezone": "Asia/Ho_Chi_Minh",
        "location": {
            "provider": "json_file",
            "file": "data/current_location.json",
            "max_age_minutes": 360,
            "stale_policy": "warn",
            "coordinate_precision": 6,
        },
        "email": {
            "sender": "sender@gmail.com",
            "recipients": ["recipient@gmail.com"],
            "subject": "PingRelay Location — {device_name}",
        },
        "dashboard": {
            "refresh_seconds": 30,
            "history_enabled": False,
            "history_retention_days": 7,
            "location_history_file": "data/location_history.jsonl",
        },
        "smtp": {"host": "smtp.gmail.com", "port": 587, "security": "starttls"},
        "webhook": {"enabled": True, "bind": "127.0.0.1", "port": 8787},
        "logging": {"level": "INFO", "file": "logs/test.log"},
    }


def multi_config():
    config = base_config()
    config["trackers"] = [
        {
            "id": "default", "name": "Main tracker", "provider": "json_file",
            "file": "data/current_location.json", "enabled": True,
        },
        {
            "id": "spare", "name": "Spare tracker", "provider": "json_file",
            "file": "data/trackers/spare/current_location.json", "enabled": True,
            "max_age_minutes": 60, "stale_policy": "block",
        },
    ]
    return config


class TrackerRegistryTests(unittest.TestCase):
    def test_legacy_config_is_exposed_as_default_without_migration(self):
        config = base_config()
        trackers = list_trackers(config)
        self.assertEqual(len(trackers), 1)
        self.assertEqual(trackers[0]["id"], "default")
        self.assertEqual(trackers[0]["name"], "Main tracker")
        self.assertEqual(trackers[0]["file"], "data/current_location.json")
        self.assertEqual(get_tracker(config)["id"], "default")
        self.assertNotIn("trackers", config)

    def test_tracker_ids_are_stable_and_checked(self):
        self.assertTrue(validate_tracker_id("family-phone_2"))
        for value in ("", "UpperCase", "../escape", "with space", "x" * 33):
            self.assertFalse(validate_tracker_id(value))

    def test_multi_tracker_settings_are_scoped_without_mutating_the_original(self):
        config = multi_config()
        main = tracker_config(config, "default")
        spare = tracker_config(config, "spare")
        self.assertEqual(main["device"]["name"], "Main tracker")
        self.assertEqual(spare["device"]["name"], "Spare tracker")
        self.assertEqual(spare["location"]["max_age_minutes"], 60)
        self.assertEqual(spare["location"]["stale_policy"], "block")
        self.assertEqual(config["device"]["name"], "Main tracker")

    def test_unknown_disabled_and_all_disabled_trackers_are_rejected(self):
        config = multi_config()
        config["trackers"][1]["enabled"] = False
        self.assertEqual(get_tracker(config)["id"], "default")
        with self.assertRaises(ValueError):
            get_tracker(config, "spare")
        with self.assertRaises(ValueError):
            get_tracker(config, "missing")
        config["trackers"][0]["enabled"] = False
        with self.assertRaises(ValueError):
            get_tracker(config)

    def test_tracker_history_paths_are_isolated_and_default_is_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = multi_config()
            self.assertEqual(
                tracker_history_path(root, config, "default"),
                (root / "data/location_history.jsonl").resolve(),
            )
            self.assertEqual(
                tracker_history_path(root, config, "spare"),
                (root / "data/trackers/spare/location_history.jsonl").resolve(),
            )

    def test_config_validation_rejects_duplicate_ids_and_shared_sources(self):
        config = multi_config()
        config["trackers"][1]["id"] = "default"
        with self.assertRaises(ConfigError):
            _validate_trackers(config)
        config = multi_config()
        config["trackers"][1]["file"] = "data/current_location.json"
        with self.assertRaises(ConfigError):
            _validate_trackers(config)

    def test_config_validation_rejects_traversal_invalid_values_and_disabled_all(self):
        config = multi_config()
        config["trackers"][1]["file"] = "data/trackers/spare/../../outside.json"
        with self.assertRaises(ConfigError):
            _validate_trackers(config)
        config = multi_config()
        config["trackers"][1]["coordinate_precision"] = 9
        with self.assertRaises(ConfigError):
            _validate_trackers(config)
        config = multi_config()
        for item in config["trackers"]:
            item["enabled"] = False
        with self.assertRaises(ConfigError):
            _validate_trackers(config)

    def test_secondary_tracker_storage_rejects_symlinked_directories(self):
        if not hasattr(os, "symlink"):
            self.skipTest("Symlinks are not available on this platform")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            outside = root / "outside"
            outside.mkdir()
            tracker_parent = root / "data/trackers"
            tracker_parent.mkdir(parents=True)
            try:
                os.symlink(outside, tracker_parent / "spare", target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"Cannot create symlink in this environment: {exc}")
            with self.assertRaisesRegex(ValueError, "symbolic links"):
                ensure_tracker_storage_safe(root, multi_config(), "spare")

    def test_config_validation_limits_tracker_count(self):
        config = base_config()
        config["trackers"] = [
            {
                "id": f"t{index}",
                "name": f"Tracker {index}",
                "provider": "json_file",
                "file": f"data/trackers/t{index}/current_location.json",
            }
            for index in range(17)
        ]
        with self.assertRaises(ConfigError):
            _validate_trackers(config)

    def test_selected_tracker_status_includes_every_enabled_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data/trackers/spare").mkdir(parents=True)
            now = datetime.now(timezone.utc).isoformat()
            (root / "data/current_location.json").write_text(json.dumps({
                "device_name": "Main tracker", "latitude": 10.1, "longitude": 106.1,
                "last_reported_at": now, "source": "main fixture",
            }), encoding="utf-8")
            (root / "data/trackers/spare/current_location.json").write_text(json.dumps({
                "device_name": "Spare tracker", "latitude": 10.2, "longitude": 106.2,
                "last_reported_at": now, "source": "spare fixture",
            }), encoding="utf-8")
            result = _dashboard_status_payload(multi_config(), root, "spare")
            self.assertEqual(result["active_tracker_id"], "spare")
            self.assertEqual(result["device_name"], "Spare tracker")
            self.assertEqual(result["location"]["report"]["coordinates"], "10.200000, 106.200000")
            self.assertEqual([item["id"] for item in result["trackers"]], ["default", "spare"])
            self.assertEqual(result["trackers"][0]["location"]["report"]["coordinates"], "10.100000, 106.100000")

    def test_history_collection_writes_each_tracker_to_its_own_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data/trackers/spare").mkdir(parents=True)
            now = datetime.now(timezone.utc).isoformat()
            for relative, lat, lon in (
                ("data/current_location.json", 10.1, 106.1),
                ("data/trackers/spare/current_location.json", 10.2, 106.2),
            ):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({
                    "latitude": lat, "longitude": lon, "last_reported_at": now,
                    "source": relative,
                }), encoding="utf-8")
            config = multi_config()
            config["dashboard"]["history_enabled"] = True
            _collect_history_once(config, root, root / "data/location_history.jsonl", __import__("threading").Lock(), logging.getLogger("test"))
            main_history = tracker_history_path(root, config, "default")
            spare_history = tracker_history_path(root, config, "spare")
            self.assertEqual(len(read_location_history(main_history)), 1)
            self.assertEqual(len(read_location_history(spare_history)), 1)
            self.assertNotEqual(
                read_location_history(main_history)[0]["longitude"],
                read_location_history(spare_history)[0]["longitude"],
            )

    def test_tracker_settings_reject_newlines_and_invalid_subject_placeholders(self):
        config = multi_config()
        with self.assertRaises(ValueError):
            _validate_settings_update(config, {"device_name": "Spare\ntracker"}, "spare")
        with self.assertRaises(ValueError):
            _validate_settings_update(config, {"subject": "Bad {unknown}"}, "spare")

    def test_dashboard_settings_round_trip_preserves_each_trackers_preferences(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = multi_config()
            updated = _validate_settings_update(
                config, {"device_name": "Spare at home", "max_age_minutes": 45, "stale_policy": "warn"}, "spare"
            )
            self.assertEqual(updated["trackers"][1]["name"], "Spare at home")
            self.assertEqual(updated["trackers"][1]["max_age_minutes"], 45)
            self.assertEqual(updated["trackers"][0]["name"], "Main tracker")
            settings_path = root / "data/dashboard_settings.json"
            _save_dashboard_settings(settings_path, _dashboard_settings_document(updated))
            loaded = _load_dashboard_settings(config, settings_path, logging.getLogger("test"))
            self.assertEqual(loaded["trackers"][1]["name"], "Spare at home")
            self.assertEqual(loaded["trackers"][1]["max_age_minutes"], 45)
            self.assertEqual(loaded["trackers"][0]["name"], "Main tracker")

    def test_disabled_tracker_settings_survive_another_tracker_save(self):
        config = multi_config()
        config["trackers"][1]["enabled"] = False
        config["trackers"][1]["name"] = "Current disabled name"
        saved = _dashboard_settings_document(config)
        saved["tracker_settings"]["spare"]["device_name"] = "Saved disabled name"
        saved["tracker_settings"]["spare"]["max_age_minutes"] = 45
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            _save_dashboard_settings(path, saved)
            loaded = _load_dashboard_settings(config, path, logging.getLogger("test"))
            self.assertEqual(loaded["trackers"][1]["name"], "Saved disabled name")
            self.assertEqual(loaded["trackers"][1]["max_age_minutes"], 45)
            self.assertFalse(loaded["trackers"][1]["enabled"])

    def test_legacy_settings_file_still_loads_for_default_tracker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            settings_path = root / "settings.json"
            settings_path.write_text(json.dumps({"device_name": "Renamed main", "max_age_minutes": 120}), encoding="utf-8")
            loaded = _load_dashboard_settings(base_config(), settings_path, logging.getLogger("test"))
            self.assertEqual(loaded["device"]["name"], "Renamed main")
            self.assertEqual(loaded["location"]["max_age_minutes"], 120)


if __name__ == "__main__":
    unittest.main()