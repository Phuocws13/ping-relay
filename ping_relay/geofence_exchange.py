"""CSV import/export for local PingRelay geofence definitions.

The exchange format contains boundary geometry and alert preferences only. It
never includes runtime state, visits, event history, or tracker observations.
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any

from .geofences import GeofenceError, validate_geofence

_MAX_CSV_BYTES = 512 * 1024
_MAX_ROWS = 100
_COLUMNS = (
    "format_version",
    "name",
    "shape",
    "latitude",
    "longitude",
    "radius_meters",
    "vertices",
    "path",
    "width_meters",
    "enabled",
    "notify_on_entry",
    "notify_on_exit",
    "email_enabled",
    "dwell_enabled",
    "dwell_minutes",
)


class GeofenceExchangeError(ValueError):
    """A geofence CSV document is too large, malformed, or invalid."""


def _json_points(points: Any) -> str:
    if not isinstance(points, list):
        return ""
    normalized = []
    for point in points:
        if not isinstance(point, dict):
            continue
        normalized.append({
            "lat": point.get("latitude", point.get("lat")),
            "lng": point.get("longitude", point.get("lng")),
        })
    return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _spreadsheet_safe_name(value: Any) -> str:
    text = str(value or "")
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def export_geofences_csv(zones: list[dict[str, Any]]) -> str:
    """Export definitions only; no visits, events, or observed coordinates."""
    if not isinstance(zones, list) or len(zones) > _MAX_ROWS:
        raise GeofenceExchangeError("A maximum of 100 geofences can be exported at once")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    for zone in zones:
        shape = {"polygon": "area", "corridor": "route"}.get(zone.get("type"), zone.get("type"))
        center = zone.get("center") if isinstance(zone.get("center"), dict) else {}
        writer.writerow({
            "format_version": "1",
            "name": _spreadsheet_safe_name(zone.get("name")),
            "shape": shape or "",
            "latitude": center.get("latitude", ""),
            "longitude": center.get("longitude", ""),
            "radius_meters": zone.get("radius_meters", ""),
            "vertices": _json_points(zone.get("vertices")),
            "path": _json_points(zone.get("path")),
            "width_meters": zone.get("width_meters", ""),
            "enabled": str(zone.get("enabled", True)).lower(),
            "notify_on_entry": str(zone.get("notify_on_entry", True)).lower(),
            "notify_on_exit": str(zone.get("notify_on_exit", True)).lower(),
            "email_enabled": str(zone.get("email_enabled", False)).lower(),
            "dwell_enabled": str(zone.get("dwell_enabled", False)).lower(),
            "dwell_minutes": zone.get("dwell_minutes") if zone.get("dwell_minutes") is not None else "",
        })
    return output.getvalue()



def export_geofence_events_csv(events: list[dict[str, Any]]) -> str:
    """Export retained geofence events without coordinates or location reports."""
    if not isinstance(events, list) or len(events) > 5000:
        raise GeofenceExchangeError("A maximum of 5000 geofence events can be exported at once")
    output = io.StringIO(newline="")
    columns = ("Tracker", "Zone", "Event", "Timestamp", "Duration minutes")
    writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\r\n")
    writer.writeheader()
    for event in events:
        if not isinstance(event, dict):
            continue
        writer.writerow({
            "Tracker": _spreadsheet_safe_name(event.get("tracker_name")),
            "Zone": _spreadsheet_safe_name(event.get("geofence_name")),
            "Event": _spreadsheet_safe_name(event.get("event")),
            "Timestamp": _spreadsheet_safe_name(event.get("timestamp")),
            "Duration minutes": event.get("duration_minutes") if event.get("duration_minutes") is not None else "",
        })
    return output.getvalue()


def _boolean(value: str | None, field: str, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    raise GeofenceExchangeError(f"{field} must be true or false")


def _value(row: dict[str, str], *names: str) -> str | None:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _number(row: dict[str, str], *names: str) -> float:
    for name in names:
        value = _value(row, name)
        if value is not None:
            try:
                return float(value)
            except ValueError as exc:
                raise GeofenceExchangeError(f"{name} must be a number") from exc
    raise GeofenceExchangeError(f"{names[0]} is required")


def _points(value: str, field: str) -> list[dict[str, float]]:
    if not value.strip():
        raise GeofenceExchangeError(f"{field} must contain a JSON point array")
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError as exc:
        raise GeofenceExchangeError(f"{field} contains invalid JSON") from exc
    if not isinstance(decoded, list):
        raise GeofenceExchangeError(f"{field} must be a JSON array")
    result: list[dict[str, float]] = []
    for index, point in enumerate(decoded):
        if not isinstance(point, dict):
            raise GeofenceExchangeError(f"{field}[{index}] must be an object")
        latitude = point.get("latitude", point.get("lat"))
        longitude = point.get("longitude", point.get("lng"))
        result.append({"latitude": latitude, "longitude": longitude})
    return result


def import_geofences_csv(csv_text: str, tracker_id: str) -> list[dict[str, Any]]:
    """Parse and validate all rows before returning any zones (all-or-nothing)."""
    if not isinstance(csv_text, str):
        raise GeofenceExchangeError("CSV content must be text")
    try:
        encoded = csv_text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise GeofenceExchangeError("CSV must be valid UTF-8 text") from exc
    if not encoded or len(encoded) > _MAX_CSV_BYTES:
        raise GeofenceExchangeError("CSV must be between 1 byte and 512 KiB")
    if not isinstance(tracker_id, str) or not tracker_id:
        raise GeofenceExchangeError("A valid tracker ID is required")

    try:
        reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff"), newline=""), strict=True)
        if reader.fieldnames:
            reader.fieldnames = [str(field or "").strip().lower() for field in reader.fieldnames]
        headers = reader.fieldnames
        if not headers or "name" not in headers or not ({"shape", "type"} & set(headers)):
            raise GeofenceExchangeError("CSV header must include name and shape columns")
        if len(headers) != len(set(headers)):
            raise GeofenceExchangeError("CSV must not contain duplicate column names")

        zones: list[dict[str, Any]] = []
        for row_number, row in enumerate(reader, start=2):
            if row is None or not any(str(value or "").strip() for value in row.values()):
                continue
            if len(zones) >= _MAX_ROWS:
                raise GeofenceExchangeError("CSV may contain at most 100 geofence rows")
            if None in row:
                raise GeofenceExchangeError(f"Row {row_number}: unexpected extra CSV columns")
            try:
                raw_shape = (_value(row, "shape", "type") or "").lower()
                shape = {
                    "circle": "circle",
                    "area": "polygon",
                    "polygon": "polygon",
                    "route": "corridor",
                    "corridor": "corridor",
                }.get(raw_shape)
                if shape is None:
                    raise GeofenceExchangeError("shape must be circle, area, or route")

                name = (_value(row, "name") or "")
                if _value(row, "format_version") == "1" and name.startswith("'") and len(name) > 1 and name[1] in "=+-@":
                    name = name[1:]
                payload: dict[str, Any] = {
                    "name": name,
                    "type": shape,
                    "tracker_id": tracker_id,
                    "enabled": _boolean(_value(row, "enabled"), "enabled", True),
                    "notify_on_entry": _boolean(_value(row, "notify_on_entry", "onentry"), "notify_on_entry", True),
                    "notify_on_exit": _boolean(_value(row, "notify_on_exit", "onexit"), "notify_on_exit", True),
                    "email_enabled": _boolean(_value(row, "email_enabled", "emailenabled"), "email_enabled", False),
                    "dwell_enabled": _boolean(_value(row, "dwell_enabled", "dwellenabled"), "dwell_enabled", False),
                }
                if payload["dwell_enabled"]:
                    dwell_text = _value(row, "dwell_minutes", "dwellminutes") or ""
                    try:
                        payload["dwell_minutes"] = int(dwell_text)
                    except ValueError as exc:
                        raise GeofenceExchangeError("dwell_minutes must be a whole number") from exc

                if shape == "circle":
                    center_text = _value(row, "center")
                    if center_text:
                        try:
                            center = json.loads(center_text)
                        except json.JSONDecodeError as exc:
                            raise GeofenceExchangeError("center contains invalid JSON") from exc
                        if not isinstance(center, dict):
                            raise GeofenceExchangeError("center must be a JSON object")
                        payload["center"] = {
                            "latitude": center.get("latitude", center.get("lat")),
                            "longitude": center.get("longitude", center.get("lng")),
                        }
                    else:
                        payload["center"] = {
                            "latitude": _number(row, "latitude", "center_latitude", "centerlatitude", "center_lat", "center.lat", "lat"),
                            "longitude": _number(row, "longitude", "center_longitude", "centerlongitude", "center_lng", "center.lng", "lng"),
                        }
                    payload["radius_meters"] = _number(row, "radius_meters", "radiusmeters", "radius")
                elif shape == "polygon":
                    payload["vertices"] = _points(row.get("vertices") or row.get("points") or "", "vertices")
                else:
                    payload["path"] = _points(row.get("path") or row.get("points") or "", "path")
                    payload["width_meters"] = _number(row, "width_meters", "widthmeters", "width")
                zones.append(validate_geofence(payload))
            except (GeofenceError, GeofenceExchangeError, TypeError, ValueError) as exc:
                raise GeofenceExchangeError(f"Row {row_number}: {exc}") from exc
        if not zones:
            raise GeofenceExchangeError("CSV contains no geofence rows")
        return zones
    except csv.Error as exc:
        raise GeofenceExchangeError("CSV document is malformed") from exc
