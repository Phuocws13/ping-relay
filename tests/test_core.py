from __future__ import annotations

import json
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ping_relay.email_service import build_message, google_maps_url, send_location_email
from ping_relay.location import StaleLocationError, validate_freshness
from ping_relay.models import LocationError, LocationReport
from ping_relay.providers.json_file import JsonFileProvider, write_location_file
from ping_relay.history import (
    clear_location_history,
    export_location_history_csv,
    export_location_history_gpx,
    query_location_history,
    read_location_history,
    record_location_report,
)


BASE = Path(__file__).resolve().parents[1]


def config_for_tests() -> dict:
    return {
        "device": {"name": "Apple Find My tracker (45297 / CM816)"},
        "timezone": "Asia/Ho_Chi_Minh",
        "location": {
            "provider": "json_file",
            "max_age_minutes": 360,
            "stale_policy": "warn",
            "coordinate_precision": 6,
        },
        "email": {
            "sender": "sender@example.com",
            "recipients": ["recipient@example.com"],
            "subject": "PingRelay Location — {device_name}",
            "html_template": "templates/email.html",
            "text_template": "templates/email.txt",
        },
        "smtp": {"host": "smtp.gmail.com", "port": 587, "security": "starttls"},
        "webhook": {"enabled": False},
        "logging": {"level": "INFO", "file": "logs/test.log"},
    }


