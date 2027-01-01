from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from finetrack_mailer.email_service import build_message, google_maps_url
from finetrack_mailer.location import StaleLocationError, validate_freshness
from finetrack_mailer.models import LocationError, LocationReport
from finetrack_mailer.providers.json_file import JsonFileProvider


BASE = Path(__file__).resolve().parents[1]


def config_for_tests() -> dict:
    return {
        "device": {"name": "UGREEN FineTrack Duo 2"},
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
            "subject": "FineTrack Location — {device_name}",
            "html_template": "templates/email.html",
            "text_template": "templates/email.txt",
        },
        "smtp": {"host": "smtp.gmail.com", "port": 587, "security": "starttls"},
        "webhook": {"enabled": False},
        "logging": {"level": "INFO", "file": "logs/test.log"},
    }


class CoreTests(unittest.TestCase):
    def test_google_maps_url(self):
        self.assertEqual(
            google_maps_url(10.123456, 106.654321, 6),
            "https://www.google.com/maps?q=10.123456,106.654321",
        )

    def test_reject_out_of_range_coordinates(self):
        with self.assertRaises(LocationError):
            LocationReport.from_mapping({
                "latitude": 95,
                "longitude": 10,
                "last_reported_at": "2026-12-31T10:00:00+07:00",
            }, "Tracker")

    def test_requires_timezone_in_timestamp(self):
        with self.assertRaises(LocationError):
            LocationReport.from_mapping({
                "latitude": 10,
                "longitude": 106,
                "last_reported_at": "2026-12-31T10:00:00",
            }, "Tracker")

    def test_json_file_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "location.json"
            path.write_text(json.dumps({
                "device_name": "Test tracker",
                "latitude": 10.1,
                "longitude": 106.2,
                "last_reported_at": "2026-12-31T10:00:00+07:00",
                "source": "test fixture",
            }), encoding="utf-8")
            provider = JsonFileProvider(path, "Fallback")
            report = provider.get_location()
            refreshed = provider.refresh()
            self.assertEqual(report.device_name, "Test tracker")
            self.assertAlmostEqual(report.latitude, 10.1)
            self.assertEqual(refreshed.last_reported_at, report.last_reported_at)

    def test_stale_policy_blocks_old_report(self):
        report = LocationReport(
            "Tracker", 10.0, 106.0,
            datetime.now(timezone.utc) - timedelta(days=2), "test",
        )
        config = config_for_tests()
        config["location"]["stale_policy"] = "block"
        with self.assertRaises(StaleLocationError):
            validate_freshness(report, config)

    def test_test_email_is_labelled(self):
        config = config_for_tests()
        now = datetime.now(timezone.utc)
        report = LocationReport("Tracker", 0.0, 0.0, now, "SIMULATED TEST DATA")
        message = build_message(report, config, BASE, is_test=True)
        self.assertTrue(message["Subject"].startswith("[TEST]"))
        html_part = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("TEST — SIMULATED DATA", html_part)
        self.assertIn("NOT the FineTrack&#x27;s location", html_part)
        self.assertIn("https://www.google.com/maps?q=0.000000,0.000000", html_part)


if __name__ == "__main__":
    unittest.main()
