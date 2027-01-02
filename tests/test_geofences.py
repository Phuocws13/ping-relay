from __future__ import annotations

import json
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ping_relay.geofences import (
    GeofenceError,
    build_geofence_email,
    deliver_geofence_alert,
    evaluate_geofences,
    geofence_contains,
    geofence_events,
    geofence_state_summary,
    geofence_visits,
    geofence_dashboard_summary,
    recent_geofence_events,
    load_geofences,
    remove_geofence_state,
    reset_geofence_monitoring_state,
    reset_geofence_dwell_tracking_state,
    save_geofences,
    validate_geofence,
)


def circle(**overrides):
    zone = {
        "id": "home",
        "name": "Home",
        "type": "circle",
        "tracker_id": "default",
        "center": {"latitude": 10.0, "longitude": 106.0},
        "radius_meters": 300,
        "enabled": True,
        "notify_on_entry": True,
        "notify_on_exit": True,
        "email_enabled": False,
    }
    zone.update(overrides)
    return zone


def corridor(**overrides):
    zone = {
        "id": "route",
        "name": "Route",
        "type": "corridor",
        "tracker_id": "default",
        "path": [
            {"latitude": 10.0, "longitude": 106.0},
            {"latitude": 10.0, "longitude": 106.02},
        ],
        "width_meters": 1000,
        "enabled": True,
        "notify_on_entry": True,
        "notify_on_exit": True,
        "email_enabled": False,
        "dwell_enabled": False,
    }
    zone.update(overrides)
    return zone


def report(timestamp, latitude, longitude, **extra):
    return {
        "last_reported_at": timestamp,
        "latitude": latitude,
        "longitude": longitude,
        **extra,
    }