class CoreTests(unittest.TestCase):
    def test_google_maps_url(self):
        self.assertEqual(google_maps_url(10.123456, 106.654321, 6),
            "https://www.google.com/maps?q=10.123456,106.654321")

    def test_reject_out_of_range_coordinates(self):
        with self.assertRaises(LocationError):
            LocationReport.from_mapping({"latitude": 95, "longitude": 10,
                "last_reported_at": "2026-12-31T10:00:00+07:00"}, "Tracker")

    def test_requires_timezone_in_timestamp(self):
        with self.assertRaises(LocationError):
            LocationReport.from_mapping({"latitude": 10, "longitude": 106,
                "last_reported_at": "2026-12-31T10:00:00"}, "Tracker")

    def test_json_file_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "location.json"
            path.write_text(json.dumps({"device_name": "Test tracker", "latitude": 10.1,
                "longitude": 106.2, "last_reported_at": "2026-12-31T10:00:00+07:00",
                "source": "test fixture"}), encoding="utf-8")
            provider = JsonFileProvider(path, "Fallback")
            report, refreshed = provider.get_location(), provider.refresh()
            self.assertEqual(report.device_name, "Test tracker")
            self.assertAlmostEqual(report.latitude, 10.1)
            self.assertEqual(refreshed.last_reported_at, report.last_reported_at)

    def test_taglogger_location_point_shape_is_normalized(self):
        report = LocationReport.from_mapping({
            "device_name": "Tracker",
            "lat": 10.1234,
            "lng": 106.5432,
            "timestamp": "2027-01-01T03:15:00Z",
            "timestampMs": 1798773300000,
            "endTimestampMs": 1798773600000,
            "accuracy": 25,
            "sampleCount": 3,
            "isInaccurate": False,
            "isOld": False,
            "locationFinished": True,
            "battery": {"level": None, "status": 1},
        }, "Fallback")
        self.assertAlmostEqual(report.latitude, 10.1234)
        self.assertAlmostEqual(report.longitude, 106.5432)
        self.assertEqual(report.last_reported_at.isoformat(), "2027-01-01T03:15:00+00:00")
        self.assertEqual(report.end_timestamp.isoformat(), "2027-01-01T03:20:00+00:00")
        self.assertEqual(report.accuracy_meters, 25.0)
        self.assertEqual(report.sample_count, 3)
        self.assertFalse(report.is_inaccurate)
        self.assertFalse(report.is_old)
        self.assertTrue(report.location_finished)
        self.assertEqual(report.battery_status, 1)

    def test_location_report_rejects_invalid_quality_metadata(self):
        base = {"latitude": 10.0, "longitude": 106.0,
                "last_reported_at": "2027-01-01T10:00:00+07:00"}
        invalid = [
            {"accuracy_meters": True},
            {"accuracy_meters": -1},
            {"accuracy_meters": float("nan")},
            {"sample_count": True},
            {"sample_count": 0},
            {"is_inaccurate": "false"},
            {"is_old": 1},
            {"battery_status": 5},
        ]
        for extra in invalid:
            with self.subTest(extra=extra):
                with self.assertRaises(LocationError):
                    LocationReport.from_mapping({**base, **extra}, "Tracker")

    def test_stale_policy_blocks_old_report(self):
        report = LocationReport("Tracker", 10.0, 106.0,
            datetime.now(timezone.utc) - timedelta(days=2), "test")
        config = config_for_tests()
        config["location"]["stale_policy"] = "block"
        with self.assertRaises(StaleLocationError):
            validate_freshness(report, config)

    def test_test_email_is_labelled(self):
        config = config_for_tests()
        now = datetime.now(timezone.utc)
        report = LocationReport("Tracker", 0.0, 0.0, now, "SIMULATED TEST DATA", is_test=True)
        message = build_message(report, config, BASE, is_test=True)
        self.assertTrue(message["Subject"].startswith("[TEST]"))
        html_part = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("TEST — SIMULATED DATA", html_part)
        self.assertIn("NOT the tracker&#x27;s location", html_part)
        self.assertIn("https://www.google.com/maps?q=0.000000,0.000000", html_part)

    def test_location_report_marks_test_data_explicitly(self):
        data = {"latitude": 0.0, "longitude": 0.0,
            "last_reported_at": "2027-01-01T10:00:00+07:00",
            "source": "SIMULATED TEST DATA", "is_test": True}
        self.assertTrue(LocationReport.from_mapping(data, "Tracker").is_test)
        self.assertFalse(LocationReport.from_mapping({**data, "is_test": False}, "Tracker").is_test)

    def test_location_report_rejects_boolean_and_nonfinite_coordinates(self):
        for latitude in (True, float("nan"), float("inf")):
            with self.subTest(latitude=latitude):
                with self.assertRaises(LocationError):
                    LocationReport.from_mapping({"latitude": latitude, "longitude": 10,
                        "last_reported_at": "2027-01-01T10:00:00+07:00"}, "Tracker")

    def test_atomic_location_writer_round_trips_test_flag_and_quality_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data" / "test.json"
            report = write_location_file(path, {
                "latitude": 0.0, "longitude": 0.0,
                "last_reported_at": "2027-01-01T10:00:00+07:00",
                "source": "SIMULATED", "is_test": True,
                "accuracy_meters": 18.5, "sample_count": 3, "battery_status": 3,
                "end_timestamp": "2027-01-01T10:05:00+07:00", "location_finished": True,
            })
            self.assertTrue(report.is_test)
            self.assertAlmostEqual(report.accuracy_meters, 18.5)
            self.assertEqual(report.sample_count, 3)
            self.assertEqual(report.battery_status, 3)
            loaded = JsonFileProvider(path, "Tracker").get_location()
            self.assertTrue(loaded.is_test)
            self.assertAlmostEqual(loaded.accuracy_meters, 18.5)
            self.assertEqual(loaded.sample_count, 3)
            self.assertEqual(loaded.battery_status, 3)
            self.assertEqual(loaded.end_timestamp.isoformat(), "2027-01-01T10:05:00+07:00")
            self.assertTrue(loaded.location_finished)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_location_history_updates_grouped_sighting_metadata_without_duplicate(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.jsonl"
            now = datetime(2027, 1, 1, tzinfo=timezone.utc)
            initial = {
                "device_name": "Tracker", "latitude": 10.0, "longitude": 106.0,
                "last_reported_at": "2027-01-01T00:00:00+00:00", "source": "Find My",
                "sample_count": 1,
            }
            updated = {
                **initial,
                "end_timestamp": "2027-01-01T00:20:00+00:00",
                "sample_count": 4,
                "accuracy_meters": 28.0,
                "battery_status": 2,
                "location_finished": True,
            }
            self.assertEqual(record_location_report(path, initial, now=now), 1)
            self.assertEqual(record_location_report(path, updated, now=now + timedelta(seconds=30)), 1)
            entries = read_location_history(path, now=now + timedelta(seconds=30))
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["sample_count"], 4)
            self.assertEqual(entries[0]["end_timestamp"], "2027-01-01T00:20:00+00:00")
            self.assertEqual(entries[0]["accuracy_meters"], 28.0)
            self.assertEqual(entries[0]["battery_status"], 2)
            self.assertTrue(entries[0]["location_finished"])

    def test_location_history_deduplicates_and_expires(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data" / "location_history.jsonl"
            now = datetime(2027, 1, 1, tzinfo=timezone.utc)
            report = {"device_name": "Tracker", "latitude": 10.0, "longitude": 106.0,
                "last_reported_at": "2027-01-01T00:00:00+00:00", "source": "Find My"}
            self.assertEqual(record_location_report(path, report, 7, now), 1)
            self.assertEqual(record_location_report(path, report, 7, now), 1)
            self.assertEqual(len(read_location_history(path, 7, now=now)), 1)
            self.assertEqual(len(read_location_history(path, 1, now=now + timedelta(days=2))), 0)

    def test_location_history_query_filters_dates_and_orders_points(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.jsonl"
            now = datetime(2027, 1, 5, tzinfo=timezone.utc)
            reports = [
                ("2027-01-03T10:00:00+00:00", 10.3, 106.3),
                ("2027-01-01T10:00:00+00:00", 10.1, 106.1),
                ("2027-01-02T10:00:00+00:00", 10.2, 106.2),
            ]
            for timestamp, latitude, longitude in reports:
                record_location_report(path, {
                    "device_name": "Tracker", "latitude": latitude, "longitude": longitude,
                    "last_reported_at": timestamp, "source": "fixture",
                }, now=now)
            start = datetime(2027, 1, 2, tzinfo=timezone.utc)
            end = datetime(2027, 1, 4, tzinfo=timezone.utc)
            entries, total = query_location_history(
                path, start_time=start, end_time=end, limit=50, now=now
            )
            self.assertEqual(total, 2)
            self.assertEqual([item["longitude"] for item in entries], [106.2, 106.3])

    def test_location_history_query_streams_once_and_compacts_invalid_lines(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.jsonl"
            entries = [
                {
                    "device_name": "Tracker",
                    "latitude": 10.1,
                    "longitude": 106.1,
                    "last_reported_at": "2027-01-05T10:00:00+00:00",
                    "recorded_at": "2027-01-05T10:01:00+00:00",
                    "source": "fixture",
                },
                "not valid JSON",
                {
                    "device_name": "Expired",
                    "latitude": 10.2,
                    "longitude": 106.2,
                    "last_reported_at": "2026-12-01T10:00:00+00:00",
                    "recorded_at": "2026-12-01T10:01:00+00:00",
                    "source": "fixture",
                },
                {
                    "device_name": "Tracker",
                    "latitude": 10.3,
                    "longitude": 106.3,
                    "last_reported_at": "2027-01-04T10:00:00+00:00",
                    "recorded_at": "2027-01-04T10:01:00+00:00",
                    "source": "fixture",
                },
            ]
            path.write_text(
                json.dumps(entries[0]) + "\n" + entries[1] + "\n"
                + json.dumps(entries[2]) + "\n" + json.dumps(entries[3]) + "\n",
                encoding="utf-8",
            )
            now = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)
            original_open = Path.open
            opened = []

            def counted_open(target, *args, **kwargs):
                if target == path:
                    opened.append(target)
                return original_open(target, *args, **kwargs)

            with patch.object(Path, "open", autospec=True, side_effect=counted_open):
                selected, total = query_location_history(path, retention_days=7, now=now)

            self.assertEqual(len(opened), 1)
            self.assertEqual(total, 2)
            self.assertEqual([entry["longitude"] for entry in selected], [106.3, 106.1])
            compacted = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(compacted), 2)
            self.assertTrue(all(json.loads(line)["device_name"] == "Tracker" for line in compacted))

    def test_location_history_exports_csv_and_gpx_safely(self):
        import csv
        import io
        import xml.etree.ElementTree as ET

        entries = [{
            "device_name": "Tracker <North> & One",
            "latitude": 10.12345678,
            "longitude": -106.98765432,
            "last_reported_at": "2027-01-01T10:00:00+07:00",
            "recorded_at": "2027-01-01T10:01:00+07:00",
            "source": "Find My",
        }, {
            "device_name": "Tracker <North> & One",
            "latitude": 10.22345678,
            "longitude": -106.88765432,
            "last_reported_at": "2027-01-01T10:05:00+07:00",
            "recorded_at": "2027-01-01T10:06:00+07:00",
            "source": "Find My",
        }]

        csv_text = export_location_history_csv(entries)
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["device_name"], "Tracker <North> & One")
        self.assertEqual(rows[0]["reported_at_utc"], "2027-01-01T03:00:00Z")
        self.assertEqual(rows[0]["latitude"], "10.12345678")
        self.assertIn("https://www.google.com/maps?q=10.12345678,-106.98765432", csv_text)

        gpx_text = export_location_history_gpx(entries)
        root = ET.fromstring(gpx_text)
        namespace = {"gpx": "http://www.topografix.com/GPX/1/1"}
        self.assertEqual(root.findtext("gpx:metadata/gpx:name", namespaces=namespace), "Tracker <North> & One")
        points = root.findall(".//gpx:wpt", namespace)
        self.assertEqual(len(points), 2)
        self.assertEqual(points[0].findtext("gpx:name", namespaces=namespace), "Tracker <North> & One")
        self.assertEqual(points[0].attrib["lat"], "10.12345678")
        self.assertEqual(points[0].attrib["lon"], "-106.98765432")
        self.assertEqual(points[0].findtext("gpx:time", namespaces=namespace), "2027-01-01T03:00:00Z")
        self.assertIn("route between reports is unknown", points[0].findtext("gpx:desc", namespaces=namespace))
        self.assertEqual(root.findall(".//gpx:trk", namespace), [])

    def test_history_csv_export_neutralizes_spreadsheet_formulas(self):
        entry = {
            "device_name": " =HYPERLINK(1)",
            "latitude": 10.0, "longitude": 106.0,
            "last_reported_at": "2027-01-01T00:00:00+00:00",
            "recorded_at": "2027-01-01T00:00:01+00:00",
            "source": "@SUM(1,1)",
        }
        import csv
        import io
        rows = list(csv.DictReader(io.StringIO(export_location_history_csv([entry]))))
        self.assertEqual(rows[0]["device_name"], "' =HYPERLINK(1)")
        self.assertEqual(rows[0]["source"], "'@SUM(1,1)")

    def test_location_history_query_rejects_naive_and_reversed_bounds(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.jsonl"
            with self.assertRaises(ValueError):
                query_location_history(
                    path,
                    start_time=datetime(2027, 1, 2),
                    end_time=datetime(2027, 1, 3, tzinfo=timezone.utc),
                )
            with self.assertRaises(ValueError):
                query_location_history(
                    path,
                    start_time=datetime(2027, 1, 3, tzinfo=timezone.utc),
                    end_time=datetime(2027, 1, 2, tzinfo=timezone.utc),
                )

    def test_location_history_clear_does_not_restore_the_same_report(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data" / "location_history.jsonl"
            now = datetime(2027, 1, 1, tzinfo=timezone.utc)
            report = {
                "device_name": "Tracker", "latitude": 10.0, "longitude": 106.0,
                "last_reported_at": "2027-01-01T00:00:00+00:00", "source": "Find My",
            }
            self.assertEqual(record_location_report(path, report, now=now), 1)
            checkpoint = path.with_name(path.name + ".cursor")
            self.assertEqual(checkpoint.stat().st_mode & 0o777, 0o600)
            clear_location_history(path)
            self.assertFalse(path.exists())
            self.assertEqual(
                record_location_report(path, report, now=now + timedelta(seconds=30)), 0
            )
            self.assertFalse(path.exists())
            newer_report = {
                **report, "last_reported_at": "2027-01-01T00:01:00+00:00",
                "latitude": 10.1,
            }
            self.assertEqual(
                record_location_report(path, newer_report, now=now + timedelta(minutes=1)), 1
            )
            self.assertTrue(path.exists())

    def test_location_history_ignores_test_data_and_can_be_cleared(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.jsonl"
            report = {"device_name": "Tracker", "latitude": 0.0, "longitude": 0.0,
                "last_reported_at": "2027-01-01T00:00:00+00:00", "is_test": True}
            self.assertEqual(record_location_report(path, report), 0)
            self.assertFalse(path.exists())
            self.assertEqual(record_location_report(path, {**report, "is_test": False}), 1)
            clear_location_history(path)
            self.assertFalse(path.exists())


    def test_simulated_report_cannot_be_sent_as_real_location(self):
        report = LocationReport(
            "Tracker", 0.0, 0.0, datetime.now(timezone.utc),
            "SIMULATED TEST DATA", is_test=True,
        )
        with self.assertRaises(LocationError):
            send_location_email(report, config_for_tests(), BASE, __import__("logging").getLogger("test"))


if __name__ == "__main__":
    unittest.main()
