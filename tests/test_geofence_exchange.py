import unittest

from ping_relay.geofence_exchange import (
    GeofenceExchangeError,
    export_geofence_events_csv,
    export_geofences_csv,
    import_geofences_csv,
)
from ping_relay.geofences import validate_geofence


class GeofenceExchangeTests(unittest.TestCase):
    def test_circle_round_trip_preserves_definition_and_assigns_new_id(self):
        original = validate_geofence({
            "id": "home",
            "name": "Home",
            "type": "circle",
            "tracker_id": "default",
            "center": {"latitude": 10.1, "longitude": 106.2},
            "radius_meters": 250,
            "email_enabled": True,
        })
        csv_text = export_geofences_csv([original])
        imported = import_geofences_csv(csv_text, "default")
        self.assertEqual(len(imported), 1)
        self.assertNotEqual(imported[0]["id"], "home")
        self.assertEqual(imported[0]["center"], original["center"])
        self.assertEqual(imported[0]["radius_meters"], 250)
        self.assertTrue(imported[0]["email_enabled"])

    def test_polygon_and_route_shapes_round_trip(self):
        polygon = validate_geofence({
            "name": "Area",
            "type": "polygon",
            "tracker_id": "default",
            "vertices": [
                {"latitude": 10.0, "longitude": 106.0},
                {"latitude": 10.0, "longitude": 106.01},
                {"latitude": 10.01, "longitude": 106.01},
                {"latitude": 10.01, "longitude": 106.0},
            ],
        })
        route = validate_geofence({
            "name": "Route",
            "type": "corridor",
            "tracker_id": "default",
            "path": [
                {"latitude": 10.0, "longitude": 106.0},
                {"latitude": 10.01, "longitude": 106.01},
            ],
            "width_meters": 1000,
        })
        imported = import_geofences_csv(export_geofences_csv([polygon, route]), "default")
        self.assertEqual([zone["type"] for zone in imported], ["polygon", "corridor"])
        self.assertEqual(imported[0]["vertices"], polygon["vertices"])
        self.assertEqual(imported[1]["path"], route["path"])
        self.assertEqual(imported[1]["width_meters"], 1000)

    def test_taglogger_style_shape_aliases_and_lat_lng_points_are_accepted(self):
        source = (
            "name,shape,vertices,width_meters,path,latitude,longitude,radius_meters\n"
            'Park,area,"[{""lat"":10,""lng"":106},{""lat"":10,""lng"":106.01},{""lat"":10.01,""lng"":106.01}]",,,,,\n'
        )
        imported = import_geofences_csv(source, "default")
        self.assertEqual(imported[0]["type"], "polygon")
        self.assertEqual(imported[0]["vertices"][0], {"latitude": 10.0, "longitude": 106.0})

    def test_camel_case_fields_and_json_center_are_accepted(self):
        source = (
            "name,type,center,radiusMeters,onEntry,onExit,emailEnabled,dwellEnabled,dwellMinutes\n"
            'Home,circle,"{""lat"":10,""lng"":106}",300,true,false,true,false,\n'
        )
        imported = import_geofences_csv(source, "default")
        self.assertEqual(imported[0]["center"], {"latitude": 10.0, "longitude": 106.0})
        self.assertEqual(imported[0]["radius_meters"], 300)
        self.assertTrue(imported[0]["notify_on_entry"])
        self.assertFalse(imported[0]["notify_on_exit"])
        self.assertTrue(imported[0]["email_enabled"])

    def test_import_is_all_or_nothing_and_reports_row_number(self):
        source = (
            "name,shape,latitude,longitude,radius_meters\n"
            "Home,circle,10,106,100\n"
            "Broken,unknown,10,106,100\n"
        )
        with self.assertRaisesRegex(GeofenceExchangeError, "Row 3"):
            import_geofences_csv(source, "default")

    def test_import_rejects_invalid_boolean_and_malformed_points(self):
        invalid_boolean = (
            "name,shape,latitude,longitude,radius_meters,enabled\n"
            "Home,circle,10,106,100,perhaps\n"
        )
        with self.assertRaisesRegex(GeofenceExchangeError, "enabled must be true or false"):
            import_geofences_csv(invalid_boolean, "default")
        invalid_points = (
            "name,shape,vertices\n"
            'Park,area,"not-json"\n'
        )
        with self.assertRaisesRegex(GeofenceExchangeError, "invalid JSON"):
            import_geofences_csv(invalid_points, "default")

    def test_import_limits_document_size_and_rows(self):
        with self.assertRaisesRegex(GeofenceExchangeError, "512 KiB"):
            import_geofences_csv("x" * (512 * 1024 + 1), "default")
        rows = ["name,shape,latitude,longitude,radius_meters"]
        rows.extend(f"Zone {index},circle,10,106,100" for index in range(101))
        with self.assertRaisesRegex(GeofenceExchangeError, "at most 100"):
            import_geofences_csv("\n".join(rows), "default")

    def test_export_formula_safe_names_and_import_restores_them(self):
        zone = validate_geofence({
            "name": "=1+1",
            "type": "circle",
            "tracker_id": "default",
            "center": {"latitude": 10, "longitude": 106},
            "radius_meters": 100,
        })
        csv_text = export_geofences_csv([zone])
        self.assertIn("'=1+1", csv_text)
        imported = import_geofences_csv(csv_text, "default")
        self.assertEqual(imported[0]["name"], "=1+1")


    def test_event_export_is_spreadsheet_safe_and_contains_no_coordinates(self):
        events = [{
            "tracker_name": "=Tracker",
            "geofence_name": "+Home",
            "event": "@entry",
            "timestamp": "2027-01-02T02:00:00+00:00",
            "duration_minutes": 15,
            "latitude": 10.0,
            "longitude": 106.0,
        }]
        csv_text = export_geofence_events_csv(events)
        self.assertIn("'=Tracker", csv_text)
        self.assertIn("'+Home", csv_text)
        self.assertIn("'@entry", csv_text)
        self.assertIn("Duration minutes", csv_text)
        self.assertNotIn("latitude", csv_text.lower())
        self.assertNotIn("longitude", csv_text.lower())
        self.assertNotIn("10.0", csv_text)


if __name__ == "__main__":
    unittest.main()
