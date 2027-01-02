from __future__ import annotations

import base64
import hashlib
import json
import logging
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from zoneinfo import ZoneInfo

from ping_relay.history import read_location_history
from ping_relay.backups import create_backup
from ping_relay.dashboard import (
    _append_activity,
    _backup_collection_worker,
    _collect_history_once,
    _dashboard_settings_document,
    _dashboard_status_payload,
    _format_report,
    _load_dashboard_settings,
    _public_settings,
    _read_activity,
    _save_dashboard_settings,
    _validate_settings_update,
    _BoundedThreadingHTTPServer,
    _check_login_password,
    _reserve_login_attempt,
    hash_dashboard_password,
    verify_dashboard_password,
    _history_date_window,
    _geofence_date_window,
)


def sample_config() -> dict:
    return {
        "device": {"name": "Apple Find My tracker (45297 / CM816)"},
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
        "smtp": {"host": "smtp.gmail.com", "port": 587, "security": "starttls"},
        "webhook": {"enabled": True, "bind": "127.0.0.1", "port": 8787, "path": "/send"},
        "dashboard": {"refresh_seconds": 30, "history_enabled": False, "history_retention_days": 7},
        "logging": {"level": "INFO", "file": "logs/test.log"},
    }


class DashboardTests(unittest.TestCase):
    def test_dashboard_password_hash_is_salted_and_verifies(self):
        password = "correct horse battery staple 2027"
        first = hash_dashboard_password(password)
        second = hash_dashboard_password(password)
        self.assertNotEqual(first, second, "each password hash must use a fresh salt")
        self.assertTrue(verify_dashboard_password(password, first))
        self.assertFalse(verify_dashboard_password("wrong password", first))
        self.assertFalse(verify_dashboard_password(password, "not-a-valid-hash"))

    def test_password_hash_uses_600k_iterations_and_keeps_legacy_hashes_valid(self):
        password = "correct horse battery staple 2027"
        current = hash_dashboard_password(password)
        self.assertEqual(int(current.split("$")[1]), 600_000)
        self.assertTrue(verify_dashboard_password(password, current))

        salt = b"legacy-dashboard-salt"
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
        salt_text = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
        digest_text = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        legacy = "pbkdf2_sha256$310000$" + salt_text + "$" + digest_text
        self.assertTrue(verify_dashboard_password(password, legacy))

    def test_login_attempts_are_reserved_and_rate_limited_per_client(self):
        shared = {"lock": threading.RLock(), "login_failures": {}}
        start = 10_000.0
        for offset in range(5):
            self.assertIsNone(_reserve_login_attempt(shared, "100.100.0.1", start + offset))
        retry_after = _reserve_login_attempt(shared, "100.100.0.1", start + 5)
        self.assertIsNotNone(retry_after)
        self.assertGreater(retry_after, 0)
        self.assertIsNone(_reserve_login_attempt(shared, "100.100.0.1", start + 305))

        for index in range(140):
            _reserve_login_attempt(shared, f"100.100.0.{index + 2}", start + 1_000 + index)
        self.assertLessEqual(len(shared["login_failures"]), 128)
        self.assertIn("100.100.0.141", shared["login_failures"])

    def test_password_checks_are_serialized_separately_from_dashboard_state(self):
        shared = {"password_check_lock": threading.Lock()}
        active = 0
        maximum_active = 0
        state_lock = threading.Lock()
        first_entered = threading.Event()
        release_first = threading.Event()
        second_entered = threading.Event()
        calls = 0

        def slow_verify(_password, _encoded):
            nonlocal active, maximum_active, calls
            with state_lock:
                calls += 1
                active += 1
                maximum_active = max(maximum_active, active)
                if calls == 1:
                    first_entered.set()
                else:
                    second_entered.set()
            release_first.wait(1)
            with state_lock:
                active -= 1
            return True

        results = []
        with patch("ping_relay.dashboard.verify_dashboard_password", side_effect=slow_verify):
            first = threading.Thread(target=lambda: results.append(_check_login_password(shared, "password", "hash")))
            second = threading.Thread(target=lambda: results.append(_check_login_password(shared, "password", "hash")))
            first.start()
            self.assertTrue(first_entered.wait(1))
            second.start()
            self.assertFalse(second_entered.wait(0.05))
            release_first.set()
            first.join(1)
            second.join(1)

        self.assertEqual(maximum_active, 1)
        self.assertEqual(results, [True, True])

    def test_dashboard_http_server_limits_workers_and_sets_socket_timeout(self):
        server = _BoundedThreadingHTTPServer(
            ("127.0.0.1", 0), BaseHTTPRequestHandler, max_workers=1
        )
        client = None
        accepted = None
        server_side = peer = None
        slot_held = False
        try:
            self.assertEqual(server.max_workers, 1)
            self.assertEqual(server.request_queue_size, 16)
            client = socket.create_connection(server.server_address, timeout=1)
            accepted, _ = server.get_request()
            self.assertEqual(accepted.gettimeout(), server.request_timeout_seconds)
            server.shutdown_request(accepted)
            accepted = None

            self.assertTrue(server._worker_slots.acquire(blocking=False))
            slot_held = True
            server_side, peer = socket.socketpair()
            server.process_request(server_side, ("127.0.0.1", 12345))
            server_side = None
            response = peer.recv(1024)
            self.assertIn(b"503 Service Unavailable", response)
            self.assertIn(b"Retry-After: 2", response)
            self.assertIn(b"server_busy", response)
        finally:
            if slot_held:
                server._worker_slots.release()
            if accepted is not None:
                server.shutdown_request(accepted)
            if server_side is not None:
                server_side.close()
            if peer is not None:
                peer.close()
            if client is not None:
                client.close()
            server.server_close()

    def test_dashboard_password_hash_rejects_short_password(self):
        with self.assertRaises(ValueError):
            hash_dashboard_password("too-short")

    def test_settings_update_accepts_safe_values(self):
        config = sample_config()
        updated = _validate_settings_update(config, {
            "max_age_minutes": 90,
            "stale_policy": "block",
            "coordinate_precision": 5,
            "refresh_seconds": 60,
            "recipients": ["first@gmail.com", "second@gmail.com"],
            "subject": "Tracker report — {device_name}",
        })
        self.assertEqual(updated["location"]["max_age_minutes"], 90)
        self.assertEqual(updated["location"]["stale_policy"], "block")
        self.assertEqual(updated["location"]["coordinate_precision"], 5)
        self.assertEqual(updated["dashboard"]["refresh_seconds"], 60)
        self.assertEqual(updated["email"]["recipients"], ["first@gmail.com", "second@gmail.com"])
        self.assertEqual(config["location"]["max_age_minutes"], 360, "update must not mutate original config")

    def test_settings_update_accepts_device_timezone_and_map_preferences(self):
        config = sample_config()
        updated = _validate_settings_update(config, {
            "device_name": "PingRelay test tracker",
            "timezone": "Asia/Ho_Chi_Minh",
            "map_zoom": 17,
        })
        self.assertEqual(updated["device"]["name"], "PingRelay test tracker")
        self.assertEqual(updated["timezone"], "Asia/Ho_Chi_Minh")
        self.assertEqual(updated["dashboard"]["map_zoom"], 17)
        self.assertEqual(config["device"]["name"], "Apple Find My tracker (45297 / CM816)")

    def test_history_settings_are_opt_in_and_validate_retention(self):
        config = sample_config()
        self.assertFalse(_public_settings(config)["history_enabled"])
        self.assertEqual(_public_settings(config)["history_retention_days"], 7)
        updated = _validate_settings_update(config, {"history_enabled": True, "history_retention_days": 3})
        self.assertTrue(updated["dashboard"]["history_enabled"])
        self.assertEqual(updated["dashboard"]["history_retention_days"], 3)
        with self.assertRaises(ValueError):
            _validate_settings_update(config, {"history_enabled": 1})
        with self.assertRaises(ValueError):
            _validate_settings_update(config, {"history_retention_days": 30})

    def test_background_history_collection_runs_without_dashboard_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            report_time = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
            (root / "data" / "current_location.json").write_text(json.dumps({
                "device_name": "Apple Find My tracker (45297 / CM816)",
                "latitude": 10.123456,
                "longitude": 106.654321,
                "last_reported_at": report_time.isoformat(),
                "source": "test fixture",
            }), encoding="utf-8")
            config = sample_config()
            config["dashboard"]["history_enabled"] = True
            history_path = root / "data" / "location_history.jsonl"

            lock = __import__("threading").Lock()
            _collect_history_once(config, root, history_path, lock, logging.getLogger("test"))
            _collect_history_once(config, root, history_path, lock, logging.getLogger("test"))

            entries = read_location_history(history_path)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["latitude"], 10.123456)
            self.assertEqual(entries[0]["source"], "test fixture")

    def test_background_history_collection_skips_disabled_and_test_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            test_time = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
            live_path = root / "data" / "current_location.json"
            history_path = root / "data" / "location_history.jsonl"
            live_path.write_text(json.dumps({
                "latitude": 0.0,
                "longitude": 0.0,
                "last_reported_at": test_time.isoformat(),
                "source": "SIMULATED TEST DATA",
                "is_test": True,
            }), encoding="utf-8")
            config = sample_config()
            lock = __import__("threading").Lock()

            _collect_history_once(config, root, history_path, lock, logging.getLogger("test"))
            self.assertFalse(history_path.exists())

            config["dashboard"]["history_enabled"] = True
            _collect_history_once(config, root, history_path, lock, logging.getLogger("test"))
            self.assertFalse(history_path.exists())

    def test_geofences_are_collected_without_enabling_location_history(self):
        from ping_relay.geofences import load_geofences, geofence_state_path, geofences_path, save_geofences

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "data"
            data.mkdir()
            config = sample_config()
            config["dashboard"]["history_enabled"] = False
            zone = {
                "id": "home", "name": "Home", "type": "circle", "tracker_id": "default",
                "center": {"latitude": 10.0, "longitude": 106.0}, "radius_meters": 100,
                "enabled": True, "notify_on_entry": True, "notify_on_exit": True, "email_enabled": False,
            }
            save_geofences(geofences_path(root), [zone])
            now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
            source = data / "current_location.json"
            source.write_text(json.dumps({
                "latitude": 10.01, "longitude": 106.01,
                "last_reported_at": (now - timedelta(minutes=5)).isoformat(),
                "source": "test fixture",
            }), encoding="utf-8")
            lock = threading.Lock()
            logger = logging.getLogger("test-geofences")
            _collect_history_once(config, root, root / "data" / "location_history.jsonl", lock, logger)
            source.write_text(json.dumps({
                "latitude": 10.0, "longitude": 106.0,
                "last_reported_at": (now - timedelta(minutes=1)).isoformat(),
                "source": "test fixture",
            }), encoding="utf-8")
            _collect_history_once(config, root, root / "data" / "location_history.jsonl", lock, logger)
            state = json.loads(geofence_state_path(root).read_text(encoding="utf-8"))
            self.assertEqual([event["event"] for event in state["events"]], ["entry"])
            self.assertFalse((data / "location_history.jsonl").exists())
            activities = _read_activity(data / "dashboard_activity.jsonl")
            self.assertTrue(any("entered Home" in item["title"] for item in activities))
            self.assertNotIn("latitude", json.dumps(activities))
            self.assertEqual(load_geofences(geofences_path(root))[0]["id"], "home")

    def test_test_report_is_visible_but_never_sendable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            (root / "data" / "current_location.json").write_text(json.dumps({
                "latitude": 0.0, "longitude": 0.0,
                "last_reported_at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(),
                "source": "SIMULATED TEST DATA", "is_test": True,
            }), encoding="utf-8")
            result = _format_report(sample_config(), root)
            self.assertEqual(result["state"], "test")
            self.assertFalse(result["can_send"])
            self.assertTrue(result["report"]["is_test"])

    def test_history_date_window_uses_configured_timezone_and_inclusive_end(self):
        zone = ZoneInfo("Asia/Ho_Chi_Minh")
        start_day, end_day, start_time, end_time = _history_date_window(
            {"from": ["2027-01-01"], "to": ["2027-01-02"]}, zone, 7
        )
        self.assertEqual(start_day.isoformat(), "2027-01-01")
        self.assertEqual(end_day.isoformat(), "2027-01-02")
        self.assertEqual(start_time.isoformat(), "2027-01-01T00:00:00+07:00")
        self.assertEqual(end_time.isoformat(), "2027-01-03T00:00:00+07:00")

    def test_geofence_date_window_defaults_to_last_30_days(self):
        zone = ZoneInfo("Asia/Ho_Chi_Minh")
        start_day, end_day, start_time, end_time = _geofence_date_window({}, zone)
        self.assertEqual((end_day - start_day).days, 29)
        self.assertEqual(start_time.hour, 0)
        self.assertEqual(end_time.date(), end_day + timedelta(days=1))

    def test_geofence_date_window_rejects_reversed_dates(self):
        with self.assertRaises(ValueError):
            _geofence_date_window(
                {"from": ["2027-01-03"], "to": ["2027-01-02"]},
                ZoneInfo("Asia/Ho_Chi_Minh"),
            )

    def test_history_date_window_rejects_reversed_dates(self):
        with self.assertRaises(ValueError):
            _history_date_window(
                {"from": ["2027-01-03"], "to": ["2027-01-02"]},
                ZoneInfo("Asia/Ho_Chi_Minh"), 7,
            )

    def test_settings_rejects_unknown_timezone(self):
        with self.assertRaises(ValueError):
            _validate_settings_update(sample_config(), {"timezone": "Mars/Olympus"})

    def test_settings_rejects_invalid_map_zoom(self):
        with self.assertRaises(ValueError):
            _validate_settings_update(sample_config(), {"map_zoom": 25})

    def test_settings_rejects_invalid_age(self):
        with self.assertRaises(ValueError):
            _validate_settings_update(sample_config(), {"max_age_minutes": 0})

    def test_settings_rejects_header_injection_subject(self):
        with self.assertRaises(ValueError):
            _validate_settings_update(sample_config(), {"subject": "Hello\r\nBcc: attacker@example.com"})

    def test_settings_rejects_placeholder_recipient(self):
        with self.assertRaises(ValueError):
            _validate_settings_update(sample_config(), {"recipients": ["user@example.com"]})

    def test_dashboard_settings_persist_separately_from_main_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            main_config = root / "config.json"
            main_config.write_text(json.dumps(sample_config()), encoding="utf-8")
            settings_path = root / "data" / "dashboard_settings.json"
            _save_dashboard_settings(settings_path, {
                "max_age_minutes": 120,
                "stale_policy": "block",
                "coordinate_precision": 5,
                "refresh_seconds": 60,
                "recipients": ["new-recipient@gmail.com"],
                "subject": "Updated — {device_name}",
            })
            loaded = _load_dashboard_settings(sample_config(), settings_path, logging.getLogger("test"))
            self.assertEqual(loaded["location"]["max_age_minutes"], 120)
            self.assertEqual(loaded["location"]["stale_policy"], "block")
            self.assertEqual(loaded["email"]["recipients"], ["new-recipient@gmail.com"])
            self.assertEqual(json.loads(main_config.read_text(encoding="utf-8"))["location"]["max_age_minutes"], 360)

    def test_status_waits_for_location_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = _format_report(sample_config(), root)
            self.assertEqual(result["state"], "waiting")
            self.assertIsNone(result["report"])
            self.assertFalse(result["can_send"])

    def test_status_marks_corrupt_location_file_unavailable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            (root / "data" / "current_location.json").write_text("{bad json", encoding="utf-8")
            result = _format_report(sample_config(), root)
            self.assertEqual(result["state"], "unavailable")
            self.assertIsNone(result["report"])
            self.assertFalse(result["can_send"])
            self.assertIn("invalid JSON", result["message"])

    def test_status_formats_real_report_and_google_maps_link(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
            (root / "data" / "current_location.json").write_text(json.dumps({
                "device_name": "Apple Find My tracker (45297 / CM816)",
                "latitude": 10.123456,
                "longitude": 106.654321,
                "last_reported_at": now.isoformat(),
                "source": "test fixture",
            }), encoding="utf-8")
            result = _format_report(sample_config(), root)
            self.assertEqual(result["state"], "available")
            self.assertTrue(result["can_send"])
            self.assertEqual(result["report"]["coordinates"], "10.123456, 106.654321")
            self.assertEqual(result["report"]["map_url"], "https://www.google.com/maps?q=10.123456,106.654321")

    def test_status_disables_send_for_stale_block_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            old = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")) - timedelta(days=2)
            (root / "data" / "current_location.json").write_text(json.dumps({
                "latitude": 10.0,
                "longitude": 106.0,
                "last_reported_at": old.isoformat(),
                "source": "test fixture",
            }), encoding="utf-8")
            config = sample_config()
            config["location"].update({"max_age_minutes": 60, "stale_policy": "block"})
            result = _format_report(config, root)
            self.assertEqual(result["state"], "stale")
            self.assertFalse(result["can_send"])
            self.assertIsNotNone(result["blocked_reason"])

    def test_settings_rejects_unknown_fields(self):
        with self.assertRaises(ValueError):
            _validate_settings_update(sample_config(), {"smtp_password": "not-allowed"})

    def test_diagnostics_snapshot_reports_runtime_and_safe_service_state(self):
        from unittest.mock import patch
        import time
        from ping_relay.dashboard import _diagnostics_snapshot

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            (root / "logs").mkdir()
            (root / "data" / "current_location.json").write_text("{}", encoding="utf-8")
            with patch.dict("os.environ", {"SMTP_PASSWORD": "", "SMTP_USERNAME": ""}, clear=False):
                result = _diagnostics_snapshot(
                    sample_config(), root,
                    service_started_at="2027-01-01T10:00:00+07:00",
                    service_started_monotonic=time.monotonic() - 120,
                    last_provider_check={
                        "checked_at": "2027-01-01T10:01:00+07:00",
                        "state": "waiting",
                        "message": "No report yet",
                        "last_reported_at": "",
                        "report_age_text": "",
                    },
                    last_email_attempt={"timestamp": "", "state": "sent", "detail": "Delivered."},
                    history_worker_running=False,
                )
            self.assertEqual(result["service"]["state"], "online")
            self.assertGreaterEqual(result["service"]["uptime_seconds"], 120)
            self.assertEqual(result["provider"]["label"], "JSON file bridge")
            self.assertEqual(result["provider"]["file_state"], "readable")
            self.assertEqual(result["provider"]["state"], "waiting")
            self.assertEqual(result["email"]["state"], "needs_setup")
            self.assertEqual(result["storage"]["data_directory"], "writable")
            self.assertEqual(result["network"]["state"], "loopback")
            self.assertEqual(result["history"]["state"], "disabled")
            serialized = json.dumps(result)
            self.assertNotIn("latitude", serialized)
            self.assertNotIn("longitude", serialized)
            self.assertNotIn("password", serialized.lower())

    def test_diagnostics_marks_find_my_provider_as_not_implemented(self):
        import time
        from ping_relay.dashboard import _diagnostics_snapshot

        config = sample_config()
        config["location"]["provider"] = "findmy"
        with tempfile.TemporaryDirectory() as temp:
            result = _diagnostics_snapshot(
                config, Path(temp),
                service_started_at="2027-01-01T10:00:00+07:00",
                service_started_monotonic=time.monotonic(),
                last_provider_check=None,
                last_email_attempt=None,
                history_worker_running=False,
            )
        self.assertEqual(result["provider"]["adapter_state"], "not_implemented")
        self.assertEqual(result["provider"]["state"], "not_implemented")
        self.assertIn("45297 / CM816", result["provider"]["message"])
        readiness = result["findmy_readiness"]
        self.assertFalse(readiness["authentication_attempted"])
        self.assertFalse(readiness["network_checked"])
        self.assertFalse(readiness["adapter_enabled"])
        self.assertEqual(readiness["account_session_state"], "Not inspected")
        self.assertEqual(readiness["accessory_key_state"], "Not inspected")
        self.assertNotIn("password", json.dumps(readiness).lower())

    def test_activity_log_does_not_require_coordinate_data(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data" / "activity.jsonl"
            _append_activity(path, {
                "timestamp": "2027-01-01T10:00:00+07:00",
                "kind": "success",
                "title": "Location email sent",
                "detail": "Delivered to 2 recipient(s)",
            })
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("latitude", content)
            self.assertNotIn("longitude", content)
            self.assertEqual(_read_activity(path)[0]["kind"], "success")


    def test_diagnostics_reports_backup_health_without_exposing_backup_contents(self):
        import time
        from ping_relay.dashboard import _diagnostics_snapshot

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            (root / "logs").mkdir()
            config_file = root / "config.json"
            config_file.write_text(json.dumps(sample_config()), encoding="utf-8")
            (root / ".env").write_text("SMTP_PASSWORD=private-test-value\n", encoding="utf-8")
            create_backup(root, config_file=config_file)
            config = sample_config()
            config["backup"] = {
                "enabled": True, "interval_hours": 24,
                "retention_count": 7, "directory": "backups",
            }
            result = _diagnostics_snapshot(
                config, root,
                service_started_at="2027-01-01T10:00:00+07:00",
                service_started_monotonic=time.monotonic(),
                last_provider_check=None,
                last_email_attempt=None,
                history_worker_running=False,
                backup_worker_running=True,
            )
        self.assertEqual(result["backups"]["state"], "snapshot_present")
        self.assertEqual(result["backups"]["count"], 1)
        self.assertEqual(result["backups"]["directory"], "backups")
        serialized = json.dumps(result)
        self.assertNotIn("private-test-value", serialized)
        self.assertNotIn("latitude", serialized)
        self.assertNotIn("longitude", serialized)

    def test_backup_worker_creates_initial_verified_snapshot(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data").mkdir()
            config_file = root / "config.json"
            config_file.write_text(json.dumps(sample_config()), encoding="utf-8")
            config = sample_config()
            config["backup"] = {
                "enabled": True, "interval_hours": 24,
                "retention_count": 7, "directory": "backups",
            }
            stop_event = threading.Event()
            shared = {"lock": threading.RLock(), "config": config}

            def fake_create_backup(*args, **kwargs):
                stop_event.set()
                return {"file": "pingrelay-backup-test.tar.gz", "file_count": 2}

            with patch("ping_relay.dashboard.create_backup", side_effect=fake_create_backup) as create:
                _backup_collection_worker(
                    shared, root, config_file, logging.getLogger("backup-test"), stop_event
                )
            create.assert_called_once()



class DashboardPrivacyMarkupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.static = Path(__file__).resolve().parents[1] / "static"
        cls.html = (cls.static / "index.html").read_text(encoding="utf-8")
        cls.javascript = (cls.static / "app.js").read_text(encoding="utf-8")
        cls.css = (cls.static / "app.css").read_text(encoding="utf-8")
        cls.server = (Path(__file__).resolve().parents[1] / "ping_relay" / "dashboard.py").read_text(encoding="utf-8")

    def test_dashboard_shell_starts_hidden_and_inert(self):
        self.assertIn('id="appShell" hidden inert aria-hidden="true"', self.html)
        self.assertIn('class="overlay auth-screen" id="unlockOverlay"', self.html)
        self.assertNotIn("Your location, settings, and activity stay hidden until sign-in succeeds.", self.html)
        self.assertNotIn("2 configured", self.html)

    def test_location_history_controls_exist_and_default_off(self):
        self.assertIn('id="locationHistorySection"', self.html)
        self.assertIn('id="historyEnabledInput" type="checkbox"', self.html)
        self.assertIn("Enable private location history", self.html)
        self.assertIn("location-history", self.javascript)

    def test_map_vendor_assets_are_loaded_only_after_authentication(self):
        self.assertNotIn("unpkg.com", self.html)
        self.assertIn("function loadMapLibrary()", self.javascript)
        self.assertIn("loadMapLibrary()", self.javascript)
        self.assertIn("if (map || !authenticated) return;", self.javascript)
        self.assertNotRegex(self.javascript, r"(?m)^  initMap\(\);$")

    def test_mobile_details_drawer_has_accessible_controls(self):
        self.assertIn('id="mapMenuButton"', self.html)
        self.assertIn('aria-controls="detailsPanel"', self.html)
        self.assertIn('id="detailsPanel"', self.html)
        self.assertIn('id="sidebarBackdrop"', self.html)
        self.assertIn("function setDrawerOpen", self.javascript)
        self.assertIn(".app-shell.drawer-open .sidebar", self.css)
        self.assertIn(".sidebar-backdrop", self.css)

    def test_dashboard_removes_duplicate_controls_and_collapses_activity(self):
        self.assertNotIn('id="moreMenuButton"', self.html)
        self.assertNotIn('id="menuSettings"', self.html)
        self.assertNotIn('id="refreshActivity"', self.html)
        self.assertNotIn('id="recipientCount"', self.html)
        self.assertIn('<details class="activity-section activity-disclosure"', self.html)
        self.assertIn("Updates automatically", self.html)
        self.assertNotIn("more-menu", self.css)
        self.assertNotIn("action-menu", self.css)
        self.assertNotIn("pr-menu-enter", self.css)

    def test_location_history_has_quick_date_ranges_in_device_timezone(self):
        for days in (1, 7, 14):
            self.assertIn(f'data-history-days="{days}"', self.html)
        self.assertIn("function piCalendarToday()", self.javascript)
        self.assertIn("currentStatus?.server_time", self.javascript)
        self.assertIn("function shiftIsoDate(value, offset)", self.javascript)

    def test_map_copy_and_keyboard_quality_of_life_controls(self):
        self.assertIn('id="copyMapLink"', self.html)
        self.assertIn('aria-keyshortcuts="R"', self.html)
        self.assertIn('aria-keyshortcuts="L"', self.html)
        self.assertIn('aria-keyshortcuts="D"', self.html)
        self.assertIn('aria-keyshortcuts="/"', self.html)
        self.assertIn('press / to focus', self.html)
        self.assertIn('copyTextToClipboard(value, "Google Maps link copied")', self.javascript)
        self.assertIn('if (key === "/")', self.javascript)
        self.assertIn('$("mapSearchInput").focus();', self.javascript)
        self.assertIn('if (key === "r")', self.javascript)
        self.assertIn('key === "l"', self.javascript)
        self.assertIn('key === "d"', self.javascript)
        self.assertIn('["settingsOverlay", "confirmOverlay", "diagnosticsOverlay", "geofenceOverlay"]', self.javascript)

    def test_settings_no_longer_calls_removed_overflow_menu_handler(self):
        self.assertNotIn("closeMoreMenu", self.javascript)
        self.assertIn('$("settingsOverlay").classList.remove("hidden")', self.javascript)

    def test_diagnostics_view_uses_authenticated_api_and_is_coordinate_free(self):
        self.assertIn('id="diagnosticsButton"', self.html)
        self.assertIn('id="diagnosticsOverlay"', self.html)
        self.assertIn('id="refreshDiagnosticsButton"', self.html)
        self.assertIn('api("/api/diagnostics")', self.javascript)
        self.assertIn('if request_path == "/api/diagnostics":', self.server)
        self.assertIn('if request_path.startswith("/api/") and not self._require_auth():', self.server)
        self.assertIn("SMTP connectivity is not probed", self.html)
        self.assertIn("Tailscale daemon connectivity is not queried", self.html)

    def test_deployment_and_ci_use_private_file_defaults_and_pinned_actions(self):
        root = Path(__file__).resolve().parents[1]
        service = (root / "systemd" / "ping-relay.service").read_text(encoding="utf-8")
        send_service = (root / "systemd" / "ping-relay-send.service").read_text(encoding="utf-8")
        workflow = (root / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("UMask=0077", service)
        self.assertIn("UMask=0077", send_service)
        self.assertIn("uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0", workflow)
        self.assertNotIn("uses: actions/setup-python@v", workflow)

    def test_http_security_policy_restricts_navigation_and_preserves_map_tiles(self):
        self.assertIn('self.send_header("Referrer-Policy", "no-referrer")', self.server)
        self.assertIn("form-action 'self'; frame-src 'none'; frame-ancestors 'none'", self.server)
        self.assertIn("https://server.arcgisonline.com https://tiles.maps.eox.at", self.server)
        self.assertIn("request_timeout_seconds = 15", self.server)
        self.assertIn("request_queue_size = 16", self.server)
        self.assertIn("Retry-After: 2", self.server)

    def test_public_session_probe_does_not_disclose_dashboard_username(self):
        self.assertIn('"authenticated": bool(username)', self.server)
        self.assertNotIn('"authenticated": bool(username), "username": username', self.server)



    def test_service_health_uses_brand_mark_instead_of_footer_status_row(self):
        self.assertIn('id="serviceBrandMark"', self.html)
        self.assertIn('data-service-status="unknown"', self.html)
        self.assertIn('aria-label="Service status not yet checked"', self.html)
        self.assertNotIn('id="serviceDot"', self.html)
        self.assertNotIn('id="serviceStatus"', self.html)
        self.assertNotIn('class="connection-status"', self.html)
        self.assertIn("function setConnection(online)", self.javascript)
        self.assertIn('brandMark.dataset.serviceStatus = state;', self.javascript)
        self.assertIn('brandMark.title = online ? "Ping-relay service online" : "Ping-relay service unreachable";', self.javascript)
        self.assertIn('setConnection(true);', self.javascript)
        self.assertIn('setConnection(false);', self.javascript)
        api_start = self.javascript.index("async function api(")
        api_end = self.javascript.index("\n  function configureAutoRefresh(", api_start)
        api_code = self.javascript[api_start:api_end]
        self.assertIn("response = await fetch(path,", api_code)
        self.assertIn("} catch (error) {\n      setConnection(false);", api_code)
        self.assertIn("setConnection(true);\n    let payload;", api_code)
        self.assertNotIn("setConnection(false)", self.javascript[self.javascript.index("async function refreshDashboard"):self.javascript.index("function configureAutoRefresh")])
        self.assertNotIn("Ping-relay online ·", self.javascript)
        self.assertIn('.brand-mark[data-service-status="online"]', self.css)
        self.assertIn('.brand-mark[data-service-status="offline"]', self.css)
        self.assertIn('.brand-mark[data-service-status="unknown"]', self.css)
        # This dot reports tracker-location state, not Ping-relay service health.
        self.assertIn('id="deviceDot"', self.html)

    def test_service_icon_rechecks_reachability_after_network_changes(self):
        self.assertIn('window.addEventListener("offline", probeServiceConnection);', self.javascript)
        self.assertIn('window.addEventListener("online", probeServiceConnection);', self.javascript)
        probe_start = self.javascript.index("async function probeServiceConnection()")
        probe_end = self.javascript.index("function loadMapLibrary()", probe_start)
        probe_code = self.javascript[probe_start:probe_end]
        self.assertIn("if (!authenticated || connectionProbeInProgress) return;", probe_code)
        self.assertIn('await api("/api/status");', probe_code)
        self.assertIn("connectionProbeInProgress = true;", probe_code)
        self.assertIn("connectionProbeInProgress = false;", probe_code)
        self.assertIn('document.addEventListener("visibilitychange"', self.javascript)
        self.assertIn("if (!document.hidden && authenticated) refreshDashboard(false, false);", self.javascript)

    def test_password_only_login_and_project_branding(self):
        self.assertIn("<title>Ping-relay __PINGRELAY_HOSTNAME__</title>", self.html)
        self.assertIn('id="unlockTitle">Ping-<strong>relay</strong>', self.html)
        self.assertIn('id="passwordInput"', self.html)
        self.assertIn("<strong>Log in</strong>", self.html)
        self.assertIn('href="https://github.com/Phuocws13/ping-relay"', self.html)
        self.assertNotIn("usernameInput", self.html)
        for obsolete in ("Welcome back", "PRIVATE LOCATION DASHBOARD",
                         "Private access · Authenticated session required",
                         "Unlock your private dashboard",
                         "Your location, settings, and activity stay hidden"):
            self.assertNotIn(obsolete, self.html)
        self.assertIn('body: JSON.stringify({ password })', self.javascript)
        self.assertNotIn("usernameInput", self.javascript)
        self.assertIn('window.setTimeout(() => $("passwordInput").focus(), 0)', self.javascript)
        self.assertIn('password = payload.get("password", "")', self.server)
        self.assertNotIn("username_ok", self.server)
        serve_start = self.server.index("def _serve_file(self, path: Path, content_type: str) -> None:")
        get_start = self.server.index("def do_GET(self) -> None:", serve_start)
        self.assertIn('body = body.replace(b"__PINGRELAY_HOSTNAME__"', self.server[serve_start:get_start])
        self.assertNotIn('body = body.replace(b"__PINGRELAY_HOSTNAME__"', self.server[:serve_start])

    def test_lock_dashboard_reveals_login_before_private_state_cleanup(self):
        lock_start = self.javascript.index("function lockDashboard(")
        lock_end = self.javascript.index("\n  async function api(", lock_start)
        lock_code = self.javascript[lock_start:lock_end]
        login_visible = lock_code.index('$("unlockOverlay").classList.remove("hidden")')
        cleanup_start = lock_code.index("setDrawerOpen(false, false)")
        self.assertLess(lock_code.index("shell.hidden = true"), login_visible)
        self.assertLess(login_visible, cleanup_start)
        self.assertLess(lock_code.index('$("passwordInput").value = ""'), cleanup_start)
        self.assertIn('window.setTimeout(() => $("passwordInput").focus(), 0)', lock_code)
        self.assertIn('id="unlockOverlay"', self.html)
        self.assertIn('id="passwordInput"', self.html)

    def test_sidebar_navigation_and_search_layout(self):
        self.assertIn('class="map-categories sidebar-navigation"', self.html)
        self.assertLess(self.html.index('class="map-categories sidebar-navigation"'),
                        self.html.index('class="sidebar-scroll"'))
        map_markup = self.html[self.html.index('<main class="map-panel">'):]
        self.assertNotIn('class="map-categories"', map_markup)
        self.assertIn('placeholder="Search places or coordinates"', self.html)
        self.assertNotIn('<label class="visually-hidden" for="mapSearchInput">', self.html)
        self.assertIn('aria-label="Search a place, address, or coordinates"', self.html)
        self.assertIn(".map-search input { display:block; flex:1 1 0; width:100%; min-width:0;", self.css)
        self.assertIn("function updateMapSearchPlaceholder()", self.javascript)
        self.assertIn('window.matchMedia("(max-width: 480px)")', self.javascript)
        self.assertIn('input.placeholder = compact ? "Search" : "Search places or coordinates";', self.javascript)
        self.assertIn("text-overflow:ellipsis", self.css)
        self.assertIn(".sidebar-navigation", self.css)
        self.assertIn(".map-search { flex:1 1 360px; width:auto; min-width:0;", self.css)
        self.assertIn('button.blur()', self.javascript)

    def test_map_workspace_has_compact_navigation_and_coordinate_search(self):
        self.assertNotIn('class="map-rail"', self.html)
        self.assertNotIn('class="rail-button', self.html)
        self.assertIn('id="mapMenuButton"', self.html)
        self.assertIn('id="mapSearchForm"', self.html)
        self.assertIn('id="mapSearchInput"', self.html)
        self.assertNotIn('id="mapSubtitle"', self.html)
        self.assertNotIn('data-map-action=', self.html)
        self.assertEqual(self.html.count('data-map-section='), 4)
        self.assertIn('data-map-section="locationHistorySection"', self.html)
        self.assertIn('data-map-section="geofenceSection"', self.html)
        self.assertIn('id="diagnosticsButton"', self.html)
        self.assertIn('id="settingsButton"', self.html)
        self.assertIn('id="lockButton"', self.html)
        self.assertIn("function searchMapCoordinates", self.javascript)
        self.assertNotIn("mapSubtitle", self.javascript)
        self.assertIn("function pinpointMapLocation(", self.javascript)
        self.assertIn("lat < -90", self.javascript)
        self.assertIn("lng > 180", self.javascript)
        self.assertIn("function focusDetailsSection", self.javascript)

    def test_map_workspace_uses_a_single_slide_in_details_drawer(self):
        self.assertIn("function setDrawerOpen", self.javascript)
        self.assertIn('classList.toggle("drawer-open", open)', self.javascript)
        self.assertIn('peek.inert = open', self.javascript)
        self.assertIn("if (initial)", self.javascript)
        self.assertIn("syncResponsivePanel(true)", self.javascript)
        self.assertIn('window.addEventListener("resize", () => syncResponsivePanel(false)', self.javascript)
        self.assertIn('const menuButton = $("mapMenuButton")', self.javascript)
        self.assertIn(".app-shell.drawer-open .sidebar", self.css)
        self.assertIn(".map-categories", self.css)
        self.assertIn(".map-menu-toggle", self.css)
        self.assertNotIn(".rail-button", self.css)
        self.assertNotIn("setMobilePanelOpen", self.javascript)
        self.assertNotIn("setSidebarCollapsed", self.javascript)

    def test_map_layers_offer_street_and_satellite_with_provider_attribution(self):
        self.assertIn('id="mapLayersButton"', self.html)
        self.assertIn('id="mapLayersMenu"', self.html)
        self.assertIn('data-map-layer="street"', self.html)
        self.assertIn('data-map-layer="satellite"', self.html)
        self.assertIn("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", self.javascript)
        self.assertNotIn("https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery", self.javascript)
        self.assertIn("OpenStreetMap</a>", self.javascript)
        self.assertIn("Source: Esri, Vantor, Earthstar Geographics, and the GIS User Community", self.javascript)
        self.assertIn('satelliteLayer.on("tileerror"', self.javascript)
        self.assertIn("satelliteTileErrors >= 3", self.javascript)
        self.assertIn('L.tileLayer.wms("https://tiles.maps.eox.at/map"', self.javascript)
        self.assertIn('layers: "s2cloudless-2024_3857"', self.javascript)
        self.assertIn("maxNativeZoom: 14", self.javascript)
        self.assertIn('satelliteFallbackLayer.on("tileerror"', self.javascript)
        self.assertIn("function activateSatelliteFallback()", self.javascript)
        self.assertIn("function restoreStreetAfterSatelliteFailure()", self.javascript)
        self.assertIn("switch back to Satellite to retry", self.javascript)
        self.assertIn("function setMapLayer(name)", self.javascript)
        self.assertIn('id="mapZoomIn"', self.html)
        self.assertIn('id="mapZoomOut"', self.html)

    def test_mobile_details_bottom_sheet_has_real_tracker_summary(self):
        self.assertIn('id="mobileSheetPeek"', self.html)
        self.assertIn('id="mobilePeekTitle"', self.html)
        self.assertIn('id="mobilePeekSummary"', self.html)
        self.assertIn('id="sheetGrabber"', self.html)
        self.assertIn('function setDrawerOpen', self.javascript)
        self.assertIn('setDrawerOpen(false)', self.javascript)
        self.assertIn('.mobile-sheet-peek', self.css)
        self.assertIn('transform:translateY(calc(100% + 16px))', self.css)
        self.assertIn('classList.toggle("drawer-open", open)', self.javascript)


    def test_dashboard_http_read_and_write_routes_keep_separate_methods(self):
        get_start = self.server.index("def do_GET(self)")
        post_start = self.server.index("def do_POST(self)")
        get_handler = self.server[get_start:post_start]
        post_handler = self.server[post_start:]
        self.assertIn('if request_path == "/api/settings":', get_handler)
        self.assertIn('_public_settings(shared["config"], requested_tracker)', get_handler)
        self.assertNotIn("payload.get(", get_handler)
        self.assertIn('"/api/geofences/save"', post_handler)
        self.assertIn('"/api/geofences/delete"', post_handler)
        self.assertIn('if request_path == "/api/geofences/save":', post_handler)
        self.assertIn('if request_path == "/api/geofences/delete":', post_handler)
        self.assertIn("if not self._require_auth():", post_handler)
        self.assertIn('payload = self._read_json(maximum=1_100_000 if request_path == "/api/geofences/import" else 8192)', post_handler)
        self.assertIn("if not isinstance(payload, dict):", post_handler)
        self.assertIn('if request_path == "/api/location-history/clear":', post_handler)
        self.assertIn('if request_path == "/api/refresh":', post_handler)
        self.assertIn('if request_path == "/api/settings":', post_handler)
        self.assertIn('if payload.get("tracker_id") is None and len(list_trackers(current_config, include_disabled=False)) > 1:', post_handler)
        self.assertIn('if requested_tracker is None and len(list_trackers(shared["config"], include_disabled=False)) > 1:', post_handler)

    def test_geofence_csv_exchange_and_route_intelligence_are_wired(self):
        self.assertIn('id="exportGeofencesCsv"', self.html)
        self.assertIn('id="importGeofencesButton"', self.html)
        self.assertIn('id="importGeofencesFile"', self.html)
        self.assertIn('api("/api/geofences/import"', self.javascript)
        self.assertIn('"/api/geofences/export"', self.server)
        self.assertIn('"/api/geofences/import"', self.server)
        self.assertIn("import_geofences_csv", self.server)
        self.assertIn("recentEvents.slice(0, 3)", self.javascript)
        self.assertIn("Back on the route", self.javascript)
        self.assertIn("Left the route", self.javascript)
        self.assertIn("Still off the route", self.javascript)
        self.assertIn("function corridorDisplayWeight(zone)", self.javascript)
        self.assertIn('map.on("zoomend", updateCorridorMapWidths)', self.javascript)
        self.assertIn(".geofence-exchange-actions", self.css)
        self.assertIn(".geofence-event-row", self.css)

    def test_multi_tracker_switcher_and_markers_are_wired_to_tracker_scoped_apis(self):
        self.assertIn('id="trackerSwitcher"', self.html)
        self.assertIn('id="trackerSelector"', self.html)
        self.assertIn("function syncTrackerSelector(data)", self.javascript)
        self.assertIn("function renderTrackerMarkers(entries)", self.javascript)
        self.assertIn("trackerMarkers = new Map()", self.javascript)
        self.assertIn('params.set("tracker_id", selectedTrackerId)', self.javascript)
        self.assertIn('tracker_id: selectedTrackerId', self.javascript)
        self.assertIn('api(settingsRequestUrl())', self.javascript)
        self.assertIn(".tracker-switcher", self.css)
        self.assertIn(".tracker-color-1", self.css)
        self.assertIn('"trackers": tracker_results', self.server)
        self.assertIn('tracker_history_path(root, current_config, selected["id"])', self.server)
        self.assertIn('if payload.get("tracker_id") is None and len(list_trackers', self.server)

    def test_geofence_dashboard_ui_and_background_worker_are_wired(self):
        self.assertIn('id="geofenceSection"', self.html)
        self.assertIn("function focusGeofenceOnMap(zoneId)", self.javascript)
        self.assertIn('data-geofence-view="', self.javascript)
        self.assertIn('event.target.closest("[data-geofence-view]")', self.javascript)
        self.assertIn("map.flyToBounds(bounds.pad(0.18)", self.javascript)
        self.assertIn("layer.openPopup()", self.javascript)
        self.assertIn('setDrawerOpen(false, false)', self.javascript)
        self.assertIn('id="geofenceOverlay"', self.html)
        self.assertIn('id="geofencePickCenterButton"', self.html)
        self.assertIn('id="geofenceCirclePickPanel"', self.html)
        self.assertIn('id="geofenceCirclePickCancel"', self.html)
        self.assertIn("function beginGeofenceCirclePick()", self.javascript)
        self.assertIn("function stopGeofenceCirclePick(returnToEditor = false)", self.javascript)
        self.assertIn("if (geofenceCirclePickMode)", self.javascript)
        self.assertIn('geofenceLatitudeInput").value = String(latitude)', self.javascript)
        self.assertIn("enabled && (geofenceDrawing || geofenceCirclePickMode)", self.javascript)
        self.assertIn('id="geofenceEmailInput"', self.html)
        self.assertIn('api(geofenceRequestUrl())', self.javascript)
        self.assertIn('api("/api/geofences/save"', self.javascript)
        self.assertIn('api("/api/geofences/delete"', self.javascript)
        self.assertIn('def evaluate_geofences(', (Path(__file__).resolve().parents[1] / "ping_relay" / "geofences.py").read_text(encoding="utf-8"))
        self.assertIn('zones = load_geofences(geofences_path(root))', self.server)
        self.assertIn('"/api/geofences/visits"', self.server)
        self.assertIn('item["current_state"] = None', self.server)
        self.assertIn("Only monitor a tracker you own or whose location has been knowingly shared with you.", self.html)

    def test_geofence_pause_resume_is_exposed_and_preserved_in_editor(self):
        self.assertIn('id="geofenceEnabledInput"', self.html)
        self.assertIn('data-geofence-toggle="', self.javascript)
        self.assertIn("function toggleGeofenceMonitoring(geofenceId, button)", self.javascript)
        self.assertIn('zone?.enabled !== false', self.javascript)
        self.assertIn('enabled: $("geofenceEnabledInput").checked', self.javascript)
        self.assertIn('"Monitoring paused"', self.javascript)
        self.assertIn(".geofence-state.paused", self.css)
        self.assertIn('"enabled")', self.server)
        self.assertIn("reset_geofence_monitoring_state", self.server)

    def test_polygon_editor_and_geofence_visit_report_are_wired_without_coordinates(self):
        self.assertIn('id="geofenceShapeInput"', self.html)
        self.assertIn('id="geofenceDrawPolygon"', self.html)
        self.assertIn('id="geofenceDrawingPanel"', self.html)
        self.assertIn('id="geofenceDrawingFinish"', self.html)
        self.assertIn('id="geofenceVisitFromInput"', self.html)
        self.assertIn('id="geofenceVisitToInput"', self.html)
        self.assertIn('id="geofenceVisitZoneInput"', self.html)
        self.assertIn('id="exportGeofenceVisitsCsv"', self.html)
        self.assertIn("function beginGeofenceDrawing()", self.javascript)
        self.assertIn("function finishGeofenceDrawing()", self.javascript)
        self.assertIn('params.set("geofence_id", zoneId)', self.javascript)
        self.assertIn("visit.duration_minutes", self.javascript)
        csv_function = self.javascript.split("function exportGeofenceVisitsCsv()", 1)[1].split("function updateGeofenceShapeFields()", 1)[0]
        self.assertNotIn("latitude", csv_function)
        self.assertNotIn("longitude", csv_function)
        self.assertIn(".map-drawing-panel", self.css)
        self.assertIn(".geofence-report-row", self.css)

    def test_geofence_report_quick_date_presets_use_server_calendar(self):
        for days in (1, 7, 30):
            self.assertIn(f'data-geofence-days="{days}"', self.html)
        self.assertIn('aria-label="Quick geofence report date ranges"', self.html)
        self.assertIn("function applyGeofenceDatePreset(days)", self.javascript)
        self.assertIn("const today = piCalendarToday();", self.javascript)
        self.assertIn('shiftIsoDate(today, 1 - value)', self.javascript)
        self.assertIn('await Promise.all([reloadGeofenceVisits(), reloadGeofenceEvents()]);', self.javascript)
        self.assertIn('button.addEventListener("click", () => applyGeofenceDatePreset(button.dataset.geofenceDays));', self.javascript)
        self.assertIn('$("geofenceVisitFromInput").addEventListener("change", updateGeofenceDatePresetState);', self.javascript)
        preset_start = self.javascript.index("function applyGeofenceDatePreset(days)")
        preset_end = self.javascript.index("function renderGeofenceVisits(data)", preset_start)
        preset_code = self.javascript[preset_start:preset_end]
        self.assertNotIn('geofenceVisitZoneInput', preset_code)

    def test_geofence_dashboard_uses_single_pass_summary_and_reuses_loaded_zones(self):
        self.assertIn("    geofence_dashboard_summary,", self.server)
        self.assertIn("zones=zones", self.server)
        endpoint_start = self.server.index('if request_path in {"/api/geofences", "/api/geofences/visits", "/api/geofences/events"}:')
        endpoint_end = self.server.index('if request_path == "/api/settings":', endpoint_start)
        endpoint = self.server[endpoint_start:endpoint_end]
        list_route = endpoint.index('if request_path == "/api/geofences":')
        summary_call = endpoint.index("state_summary, zone_summaries = geofence_dashboard_summary(")
        visits_events = endpoint.index("start_day, end_day, start_time, end_time")
        self.assertLess(list_route, summary_call)
        self.assertLess(summary_call, visits_events)
        self.assertNotIn("all_visits = geofence_visits(", endpoint)

    def test_geofence_event_history_filters_and_coordinate_free_export_are_wired(self):
        self.assertIn('id="geofenceEventList"', self.html)
        self.assertIn('id="geofenceEventStatus"', self.html)
        self.assertIn('id="exportGeofenceEventsCsv"', self.html)
        self.assertIn("function renderGeofenceEvents(data)", self.javascript)
        self.assertIn("function geofenceEventsRequestUrl()", self.javascript)
        self.assertIn('api(geofenceEventsRequestUrl())', self.javascript)
        self.assertIn('"/api/geofences/events"', self.server)
        self.assertIn('"/api/geofences/events/export"', self.server)
        self.assertIn("export_geofence_events_csv", self.server)
        self.assertIn('"events": events[:100]', self.server)

    def test_corridor_dwell_and_google_maps_pinpoint_controls_are_wired(self):
        self.assertIn('id="mapPinButton"', self.html)
        self.assertIn('placeholder="Search places or coordinates"', self.html)
        self.assertIn("function pinpointMapLocation(", self.javascript)
        self.assertIn("function googleMapsSearchUrl(query)", self.javascript)
        self.assertIn("window.open(googleMapsSearchUrl(query)", self.javascript)
        self.assertIn('https://www.google.com/maps/search/?api=1&query=', self.javascript)
        self.assertIn('value="corridor"', self.html)
        self.assertIn('id="geofenceWidthInput"', self.html)
        self.assertIn('id="geofenceDwellInput"', self.html)
        self.assertIn('id="geofenceDwellMinutesInput"', self.html)
        self.assertIn('id="geofenceDrawingTitle"', self.html)
        self.assertIn('path: geofenceDraftVertices', self.javascript)
        self.assertIn('dwell_enabled: dwellEnabled', self.javascript)
        self.assertIn('function updateGeofenceDwellFields()', self.javascript)
        geofence_module = (Path(__file__).resolve().parents[1] / "ping_relay" / "geofences.py").read_text(encoding="utf-8")
        self.assertIn('zone["type"] == "corridor"', geofence_module)
        self.assertIn('"event": "dwell"', geofence_module)
        self.assertIn("remains outside", self.server)
        self.assertIn("Temporary map pin placed", self.javascript)
        self.assertIn("reset_geofence_dwell_tracking_state", self.server)

    def test_dashboard_status_helper_keeps_legacy_fields_and_returns_all_tracks(self):
        self.assertIn("def _dashboard_status_payload(", self.server)
        self.assertIn('"active_tracker_id": selected["id"]', self.server)
        self.assertIn('"location": active_status', self.server)
        self.assertIn('"trackers": tracker_results', self.server)
        self.assertIn('from .trackers import ensure_tracker_storage_safe, get_tracker, list_trackers, tracker_config, tracker_history_path', self.server)

    def test_diagnostics_ui_includes_non_sensitive_findmy_readiness(self):
        self.assertIn('diagnosticCard("Find My readiness"', self.javascript)
        self.assertIn('const findmy = data.findmy_readiness || {}', self.javascript)
        self.assertIn('known_compatibility_risk: "Compatibility risk"', self.javascript)
        self.assertIn("account_session_state", self.javascript)
        self.assertIn("accessory_key_state", self.javascript)

    def test_dashboard_uses_consistent_readable_typography(self):
        self.assertIn("--type-body: 14px", self.css)
        self.assertIn("--type-caption: 12px", self.css)
        self.assertIn("--type-section: 16px", self.css)
        self.assertIn("font-family: var(--font-sans)", self.css)
        self.assertIn(".history-point-copy small", self.css)
        self.assertIn(".diagnostic-detail span", self.css)
        self.assertIn(".settings-hint", self.css)
        self.assertIn(".dialog-card input", self.css)
        self.assertIn(".auth-card .dialog-kicker", self.css)
        self.assertIn(".auth-card .dialog-footnote", self.css)
        self.assertIn(".mobile-peek-copy small", self.css)
        self.assertIn("font-size: 16px", self.css)
        self.assertIn("line-height: 1.55", self.css)
        self.assertIn("font-variant-numeric: tabular-nums", self.css)

    def test_map_first_gui_refresh_keeps_navigation_and_map_responsive(self):
        self.assertIn("Ping-relay 1.22.0 — map-first GUI refresh", self.css)
        self.assertIn("grid-template-columns: repeat(4, minmax(0, 1fr))", self.css)
        self.assertIn(".sidebar-navigation .map-category", self.css)
        self.assertIn("@media (max-width: 700px)", self.css)
        self.assertIn(':root[data-theme="dark"] .location-section', self.css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.css)
        self.assertIn('id="map"', self.html)
        self.assertIn('id="mapSearchInput"', self.html)
        self.assertIn('id="mapLayersButton"', self.html)
        self.assertIn('id="locationHistorySection"', self.html)
        self.assertIn('id="geofenceSection"', self.html)


if __name__ == "__main__":
    unittest.main()
