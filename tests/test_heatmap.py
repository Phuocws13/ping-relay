from __future__ import annotations

import unittest
from pathlib import Path

from ping_relay.analytics import build_location_heatmap


def report(timestamp: str, latitude: float, longitude: float, **extra):
    return {
        "last_reported_at": timestamp,
        "latitude": latitude,
        "longitude": longitude,
        **extra,
    }


class LocationHeatmapTests(unittest.TestCase):
    def test_repeated_observations_are_aggregated_into_a_density_cell(self):
        entries = [
            report("2027-01-01T01:00:00Z", 10.0, 106.0),
            report("2027-01-01T01:10:00Z", 10.0, 106.0),
            report("2027-01-01T01:20:00Z", 10.0, 106.0),
        ]
        result = build_location_heatmap(entries)
        self.assertEqual(result["usable_reports"], 3)
        self.assertEqual(sum(cell["report_count"] for cell in result["cells"]), 3)
        self.assertEqual(max(cell["report_count"] for cell in result["cells"]), 3)

    def test_low_confidence_and_invalid_points_are_not_plotted(self):
        entries = [
            report("2027-01-01T01:00:00Z", 10.0, 106.0),
            report("2027-01-01T01:10:00Z", 10.0, 106.0, is_inaccurate=True),
            report("2027-01-01T01:20:00Z", 10.0, 106.0, is_old=True),
            report("2027-01-01T01:30:00Z", 10.0, 106.0, accuracy_meters=800),
            report("not-a-timestamp", 10.0, 106.0),
            report("2027-01-01T02:00:00Z", 95.0, 106.0),
        ]
        result = build_location_heatmap(entries)
        self.assertEqual(result["usable_reports"], 1)
        self.assertEqual(result["excluded_low_quality_reports"], 3)
        self.assertEqual(result["invalid_reports"], 2)
        self.assertEqual(sum(cell["report_count"] for cell in result["cells"]), 1)

    def test_adaptive_grid_respects_cell_limit_for_widely_spread_points(self):
        entries = [
            report("2027-01-01T00:" + str(index).zfill(2) + ":00Z", 0.0, -170 + (340 * index / 29))
            for index in range(30)
        ]
        result = build_location_heatmap(entries, max_cells=5)
        self.assertLessEqual(len(result["cells"]), 5)
        self.assertGreater(result["cell_size_meters"], 120)
        self.assertEqual(result["usable_reports"], 30)

    def test_empty_history_returns_an_empty_grid(self):
        result = build_location_heatmap([])
        self.assertEqual(result["cells"], [])
        self.assertEqual(result["usable_reports"], 0)

    def test_invalid_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            build_location_heatmap([], cell_size_meters=10)
        with self.assertRaises(ValueError):
            build_location_heatmap([], max_cells=3)

    def test_dashboard_exposes_private_heatmap_and_google_maps_shortcuts(self):
        root = Path(__file__).resolve().parents[1]
        dashboard = (root / "ping_relay" / "dashboard.py").read_text(encoding="utf-8")
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        javascript = (root / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("build_location_heatmap(all_entries)", dashboard)
        self.assertIn('"heatmap": heatmap', dashboard)
        self.assertIn('id="historyHeatmapToggle"', html)
        self.assertIn("function renderHistoryHeatmap()", javascript)
        self.assertIn("function googleMapsDirectionsUrl(", javascript)
        self.assertIn("Get suggested directions in Google Maps", javascript)
        self.assertIn("not recorded tracker paths", javascript)


if __name__ == "__main__":
    unittest.main()
