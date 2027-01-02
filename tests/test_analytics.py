from __future__ import annotations

import unittest

from ping_relay.analytics import analyze_location_history, haversine_meters


def point(timestamp: str, latitude: float, longitude: float, **extra):
    return {
        "last_reported_at": timestamp,
        "latitude": latitude,
        "longitude": longitude,
        **extra,
    }


class LocationAnalyticsTests(unittest.TestCase):
    def test_haversine_distance_is_zero_for_same_point(self):
        self.assertAlmostEqual(haversine_meters(10.0, 106.0, 10.0, 106.0), 0.0)

    def test_detects_stationary_observation_window(self):
        result = analyze_location_history([
            point("2027-01-01T01:00:00Z", 10.0, 106.0),
            point("2027-01-01T01:20:00Z", 10.00004, 106.00002),
        ])
        self.assertEqual(result["summary"]["detected_stops"], 1)
        self.assertEqual(result["stops"][0]["report_count"], 2)
        self.assertEqual(result["stops"][0]["observed_window_minutes"], 20.0)

    def test_detects_trip_between_two_observed_stops(self):
        result = analyze_location_history([
            point("2027-01-01T01:00:00Z", 10.0, 106.0),
            point("2027-01-01T01:20:00Z", 10.00003, 106.0),
            point("2027-01-01T01:25:00Z", 10.005, 106.0),
            point("2027-01-01T01:35:00Z", 10.01, 106.0),
            point("2027-01-01T01:55:00Z", 10.01003, 106.0),
        ])
        self.assertEqual(result["summary"]["detected_stops"], 2)
        self.assertEqual(result["summary"]["detected_trips"], 1)
        self.assertGreater(result["trips"][0]["distance_km"], 1.0)
        self.assertEqual(result["trips"][0]["report_count"], 3)

    def test_sighting_window_end_timestamp_contributes_to_stop_duration(self):
        result = analyze_location_history([
            point("2027-01-01T01:00:00Z", 10.0, 106.0,
                  end_timestamp="2027-01-01T01:19:00Z", sample_count=3),
            point("2027-01-01T01:01:00Z", 10.00002, 106.00001,
                  end_timestamp="2027-01-01T01:20:00Z", sample_count=2),
        ])
        self.assertEqual(result["summary"]["detected_stops"], 1)
        self.assertEqual(result["stops"][0]["observed_window_minutes"], 20.0)

    def test_long_report_gap_is_not_connected_or_called_a_stop(self):
        result = analyze_location_history([
            point("2027-01-01T01:00:00Z", 10.0, 106.0),
            point("2027-01-01T04:00:00Z", 10.0, 106.0),
        ])
        self.assertEqual(result["summary"]["detected_stops"], 0)
        self.assertEqual(result["summary"]["unobserved_gap_count"], 1)
        self.assertEqual(result["summary"]["estimated_straight_line_km"], 0.0)
        self.assertEqual(result["summary"]["largest_gap_minutes"], 180.0)

    def test_inaccurate_and_very_low_quality_points_are_excluded_from_insights(self):
        result = analyze_location_history([
            point("2027-01-01T01:00:00Z", 10.0, 106.0, is_inaccurate=True),
            point("2027-01-01T01:20:00Z", 10.0, 106.0, accuracy_meters=900),
            point("2027-01-01T01:40:00Z", 10.0, 106.0),
        ])
        self.assertEqual(result["summary"]["excluded_low_quality_reports"], 2)
        self.assertEqual(result["summary"]["usable_reports"], 1)
        self.assertEqual(result["summary"]["detected_stops"], 0)

    def test_old_flagged_reports_are_excluded_from_insights(self):
        result = analyze_location_history([
            point("2027-01-01T01:00:00Z", 10.0, 106.0, is_old=True),
            point("2027-01-01T01:20:00Z", 10.0, 106.0),
        ])
        self.assertEqual(result["summary"]["excluded_low_quality_reports"], 1)
        self.assertEqual(result["summary"]["usable_reports"], 1)
        self.assertEqual(result["summary"]["detected_stops"], 0)

    def test_invalid_history_rows_are_ignored(self):
        result = analyze_location_history([
            point("not-a-time", 10.0, 106.0),
            point("2027-01-01T01:00:00Z", 95.0, 106.0),
            {"last_reported_at": "2027-01-01T01:00:00Z", "latitude": 10.0},
        ])
        self.assertEqual(result["summary"]["invalid_reports"], 3)
        self.assertEqual(result["summary"]["usable_reports"], 0)


if __name__ == "__main__":
    unittest.main()