class GeofenceTests(unittest.TestCase):
    def test_circle_geofence_validates_and_round_trips_with_private_permissions(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data" / "geofences.json"
            save_geofences(path, [circle()])
            loaded = load_geofences(path)
            self.assertEqual(loaded[0]["name"], "Home")
            self.assertEqual(loaded[0]["radius_meters"], 300.0)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertTrue((path.parent.stat().st_mode & 0o777) & 0o700)

    def test_validation_rejects_bad_name_radius_shape_and_flags(self):
        for payload in (
            circle(name=""),
            circle(radius_meters=0),
            circle(radius_meters=float("inf")),
            circle(enabled="true"),
            circle(type="corridor"),
            circle(dwell_enabled="yes"),
            circle(dwell_enabled=True, dwell_minutes=4),
            circle(dwell_enabled=True, dwell_minutes=True),
            circle(type=["circle"]),
            circle(tracker_id="../other"),
        ):
            with self.subTest(payload=payload), self.assertRaises(GeofenceError):
                validate_geofence(payload)

    def test_polygon_validation_and_point_in_polygon(self):
        zone = validate_geofence({
            "id": "yard",
            "name": "Yard",
            "type": "polygon",
            "tracker_id": "default",
            "vertices": [
                {"lat": 9.99, "lng": 105.99},
                {"lat": 9.99, "lng": 106.01},
                {"lat": 10.01, "lng": 106.01},
                {"lat": 10.01, "lng": 105.99},
            ],
        })
        self.assertTrue(geofence_contains(zone, 10.0, 106.0))
        self.assertFalse(geofence_contains(zone, 10.1, 106.1))
        with self.assertRaises(GeofenceError):
            validate_geofence({"name": "Bad", "type": "polygon", "vertices": [{"lat": 1, "lng": 1}]})

    def test_polygon_rejects_self_intersections_repeated_corners_and_zero_area(self):
        base = {"id": "crossing", "name": "Crossing", "type": "polygon", "tracker_id": "default"}
        crossing = {
            **base,
            "vertices": [
                {"lat": 0, "lng": 0},
                {"lat": 4, "lng": 4},
                {"lat": 0, "lng": 4},
                {"lat": 3, "lng": 0},
                {"lat": 4, "lng": 1},
            ],
        }
        repeated = {
            **base,
            "vertices": [
                {"lat": 0, "lng": 0},
                {"lat": 0, "lng": 1},
                {"lat": 0, "lng": 1},
                {"lat": 1, "lng": 0},
            ],
        }
        zero_area = {
            **base,
            "vertices": [
                {"lat": 0, "lng": 0},
                {"lat": 1, "lng": 1},
                {"lat": 2, "lng": 2},
            ],
        }
        for payload in (crossing, repeated, zero_area):
            with self.subTest(vertices=payload["vertices"]), self.assertRaises(GeofenceError):
                validate_geofence(payload)

    def test_corridor_validation_and_distance_to_route(self):
        zone = validate_geofence(corridor())
        self.assertTrue(geofence_contains(zone, 10.002, 106.01))
        self.assertFalse(geofence_contains(zone, 10.02, 106.01))
        for payload in (
            corridor(width_meters=100),
            corridor(width_meters=25000),
            corridor(path=[{"lat": 10, "lng": 106}]),
            corridor(path=[
                {"lat": 10, "lng": 106},
                {"lat": 10, "lng": 106},
            ]),
        ):
            with self.subTest(payload=payload), self.assertRaises(GeofenceError):
                validate_geofence(payload)

    def test_dwell_reminder_requires_fresh_outside_reports_and_rearms_after_entry(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle(
                radius_meters=100, dwell_enabled=True, dwell_minutes=15
            ))]
            now = datetime(2027, 1, 1, 2, tzinfo=timezone.utc)
            outside = (10.01, 106.01)
            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:00:00Z", *outside),
                "default", "Tracker", now=now
            ), [])
            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:10:00Z", *outside),
                "default", "Tracker", now=now
            ), [])
            dwell = evaluate_geofences(
                path, zones, report("2027-01-01T00:16:00Z", *outside),
                "default", "Tracker", now=now
            )
            self.assertEqual([item["event"] for item in dwell], ["dwell"])
            self.assertEqual(dwell[0]["duration_minutes"], 16)
            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:20:00Z", *outside),
                "default", "Tracker", now=now
            ), [])
            entry = evaluate_geofences(
                path, zones, report("2027-01-01T00:30:00Z", 10.0, 106.0),
                "default", "Tracker", now=now
            )
            self.assertEqual([item["event"] for item in entry], ["entry"])
            exit_events = evaluate_geofences(
                path, zones, report("2027-01-01T00:40:00Z", *outside),
                "default", "Tracker", now=now
            )
            self.assertEqual([item["event"] for item in exit_events], ["exit"])
            second_dwell = evaluate_geofences(
                path, zones, report("2027-01-01T00:56:00Z", *outside),
                "default", "Tracker", now=now
            )
            self.assertEqual([item["event"] for item in second_dwell], ["dwell"])

    def test_dwell_settings_reset_only_the_dwell_observation_window(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle(dwell_enabled=True, dwell_minutes=15))]
            now = datetime(2027, 1, 1, 2, tzinfo=timezone.utc)
            outside = (10.01, 106.01)
            evaluate_geofences(path, zones, report("2027-01-01T00:00:00Z", *outside),
                               "default", "Tracker", now=now)
            reset_geofence_dwell_tracking_state(path, "home")
            state = json.loads(path.read_text(encoding="utf-8"))["states"]["default::home"]
            self.assertIsNone(state["outside_since"])
            self.assertIsNone(state["dwell_notified_at"])
            self.assertFalse(state["inside"])
            # The next fresh report starts a new dwell observation period.
            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:30:00Z", *outside),
                "default", "Tracker", now=now
            ), [])
            dwell = evaluate_geofences(
                path, zones, report("2027-01-01T00:46:00Z", *outside),
                "default", "Tracker", now=now
            )
            self.assertEqual([item["event"] for item in dwell], ["dwell"])

    def test_dwell_is_rebaselined_after_long_report_gap(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle(
                dwell_enabled=True, dwell_minutes=15
            ))]
            now = datetime(2027, 1, 1, 4, tzinfo=timezone.utc)
            outside = (10.01, 106.01)
            evaluate_geofences(path, zones, report("2027-01-01T00:00:00Z", *outside),
                               "default", "Tracker", now=now)
            events = evaluate_geofences(
                path, zones, report("2027-01-01T03:00:00Z", *outside),
                "default", "Tracker", now=now
            )
            self.assertEqual(events, [])
            next_report = evaluate_geofences(
                path, zones, report("2027-01-01T03:10:00Z", *outside),
                "default", "Tracker", now=now
            )
            self.assertEqual(next_report, [])

    def test_circle_hysteresis_reduces_boundary_flapping(self):
        zone = validate_geofence(circle(radius_meters=100))
        # 90 metres is within the entry threshold (80m), so this remains outside.
        self.assertFalse(geofence_contains(zone, 10.00081, 106.0, False))
        # Once inside, a fix slightly outside the nominal radius remains inside until 120m.
        self.assertTrue(geofence_contains(zone, 10.00105, 106.0, True))

    def test_first_report_establishes_baseline_without_false_entry(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle())]
            result = evaluate_geofences(
                path, zones, report("2027-01-01T00:00:00Z", 10.0, 106.0),
                "default", "Tracker", now=datetime(2027, 1, 1, tzinfo=timezone.utc),
            )
            self.assertEqual(result, [])
            self.assertTrue(geofence_state_summary(path, zones, "default")["home"]["inside"])
            visits = geofence_visits(path, "default")
            self.assertEqual(len(visits), 1)
            self.assertTrue(visits[0]["estimated_start"])

    def test_entry_exit_transitions_create_visit_duration_and_events_once(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle(radius_meters=100))]
            now = datetime(2027, 1, 1, 2, tzinfo=timezone.utc)
            first = report("2027-01-01T00:00:00Z", 10.01, 106.01)
            inside = report("2027-01-01T00:10:00Z", 10.0, 106.0)
            outside = report("2027-01-01T00:45:00Z", 10.01, 106.01)
            self.assertEqual(evaluate_geofences(path, zones, first, "default", "Tracker", now=now), [])
            entry = evaluate_geofences(path, zones, inside, "default", "Tracker", now=now)
            self.assertEqual([item["event"] for item in entry], ["entry"])
            self.assertEqual(evaluate_geofences(path, zones, inside, "default", "Tracker", now=now), [])
            exit_events = evaluate_geofences(path, zones, outside, "default", "Tracker", now=now)
            self.assertEqual([item["event"] for item in exit_events], ["exit"])
            self.assertEqual(exit_events[0]["duration_minutes"], 35)
            visits = geofence_visits(path, "default")
            self.assertEqual(len(visits), 1)
            self.assertEqual(visits[0]["status"], "completed")
            self.assertEqual(visits[0]["duration_minutes"], 35)
            self.assertEqual(len(json.loads(path.read_text())["events"]), 2)

    def test_old_test_inaccurate_and_stale_reports_do_not_change_state(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle())]
            now = datetime(2027, 1, 1, 1, tzinfo=timezone.utc)
            first = report("2027-01-01T00:00:00Z", 10.0, 106.0)
            self.assertEqual(evaluate_geofences(path, zones, first, "default", "Tracker", now=now), [])
            for invalid in (
                report("2027-01-01T00:01:00Z", 10.0, 106.0, is_test=True),
                report("2027-01-01T00:02:00Z", 10.0, 106.0, is_inaccurate=True),
                report("2027-01-01T00:03:00Z", 10.0, 106.0, is_old=True),
                report("2027-01-01T00:04:00Z", 10.0, 106.0, accuracy_meters=800),
            ):
                self.assertEqual(evaluate_geofences(path, zones, invalid, "default", "Tracker", now=now), [])
            summary = geofence_state_summary(path, zones, "default")
            self.assertEqual(summary["home"]["last_reported_at"], "2027-01-01T00:00:00+00:00")

    def test_long_report_gap_marks_open_visit_interrupted_without_accruing_time(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle())]
            now = datetime(2027, 1, 1, 5, tzinfo=timezone.utc)
            evaluate_geofences(path, zones, report("2027-01-01T00:00:00Z", 10.0, 106.0),
                               "default", "Tracker", now=now)
            later = report("2027-01-01T03:00:00Z", 10.1, 106.1)
            evaluate_geofences(path, zones, later, "default", "Tracker", now=now)
            visits = geofence_visits(path, "default")
            interrupted = next(item for item in visits if item["status"] == "interrupted")
            self.assertEqual(interrupted["observed_until"], "2027-01-01T00:00:00+00:00")
            self.assertEqual(interrupted["duration_minutes"], 0)
            self.assertFalse(any(item["status"] == "last_seen_inside" for item in visits))

    def test_open_visit_duration_stops_at_last_observed_report(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle())]
            now = datetime(2027, 1, 1, 1, tzinfo=timezone.utc)
            evaluate_geofences(path, zones, report("2027-01-01T00:00:00Z", 10.0, 106.0),
                               "default", "Tracker", now=now)
            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:20:00Z", 10.00001, 106.0),
                "default", "Tracker", now=now
            ), [])
            visits = geofence_visits(path, "default")
            self.assertEqual(visits[0]["status"], "last_seen_inside")
            self.assertEqual(visits[0]["duration_minutes"], 20)

    def test_long_report_gap_rebaselines_without_fabricating_exit_or_entry(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle())]
            now = datetime(2027, 1, 1, 5, tzinfo=timezone.utc)
            evaluate_geofences(path, zones, report("2027-01-01T00:00:00Z", 10.0, 106.0), "default", "Tracker", now=now)
            events = evaluate_geofences(path, zones, report("2027-01-01T03:00:00Z", 10.1, 106.1), "default", "Tracker", now=now)
            self.assertEqual(events, [])
            self.assertFalse(geofence_state_summary(path, zones, "default")["home"]["inside"])

    def test_pause_resume_interrupts_open_visit_and_rebaselines_without_fake_events(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zone = validate_geofence(circle())
            zones = [zone]
            now = datetime(2027, 1, 1, 2, tzinfo=timezone.utc)

            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:00:00Z", 10.0, 106.0),
                "default", "Tracker", now=now
            ), [])
            evaluate_geofences(
                path, zones, report("2027-01-01T00:10:00Z", 10.00001, 106.0),
                "default", "Tracker", now=now
            )

            # The save endpoint resets state when enabled changes. This closes
            # the open visit as interrupted and keeps its observed duration.
            reset_geofence_monitoring_state(path, "home")
            visits = geofence_visits(path, "default")
            self.assertEqual(len(visits), 1)
            self.assertEqual(visits[0]["status"], "interrupted")
            self.assertEqual(visits[0]["observed_until"], "2027-01-01T00:10:00+00:00")
            self.assertEqual(visits[0]["duration_minutes"], 10)
            self.assertNotIn("home", geofence_state_summary(path, zones, "default"))

            zone["enabled"] = False
            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:20:00Z", 10.1, 106.1),
                "default", "Tracker", now=now
            ), [])
            self.assertEqual(geofence_events(path, "default"), [])

            # Resume: the next valid observation is only a baseline, not an
            # inferred exit/entry across the period when monitoring was off.
            zone["enabled"] = True
            self.assertEqual(evaluate_geofences(
                path, zones, report("2027-01-01T00:30:00Z", 10.1, 106.1),
                "default", "Tracker", now=now
            ), [])
            self.assertEqual(geofence_events(path, "default"), [])
            visits = geofence_visits(path, "default")
            self.assertEqual(len(visits), 1)
            self.assertEqual(visits[0]["status"], "interrupted")

    def test_zone_geometry_reset_clears_current_state_but_keeps_completed_visits(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle(radius_meters=100))]
            now = datetime(2027, 1, 1, 2, tzinfo=timezone.utc)
            evaluate_geofences(path, zones, report("2027-01-01T00:00:00Z", 10.01, 106.01),
                               "default", "Tracker", now=now)
            evaluate_geofences(path, zones, report("2027-01-01T00:10:00Z", 10.0, 106.0),
                               "default", "Tracker", now=now)
            evaluate_geofences(path, zones, report("2027-01-01T00:45:00Z", 10.01, 106.01),
                               "default", "Tracker", now=now)
            before = geofence_visits(path, "default")
            self.assertEqual(before[0]["status"], "completed")
            reset_geofence_monitoring_state(path, "home")
            self.assertNotIn("home", geofence_state_summary(path, zones, "default"))
            after = geofence_visits(path, "default")
            self.assertEqual(len(after), 1)
            self.assertEqual(after[0]["status"], "completed")

    def test_geofence_email_is_opt_in_and_does_not_include_coordinates(self):
        from unittest.mock import patch
        import logging

        zone = validate_geofence(circle(email_enabled=False))
        event = {
            "event": "entry",
            "tracker_name": "Tracker",
            "geofence_name": "Home",
            "timestamp": "2027-01-01T00:10:00+00:00",
            "duration_minutes": None,
            "latitude": 10.0,
            "longitude": 106.0,
        }
        config = {
            "email": {
                "sender": "sender@example.com",
                "recipients": ["recipient@example.com"],
            }
        }
        message = build_geofence_email(event, config)
        self.assertIn("entered the geofence 'Home'", message.get_content())
        self.assertNotIn("10.0", message.get_content())
        self.assertNotIn("106.0", message.get_content())

        with patch("ping_relay.geofences.send_message") as send:
            deliver_geofence_alert(event, zone, config, logging.getLogger("test"))
            send.assert_not_called()
            zone["email_enabled"] = True
            deliver_geofence_alert(event, zone, config, logging.getLogger("test"))
            send.assert_called_once()

    def test_dwell_email_is_specific_and_remains_opt_in(self):
        from unittest.mock import patch
        import logging

        zone = validate_geofence(circle(email_enabled=True, dwell_enabled=True, dwell_minutes=20))
        config = {
            "email": {
                "sender": "sender@example.com",
                "recipients": ["recipient@example.com"],
            }
        }
        event = {
            "event": "dwell",
            "tracker_name": "Tracker",
            "geofence_name": "Home",
            "timestamp": "2027-01-01T00:20:00+00:00",
            "duration_minutes": 20,
        }
        message = build_geofence_email(event, config)
        self.assertIn("is still outside the geofence 'Home'", message.get_content())
        self.assertIn("Outside state observed across fresh reports for 20 minute(s).", message.get_content())
        with patch("ping_relay.geofences.send_message") as send:
            zone["dwell_enabled"] = False
            deliver_geofence_alert(event, zone, config, logging.getLogger("test"))
            send.assert_not_called()
            zone["dwell_enabled"] = True
            deliver_geofence_alert(event, zone, config, logging.getLogger("test"))
            send.assert_called_once()

    def test_route_alerts_use_route_specific_language(self):
        from unittest.mock import patch
        import logging

        zone = validate_geofence(corridor(email_enabled=True, dwell_enabled=True, dwell_minutes=20))
        config = {
            "email": {
                "sender": "sender@example.com",
                "recipients": ["recipient@example.com"],
            }
        }
        cases = (
            ("entry", "is back on the route", "back on the route"),
            ("exit", "left the route", "left the route"),
            ("dwell", "is still off the route", "still off the route"),
        )
        with patch("ping_relay.geofences.send_message") as send:
            for event_type, expected_body, expected_subject in cases:
                event = {
                    "event": event_type,
                    "tracker_name": "Tracker",
                    "geofence_name": "Commute",
                    "timestamp": "2027-01-01T00:20:00+00:00",
                    "duration_minutes": 20 if event_type == "dwell" else None,
                }
                deliver_geofence_alert(event, zone, config, logging.getLogger("test"))
                message = send.call_args.args[0]
                self.assertIn(expected_body, message.get_content())
                self.assertIn(expected_subject, str(message["Subject"]))
            self.assertEqual(send.call_count, 3)

    def test_zone_removal_clears_only_matching_zone_state(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle()), validate_geofence(circle(id="work", name="Work"))]
            evaluate_geofences(path, zones, report("2027-01-01T00:00:00Z", 10.0, 106.0), "default", "Tracker",
                               now=datetime(2027, 1, 1, tzinfo=timezone.utc))
            remove_geofence_state(path, "home")
            summary = geofence_state_summary(path, zones, "default")
            self.assertNotIn("home", summary)
            self.assertIn("work", summary)


    def test_geofence_events_filter_tracker_zone_and_date_and_sort_newest_first(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            document = {
                "schema": 1,
                "states": {},
                "visits": [],
                "events": [
                    {"tracker_id": "default", "geofence_id": "home", "event": "entry", "timestamp": "2027-01-01T00:00:00+00:00"},
                    {"tracker_id": "default", "geofence_id": "home", "event": "exit", "timestamp": "2027-01-01T00:30:00+00:00"},
                    {"tracker_id": "default", "geofence_id": "yard", "event": "dwell", "timestamp": "2027-01-01T00:40:00+00:00"},
                    {"tracker_id": "other", "geofence_id": "home", "event": "entry", "timestamp": "2027-01-01T00:45:00+00:00"},
                    {"tracker_id": "default", "geofence_id": "home", "event": "entry", "timestamp": "2027-01-01T01:00:00+00:00"},
                    {"tracker_id": "default", "geofence_id": "home", "event": "dwell", "timestamp": "not-a-time"},
                ],
            }
            path.write_text(json.dumps(document), encoding="utf-8")
            start = datetime(2027, 1, 1, 0, 15, tzinfo=timezone.utc)
            end = datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc)
            filtered = geofence_events(path, "default", "home", start, end)
            self.assertEqual([item["event"] for item in filtered], ["exit"])
            all_events = geofence_events(path, "default")
            self.assertEqual(
                [(item["geofence_id"], item["event"]) for item in all_events],
                [("home", "entry"), ("yard", "dwell"), ("home", "exit"), ("home", "entry")],
            )


    def test_dashboard_geofence_summary_reads_state_once_and_matches_existing_helpers(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [
                validate_geofence(circle()),
                validate_geofence(circle(id="work", name="Work")),
            ]
            base = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)
            evaluate_geofences(
                path, zones, report("2027-01-01T10:00:00Z", 10.0, 106.0),
                "default", "Tracker", now=base,
            )
            evaluate_geofences(
                path, zones, report("2027-01-01T10:30:00Z", 11.0, 107.0),
                "default", "Tracker", now=base + timedelta(minutes=30),
            )

            from ping_relay.geofences import _read_document
            with patch("ping_relay.geofences._read_document", wraps=_read_document) as read_document:
                states, summaries = geofence_dashboard_summary(path, zones, "default")
            read_document.assert_called_once()

            self.assertEqual(states, geofence_state_summary(path, zones, "default"))
            for zone in zones:
                zone_id = zone["id"]
                expected_visits = geofence_visits(path, "default", zone_id)
                expected_events = recent_geofence_events(path, "default", zone_id, limit=20)
                self.assertEqual(summaries[zone_id]["visit_count"], len(expected_visits))
                self.assertEqual(
                    summaries[zone_id]["total_visit_minutes"],
                    sum(int(visit.get("duration_minutes") or 0) for visit in expected_visits),
                )
                self.assertEqual(summaries[zone_id]["visits"], expected_visits[:20])
                self.assertEqual(summaries[zone_id]["recent_events"], expected_events)

    def test_duplicate_geofence_report_does_not_rewrite_state_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            zones = [validate_geofence(circle())]
            current = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)
            latest_report = report("2027-01-01T10:00:00Z", 10.0, 106.0)
            evaluate_geofences(path, zones, latest_report, "default", "Tracker", now=current)
            with patch("ping_relay.geofences._atomic_write") as write_state:
                result = evaluate_geofences(
                    path, zones, latest_report, "default", "Tracker", now=current
                )
            self.assertEqual(result, [])
            write_state.assert_not_called()


if __name__ == "__main__":
    unittest.main()
