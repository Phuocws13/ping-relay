from __future__ import annotations

import json
import math
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from .email_service import send_message

_EARTH_RADIUS_METERS = 6_371_008.8
_MAX_GEOFENCES = 100
_MAX_GEOFENCE_EVENTS = 5000
_MAX_VISITS = 5000
_EVENT_RETENTION_DAYS = 30
_DEFAULT_MAX_REPORT_GAP_MINUTES = 120
_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class GeofenceError(ValueError):
    """A geofence definition or persistent state is invalid."""


def geofences_path(root: Path) -> Path:
    return root / "data" / "geofences.json"


def geofence_state_path(root: Path) -> Path:
    return root / "data" / "geofence_state.json"


def _aware_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _coordinate(value: Any, label: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GeofenceError(f"{label} must be a number")
    result = float(value)
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise GeofenceError(f"{label} must be between {minimum:g} and {maximum:g}")
    return result


def _point(value: Any, label: str) -> dict[str, float]:
    if not isinstance(value, dict):
        raise GeofenceError(f"{label} must be an object")
    latitude = value.get("latitude", value.get("lat"))
    longitude = value.get("longitude", value.get("lng"))
    return {
        "latitude": _coordinate(latitude, f"{label}.latitude", -90, 90),
        "longitude": _coordinate(longitude, f"{label}.longitude", -180, 180),
    }


def validate_geofence(payload: dict[str, Any], existing_id: str | None = None) -> dict[str, Any]:
    """Validate a private circle or polygon boundary and its alert preferences."""
    if not isinstance(payload, dict):
        raise GeofenceError("Geofence must be a JSON object")
    name = payload.get("name")
    if not isinstance(name, str):
        raise GeofenceError("Geofence name must be text")
    name = name.strip()
    if not 1 <= len(name) <= 60 or any(ord(char) < 32 for char in name):
        raise GeofenceError("Geofence name must contain 1–60 printable characters")

    raw_id = existing_id or payload.get("id") or uuid.uuid4().hex[:12]
    if not isinstance(raw_id, str) or not _ID_PATTERN.fullmatch(raw_id):
        raise GeofenceError("Geofence ID must use up to 32 lowercase letters, numbers, hyphens, or underscores")

    tracker_id = payload.get("tracker_id", "default")
    if not isinstance(tracker_id, str) or not _ID_PATTERN.fullmatch(tracker_id):
        raise GeofenceError("tracker_id must be a valid tracker ID")

    shape = payload.get("type", "circle")
    if not isinstance(shape, str) or shape not in {"circle", "polygon", "corridor"}:
        raise GeofenceError("Geofence type must be circle, polygon, or corridor")

    normalized: dict[str, Any] = {
        "id": raw_id,
        "name": name,
        "type": shape,
        "tracker_id": tracker_id,
        "enabled": payload.get("enabled", True),
        "notify_on_entry": payload.get("notify_on_entry", True),
        "notify_on_exit": payload.get("notify_on_exit", True),
        "email_enabled": payload.get("email_enabled", False),
        "dwell_enabled": payload.get("dwell_enabled", False),
        "dwell_minutes": payload.get("dwell_minutes"),
        "created_at": payload.get("created_at") or datetime.now(timezone.utc).isoformat(),
        "updated_at": payload.get("updated_at") or datetime.now(timezone.utc).isoformat(),
    }
    for key in ("enabled", "notify_on_entry", "notify_on_exit", "email_enabled", "dwell_enabled"):
        if not isinstance(normalized[key], bool):
            raise GeofenceError(f"{key} must be true or false")

    if normalized["dwell_enabled"]:
        dwell_minutes = payload.get("dwell_minutes")
        if isinstance(dwell_minutes, bool) or not isinstance(dwell_minutes, int) or not 5 <= dwell_minutes <= 10080:
            raise GeofenceError("dwell_minutes must be a whole number between 5 and 10080")
        normalized["dwell_minutes"] = dwell_minutes
    else:
        normalized["dwell_minutes"] = None

    if shape == "circle":
        normalized["center"] = _point(payload.get("center"), "center")
        normalized["radius_meters"] = _coordinate(payload.get("radius_meters"), "radius_meters", 10, 100000)
    elif shape == "corridor":
        raw_path = payload.get("path")
        if not isinstance(raw_path, list) or not 2 <= len(raw_path) <= 1000:
            raise GeofenceError("A corridor needs between 2 and 1000 path points")
        path = [_point(value, f"path[{index}]") for index, value in enumerate(raw_path)]
        if any(
            path[index]["latitude"] == path[index + 1]["latitude"]
            and path[index]["longitude"] == path[index + 1]["longitude"]
            for index in range(len(path) - 1)
        ):
            raise GeofenceError("Consecutive corridor points must be different")
        length_meters = sum(
            haversine_meters(
                path[index]["latitude"], path[index]["longitude"],
                path[index + 1]["latitude"], path[index + 1]["longitude"],
            )
            for index in range(len(path) - 1)
        )
        if length_meters > 10_000_000:
            raise GeofenceError("Corridor paths cannot exceed 10000 kilometres")
        normalized["path"] = path
        normalized["width_meters"] = _coordinate(payload.get("width_meters"), "width_meters", 500, 20000)
    else:
        vertices = payload.get("vertices")
        if not isinstance(vertices, list) or not 3 <= len(vertices) <= 500:
            raise GeofenceError("A polygon needs between 3 and 500 vertices")
        points = [_point(value, f"vertices[{index}]") for index, value in enumerate(vertices)]
        distinct = {(point["latitude"], point["longitude"]) for point in points}
        if len(distinct) < 3:
            raise GeofenceError("A polygon needs at least three distinct vertices")
        longitude_values = [point["longitude"] for point in points]
        if max(longitude_values) - min(longitude_values) >= 180:
            raise GeofenceError("Polygon longitude span must be less than 180 degrees")
        if len(distinct) != len(points):
            raise GeofenceError("Polygon vertices must not repeat")
        _validate_polygon_geometry(points)
        normalized["vertices"] = points
    return normalized


def _read_document(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if path.is_symlink():
        raise GeofenceError("Geofence storage file must not be a symbolic link")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return json.loads(json.dumps(default))
    except (OSError, UnicodeDecodeError) as exc:
        raise GeofenceError("Could not read private geofence storage") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GeofenceError("Private geofence storage contains invalid JSON") from exc
    if not isinstance(value, dict):
        raise GeofenceError("Private geofence storage must contain a JSON object")
    return value


def _atomic_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise GeofenceError("Geofence storage file must not be a symbolic link")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_geofences(path: Path) -> list[dict[str, Any]]:
    document = _read_document(path, {"schema": 1, "geofences": []})
    items = document.get("geofences", [])
    if not isinstance(items, list) or len(items) > _MAX_GEOFENCES:
        raise GeofenceError("Stored geofence list is invalid or exceeds 100 zones")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        zone = validate_geofence(item, str(item.get("id", "")) if isinstance(item, dict) else None)
        if zone["id"] in seen:
            raise GeofenceError("Stored geofence IDs must be unique")
        seen.add(zone["id"])
        result.append(zone)
    return result


def save_geofences(path: Path, zones: list[dict[str, Any]]) -> None:
    if not isinstance(zones, list) or len(zones) > _MAX_GEOFENCES:
        raise GeofenceError("A maximum of 100 geofences is supported")
    normalized = [validate_geofence(zone, zone.get("id")) for zone in zones]
    ids = [zone["id"] for zone in normalized]
    if len(set(ids)) != len(ids):
        raise GeofenceError("Geofence IDs must be unique")
    _atomic_write(path, {"schema": 1, "geofences": normalized})


def haversine_meters(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    phi_a, phi_b = math.radians(lat_a), math.radians(lat_b)
    delta_phi = math.radians(lat_b - lat_a)
    delta_lambda = math.radians(lon_b - lon_a)
    value = math.sin(delta_phi / 2) ** 2 + math.cos(phi_a) * math.cos(phi_b) * math.sin(delta_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_METERS * math.asin(math.sqrt(min(1.0, max(0.0, value))))


def _polygon_cross(a: dict[str, float], b: dict[str, float], c: dict[str, float]) -> float:
    return (
        (b["longitude"] - a["longitude"]) * (c["latitude"] - a["latitude"])
        - (b["latitude"] - a["latitude"]) * (c["longitude"] - a["longitude"])
    )


def _polygon_segments_intersect(
    a: dict[str, float], b: dict[str, float],
    c: dict[str, float], d: dict[str, float],
) -> bool:
    epsilon = 1e-12
    ab_c = _polygon_cross(a, b, c)
    ab_d = _polygon_cross(a, b, d)
    cd_a = _polygon_cross(c, d, a)
    cd_b = _polygon_cross(c, d, b)
    if ((ab_c > epsilon and ab_d < -epsilon) or (ab_c < -epsilon and ab_d > epsilon)) and (
        (cd_a > epsilon and cd_b < -epsilon) or (cd_a < -epsilon and cd_b > epsilon)
    ):
        return True

    def on_segment(start, end, point, cross):
        return (
            abs(cross) <= epsilon
            and min(start["longitude"], end["longitude"]) - epsilon
            <= point["longitude"] <= max(start["longitude"], end["longitude"]) + epsilon
            and min(start["latitude"], end["latitude"]) - epsilon
            <= point["latitude"] <= max(start["latitude"], end["latitude"]) + epsilon
        )

    return (
        on_segment(a, b, c, ab_c)
        or on_segment(a, b, d, ab_d)
        or on_segment(c, d, a, cd_a)
        or on_segment(c, d, b, cd_b)
    )


def _validate_polygon_geometry(vertices: list[dict[str, float]]) -> None:
    """Reject zero-area or self-intersecting polygons before they reach the map."""
    count = len(vertices)
    area_twice = sum(
        vertices[index]["longitude"] * vertices[(index + 1) % count]["latitude"]
        - vertices[(index + 1) % count]["longitude"] * vertices[index]["latitude"]
        for index in range(count)
    )
    if abs(area_twice) <= 1e-12:
        raise GeofenceError("Polygon corners must enclose a non-zero area")
    for first in range(count):
        a = vertices[first]
        b = vertices[(first + 1) % count]
        for second in range(first + 1, count):
            # Adjacent edges share their intended endpoint and are not crossings.
            if second == (first + 1) % count or (second + 1) % count == first:
                continue
            c = vertices[second]
            d = vertices[(second + 1) % count]
            if _polygon_segments_intersect(a, b, c, d):
                raise GeofenceError("Polygon edges must not cross or touch")


def _inside_polygon(latitude: float, longitude: float, vertices: list[dict[str, float]]) -> bool:
    inside = False
    previous = vertices[-1]
    for current in vertices:
        y1, x1 = previous["latitude"], previous["longitude"]
        y2, x2 = current["latitude"], current["longitude"]
        if (y1 > latitude) != (y2 > latitude):
            intersection = (x2 - x1) * (latitude - y1) / (y2 - y1) + x1
            if longitude < intersection:
                inside = not inside
        previous = current
    return inside


def _distance_to_segment_meters(
    latitude: float, longitude: float,
    start: dict[str, float], end: dict[str, float],
) -> float:
    """Project a route segment into a local tangent plane around the location fix."""
    earth = _EARTH_RADIUS_METERS
    mean_latitude = math.radians((latitude + start["latitude"] + end["latitude"]) / 3)
    scale_x = earth * math.cos(mean_latitude)
    ax = math.radians(start["longitude"] - longitude) * scale_x
    ay = math.radians(start["latitude"] - latitude) * earth
    bx = math.radians(end["longitude"] - longitude) * scale_x
    by = math.radians(end["latitude"] - latitude) * earth
    dx, dy = bx - ax, by - ay
    length_squared = dx * dx + dy * dy
    if length_squared <= 1e-12:
        return math.hypot(ax, ay)
    projection = max(0.0, min(1.0, -(ax * dx + ay * dy) / length_squared))
    return math.hypot(ax + projection * dx, ay + projection * dy)


def geofence_contains(zone: dict[str, Any], latitude: float, longitude: float,
                      was_inside: bool | None = None) -> bool:
    if zone["type"] == "polygon":
        return _inside_polygon(latitude, longitude, zone["vertices"])
    if zone["type"] == "corridor":
        path = zone["path"]
        distance = min(
            _distance_to_segment_meters(latitude, longitude, path[index], path[index + 1])
            for index in range(len(path) - 1)
        )
        return distance <= float(zone["width_meters"]) / 2
    center = zone["center"]
    distance = haversine_meters(
        latitude, longitude, center["latitude"], center["longitude"]
    )
    radius = float(zone["radius_meters"])
    # Hysteresis reduces repeated enter/exit alerts caused by crowdsourced
    # location jitter around a boundary.
    margin = min(50.0, radius * 0.2)
    threshold = radius + margin if was_inside else max(0.0, radius - margin)
    return distance <= threshold


def _duration_minutes(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds() // 60))


def evaluate_geofences(
    state_path: Path,
    zones: list[dict[str, Any]],
    report: dict[str, Any],
    tracker_id: str,
    tracker_name: str,
    *,
    max_report_age_minutes: int = 360,
    max_gap_minutes: int = _DEFAULT_MAX_REPORT_GAP_MINUTES,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Apply one new, recent report to the local zone state and return transitions.

    A first observation establishes a baseline and does not create a false
    arrival/departure alert. Gaps longer than the configured observation window
    also re-baseline instead of guessing what happened between sightings.
    """
    timestamp = _aware_time(report.get("last_reported_at"))
    if report.get("is_test") is True or timestamp is None:
        return []
    if report.get("is_inaccurate") is True or report.get("is_old") is True:
        return []
    accuracy = report.get("accuracy_meters")
    if isinstance(accuracy, (int, float)) and not isinstance(accuracy, bool) and accuracy > 500:
        return []
    if isinstance(max_report_age_minutes, bool) or not isinstance(max_report_age_minutes, int) or max_report_age_minutes < 1:
        raise GeofenceError("max_report_age_minutes must be a positive integer")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    age_minutes = (current - timestamp).total_seconds() / 60
    if age_minutes < -5 or age_minutes > max_report_age_minutes:
        return []

    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    states = document.get("states")
    events = document.get("events")
    visits = document.get("visits")
    if not isinstance(states, dict) or not isinstance(events, list) or not isinstance(visits, list):
        raise GeofenceError("Stored geofence state has an invalid structure")

    # Index the newest open visit per zone once; the evaluator previously
    # rescanned the full visit list for every zone transition and refresh.
    open_visits_by_key: dict[str, dict[str, Any]] = {}
    for visit in reversed(visits):
        if not isinstance(visit, dict) or visit.get("tracker_id") != tracker_id or visit.get("exit_at") is not None:
            continue
        zone_id = visit.get("geofence_id")
        if isinstance(zone_id, str):
            open_visits_by_key.setdefault(tracker_id + "::" + zone_id, visit)

    created: list[dict[str, Any]] = []
    state_changed = False
    for zone in zones:
        if not zone.get("enabled", True) or zone.get("tracker_id") != tracker_id:
            continue
        key = tracker_id + "::" + zone["id"]
        prior = states.get(key)
        was_inside = prior.get("inside") if isinstance(prior, dict) else None
        prior_time = _aware_time(prior.get("last_reported_at")) if isinstance(prior, dict) else None
        if prior_time is not None and timestamp <= prior_time:
            continue

        state_changed = True
        latitude = float(report["latitude"])
        longitude = float(report["longitude"])
        is_inside = geofence_contains(zone, latitude, longitude, was_inside)
        gap_minutes = (timestamp - prior_time).total_seconds() / 60 if prior_time else None
        baseline = prior is None or (gap_minutes is not None and gap_minutes > max_gap_minutes)
        if baseline:
            if prior is not None:
                open_visit = open_visits_by_key.pop(key, None)
                if open_visit is not None:
                    open_visit["status"] = "interrupted"
                    open_visit["observed_until"] = prior_time.isoformat() if prior_time else None
                    visit_start = _aware_time(open_visit.get("entry_at"))
                    if visit_start is not None and prior_time is not None:
                        open_visit["duration_minutes"] = _duration_minutes(visit_start, prior_time)
            if is_inside:
                visit = {
                    "id": uuid.uuid4().hex,
                    "tracker_id": tracker_id,
                    "tracker_name": tracker_name,
                    "geofence_id": zone["id"],
                    "geofence_name": zone["name"],
                    "entry_at": timestamp.isoformat(),
                    "exit_at": None,
                    "duration_minutes": None,
                    "status": "inside",
                    "estimated_start": True,
                    "last_observed_at": timestamp.isoformat(),
                }
                visits.append(visit)
                open_visits_by_key[key] = visit
            states[key] = {
                "inside": is_inside,
                "last_reported_at": timestamp.isoformat(),
                "visit_started_at": timestamp.isoformat() if is_inside else None,
                "outside_since": None if is_inside else timestamp.isoformat(),
                "dwell_notified_at": None,
            }
            continue

        if is_inside != bool(was_inside):
            event_type = "entry" if is_inside else "exit"
            event = {
                "id": uuid.uuid4().hex,
                "event": event_type,
                "tracker_id": tracker_id,
                "tracker_name": tracker_name,
                "geofence_id": zone["id"],
                "geofence_name": zone["name"],
                "timestamp": timestamp.isoformat(),
                "duration_minutes": None,
            }
            if is_inside:
                visit = {
                    "id": uuid.uuid4().hex,
                    "tracker_id": tracker_id,
                    "tracker_name": tracker_name,
                    "geofence_id": zone["id"],
                    "geofence_name": zone["name"],
                    "entry_at": timestamp.isoformat(),
                    "exit_at": None,
                    "duration_minutes": None,
                    "status": "inside",
                    "estimated_start": False,
                    "last_observed_at": timestamp.isoformat(),
                }
                visits.append(visit)
                open_visits_by_key[key] = visit
                states[key]["visit_started_at"] = timestamp.isoformat()
                states[key]["outside_since"] = None
                states[key]["dwell_notified_at"] = None
            else:
                visit_start = _aware_time(prior.get("visit_started_at")) if isinstance(prior, dict) else None
                if visit_start is not None:
                    duration = _duration_minutes(visit_start, timestamp)
                    event["duration_minutes"] = duration
                    open_visit = open_visits_by_key.pop(key, None)
                    if open_visit is not None:
                        open_visit["exit_at"] = timestamp.isoformat()
                        open_visit["last_observed_at"] = timestamp.isoformat()
                        open_visit["duration_minutes"] = duration
                        open_visit["status"] = "completed"
                        event["estimated_start"] = bool(open_visit.get("estimated_start"))
                states[key]["visit_started_at"] = None
                states[key]["outside_since"] = timestamp.isoformat()
                states[key]["dwell_notified_at"] = None
            events.append(event)
            created.append(event)

        states[key]["inside"] = is_inside
        states[key]["last_reported_at"] = timestamp.isoformat()
        if is_inside:
            states[key]["outside_since"] = None
            states[key]["dwell_notified_at"] = None
            open_visit = open_visits_by_key.get(key)
            if open_visit is not None and open_visit.get("status") == "inside":
                open_visit["last_observed_at"] = timestamp.isoformat()
        else:
            outside_since = _aware_time(states[key].get("outside_since"))
            if outside_since is None:
                outside_since = timestamp
                states[key]["outside_since"] = timestamp.isoformat()
            dwell_notified = states[key].get("dwell_notified_at")
            if zone.get("dwell_enabled") and not dwell_notified:
                dwell_minutes = int(zone.get("dwell_minutes") or 0)
                observed_outside_minutes = _duration_minutes(outside_since, timestamp)
                if dwell_minutes >= 5 and observed_outside_minutes >= dwell_minutes:
                    dwell_event = {
                        "id": uuid.uuid4().hex,
                        "event": "dwell",
                        "tracker_id": tracker_id,
                        "tracker_name": tracker_name,
                        "geofence_id": zone["id"],
                        "geofence_name": zone["name"],
                        "timestamp": timestamp.isoformat(),
                        "duration_minutes": observed_outside_minutes,
                    }
                    events.append(dwell_event)
                    created.append(dwell_event)
                    states[key]["dwell_notified_at"] = timestamp.isoformat()

    cutoff = current - timedelta(days=_EVENT_RETENTION_DAYS)
    retained_events: list[dict[str, Any]] = []
    for event in events:
        occurred_at = _aware_time(event.get("timestamp"))
        if occurred_at is not None and occurred_at >= cutoff:
            retained_events.append(event)
    retained_events = retained_events[-_MAX_GEOFENCE_EVENTS:]

    retained_visits: list[dict[str, Any]] = []
    for visit in visits:
        entered_at = _aware_time(visit.get("entry_at"))
        if entered_at is not None and (entered_at >= cutoff or visit.get("exit_at") is None):
            retained_visits.append(visit)
    retained_visits = retained_visits[-_MAX_VISITS:]
    if state_changed or len(retained_events) != len(events) or len(retained_visits) != len(visits):
        document["events"] = retained_events
        document["visits"] = retained_visits
        _atomic_write(state_path, document)
    return created


def geofence_state_summary(state_path: Path, zones: list[dict[str, Any]],
                           tracker_id: str) -> dict[str, dict[str, Any]]:
    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    states = document.get("states", {})
    result: dict[str, dict[str, Any]] = {}
    if not isinstance(states, dict):
        return result
    for zone in zones:
        if zone.get("tracker_id") != tracker_id:
            continue
        state = states.get(tracker_id + "::" + zone["id"])
        if isinstance(state, dict):
            result[zone["id"]] = {
                "inside": bool(state.get("inside")),
                "last_reported_at": state.get("last_reported_at"),
                "visit_started_at": state.get("visit_started_at"),
                "outside_since": state.get("outside_since"),
                "dwell_notified_at": state.get("dwell_notified_at"),
            }
    return result


def geofence_visits(state_path: Path, tracker_id: str, geofence_id: str | None = None,
                    start_time: datetime | None = None, end_time: datetime | None = None) -> list[dict[str, Any]]:
    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    visits = document.get("visits", [])
    if not isinstance(visits, list):
        raise GeofenceError("Stored geofence visits have an invalid structure")
    start = start_time.astimezone(timezone.utc) if start_time else None
    end = end_time.astimezone(timezone.utc) if end_time else None
    result: list[dict[str, Any]] = []
    for visit in visits:
        if not isinstance(visit, dict) or visit.get("tracker_id") != tracker_id:
            continue
        if geofence_id and visit.get("geofence_id") != geofence_id:
            continue
        entered = _aware_time(visit.get("entry_at"))
        exited = _aware_time(visit.get("exit_at"))
        observed_until = _aware_time(visit.get("observed_until"))
        last_observed = _aware_time(visit.get("last_observed_at")) or entered
        effective_end = exited or observed_until or last_observed
        if entered is None or (start and effective_end < start) or (end and entered >= end):
            continue
        item = dict(visit)
        if exited is None:
            if item.get("status") == "interrupted":
                item["duration_minutes"] = (
                    _duration_minutes(entered, observed_until)
                    if observed_until is not None else int(item.get("duration_minutes") or 0)
                )
            else:
                # Show the span between sightings, not wall-clock time since the
                # last report. A quiet/stale tracker must not accrue visit duration.
                item["duration_minutes"] = _duration_minutes(entered, last_observed)
                item["status"] = "last_seen_inside"
        result.append(item)
    result.sort(key=lambda item: item["entry_at"], reverse=True)
    return result


def geofence_events(state_path: Path, tracker_id: str, geofence_id: str | None = None,
                    start_time: datetime | None = None, end_time: datetime | None = None) -> list[dict[str, Any]]:
    """Return all retained events for one tracker, optionally filtered by zone and time."""
    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    events = document.get("events", [])
    if not isinstance(events, list):
        raise GeofenceError("Stored geofence events have an invalid structure")
    start = start_time.astimezone(timezone.utc) if start_time else None
    end = end_time.astimezone(timezone.utc) if end_time else None
    result: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict) or event.get("tracker_id") != tracker_id:
            continue
        if geofence_id and event.get("geofence_id") != geofence_id:
            continue
        occurred_at = _aware_time(event.get("timestamp"))
        if occurred_at is None or (start and occurred_at < start) or (end and occurred_at >= end):
            continue
        result.append(dict(event))
    result.sort(
        key=lambda item: _aware_time(item.get("timestamp")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return result


def recent_geofence_events(state_path: Path, tracker_id: str,
                           geofence_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    events = document.get("events", [])
    if not isinstance(events, list):
        raise GeofenceError("Stored geofence events have an invalid structure")
    selected = [
        dict(event) for event in events
        if isinstance(event, dict) and event.get("tracker_id") == tracker_id
        and (geofence_id is None or event.get("geofence_id") == geofence_id)
    ]
    selected.sort(key=lambda item: str(item.get("timestamp", "")), reverse=True)
    return selected[:max(1, min(200, limit))]


def geofence_dashboard_summary(
    state_path: Path,
    zones: list[dict[str, Any]],
    tracker_id: str,
    *,
    visit_limit: int = 20,
    event_limit: int = 20,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Read geofence state once and aggregate dashboard summaries in one pass."""
    if isinstance(visit_limit, bool) or not isinstance(visit_limit, int) or visit_limit < 1:
        raise GeofenceError("visit_limit must be a positive integer")
    if isinstance(event_limit, bool) or not isinstance(event_limit, int) or event_limit < 1:
        raise GeofenceError("event_limit must be a positive integer")

    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    states = document.get("states", {})
    events = document.get("events", [])
    visits = document.get("visits", [])
    if not isinstance(events, list):
        raise GeofenceError("Stored geofence events have an invalid structure")
    if not isinstance(visits, list):
        raise GeofenceError("Stored geofence visits have an invalid structure")

    zone_ids = {
        zone["id"] for zone in zones
        if zone.get("tracker_id") == tracker_id and isinstance(zone.get("id"), str)
    }
    state_summary: dict[str, dict[str, Any]] = {}
    if isinstance(states, dict):
        for zone_id in zone_ids:
            state = states.get(tracker_id + "::" + zone_id)
            if isinstance(state, dict):
                state_summary[zone_id] = {
                    "inside": bool(state.get("inside")),
                    "last_reported_at": state.get("last_reported_at"),
                    "visit_started_at": state.get("visit_started_at"),
                    "outside_since": state.get("outside_since"),
                    "dwell_notified_at": state.get("dwell_notified_at"),
                }

    visits_by_zone: dict[str, list[dict[str, Any]]] = {zone_id: [] for zone_id in zone_ids}
    for visit in visits:
        if not isinstance(visit, dict) or visit.get("tracker_id") != tracker_id:
            continue
        zone_id = visit.get("geofence_id")
        if not isinstance(zone_id, str) or zone_id not in visits_by_zone:
            continue
        entered = _aware_time(visit.get("entry_at"))
        if entered is None:
            continue
        exited = _aware_time(visit.get("exit_at"))
        observed_until = _aware_time(visit.get("observed_until"))
        last_observed = _aware_time(visit.get("last_observed_at")) or entered
        item = dict(visit)
        if exited is None:
            if item.get("status") == "interrupted":
                item["duration_minutes"] = (
                    _duration_minutes(entered, observed_until)
                    if observed_until is not None else int(item.get("duration_minutes") or 0)
                )
            else:
                # A stale tracker must not accrue wall-clock visit duration.
                item["duration_minutes"] = _duration_minutes(entered, last_observed)
                item["status"] = "last_seen_inside"
        visits_by_zone[zone_id].append(item)

    events_by_zone: dict[str, list[dict[str, Any]]] = {zone_id: [] for zone_id in zone_ids}
    for event in events:
        if not isinstance(event, dict) or event.get("tracker_id") != tracker_id:
            continue
        zone_id = event.get("geofence_id")
        if isinstance(zone_id, str) and zone_id in events_by_zone:
            events_by_zone[zone_id].append(dict(event))

    visit_display_limit = min(1000, visit_limit)
    event_display_limit = min(200, event_limit)
    summaries: dict[str, dict[str, Any]] = {}
    for zone_id in zone_ids:
        zone_visits = visits_by_zone[zone_id]
        zone_visits.sort(key=lambda item: item["entry_at"], reverse=True)
        zone_events = events_by_zone[zone_id]
        zone_events.sort(key=lambda item: str(item.get("timestamp", "")), reverse=True)
        summaries[zone_id] = {
            "visit_count": len(zone_visits),
            "total_visit_minutes": sum(
                int(visit.get("duration_minutes") or 0) for visit in zone_visits
            ),
            "visits": zone_visits[:visit_display_limit],
            "recent_events": zone_events[:event_display_limit],
        }
    return state_summary, summaries


def reset_geofence_monitoring_state(state_path: Path, geofence_id: str) -> None:
    """Reset current state after a boundary/enable change while retaining completed visit records."""
    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    states = document.get("states", {})
    if not isinstance(states, dict):
        raise GeofenceError("Stored geofence state has an invalid structure")
    last_times = {
        key.split("::", 1)[0]: _aware_time(value.get("last_reported_at"))
        for key, value in states.items()
        if key.endswith("::" + geofence_id) and isinstance(value, dict)
    }
    for key in list(states):
        if key.endswith("::" + geofence_id):
            states.pop(key, None)
    visits = document.get("visits", [])
    if isinstance(visits, list):
        for visit in visits:
            if visit.get("geofence_id") == geofence_id and visit.get("exit_at") is None:
                visit["status"] = "interrupted"
                prior_time = last_times.get(str(visit.get("tracker_id")))
                visit["observed_until"] = prior_time.isoformat() if prior_time else visit.get("last_observed_at")
                visit_start = _aware_time(visit.get("entry_at"))
                observed_until = prior_time or _aware_time(visit.get("last_observed_at"))
                if visit_start is not None and observed_until is not None:
                    visit["duration_minutes"] = _duration_minutes(visit_start, observed_until)
    _atomic_write(state_path, document)


def reset_geofence_dwell_tracking_state(state_path: Path, geofence_id: str) -> None:
    """Restart only the dwell observation window when its settings change."""
    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    states = document.get("states", {})
    if not isinstance(states, dict):
        raise GeofenceError("Stored geofence state has an invalid structure")
    for key, state in states.items():
        if key.endswith("::" + geofence_id) and isinstance(state, dict):
            state["outside_since"] = None
            state["dwell_notified_at"] = None
    _atomic_write(state_path, document)


def remove_geofence_state(state_path: Path, geofence_id: str) -> None:
    document = _read_document(state_path, {"schema": 1, "states": {}, "events": [], "visits": []})
    states = document.get("states", {})
    if not isinstance(states, dict):
        raise GeofenceError("Stored geofence state has an invalid structure")
    for key in list(states):
        if key.endswith("::" + geofence_id):
            states.pop(key, None)
    for field in ("events", "visits"):
        items = document.get(field, [])
        if isinstance(items, list):
            document[field] = [item for item in items if item.get("geofence_id") != geofence_id]
    _atomic_write(state_path, document)


def build_geofence_email(event: dict[str, Any], config: dict[str, Any]) -> EmailMessage:
    email_config = config["email"]
    zone_name = str(event.get("geofence_name", "Geofence"))
    tracker_name = str(event.get("tracker_name", "Tracker"))
    event_type = event.get("event")
    route_event = event.get("geofence_type") == "corridor"
    if route_event:
        action = (
            "back on the route" if event_type == "entry"
            else "left the route" if event_type == "exit"
            else "still off the route"
        )
        summary = (
            f"{tracker_name} is back on the route '{zone_name}'."
            if event_type == "entry"
            else f"{tracker_name} left the route '{zone_name}'."
            if event_type == "exit"
            else f"{tracker_name} is still off the route '{zone_name}'."
        )
    else:
        action = "entered" if event_type == "entry" else "exited" if event_type == "exit" else "is still outside"
        summary = f"{tracker_name} {action} the geofence '{zone_name}'."
    subject = f"PingRelay Geofence: {tracker_name} {action} {zone_name}"
    if "\r" in subject or "\n" in subject:
        raise GeofenceError("Geofence email subject contains an invalid line break")
    message = EmailMessage()
    message["From"] = str(email_config["sender"]).strip()
    message["To"] = ", ".join(str(item).strip() for item in email_config["recipients"])
    message["Subject"] = subject[:180]
    message["Date"] = datetime.now().astimezone().strftime("%a, %d %b %Y %H:%M:%S %z")
    duration = event.get("duration_minutes")
    details = (
        f"Outside state observed across fresh reports for {duration} minute(s)."
        if event_type == "dwell" and duration is not None
        else f"Visit duration: {duration} minute(s)." if duration is not None
        else "Visit duration will be available after an exit report."
    )
    message.set_content(
        f"{summary}\n"
        f"Reported at: {event.get('timestamp', 'Unknown time')}\n"
        f"{details}\n\n"
        "This alert is based on the latest location report. Crowdsourced location updates may be delayed."
    )
    return message


def deliver_geofence_alert(event: dict[str, Any], zone: dict[str, Any],
                           config: dict[str, Any], logger: Any) -> None:
    if not zone.get("email_enabled", False):
        return
    if event.get("event") == "entry" and not zone.get("notify_on_entry", True):
        return
    if event.get("event") == "exit" and not zone.get("notify_on_exit", True):
        return
    if event.get("event") == "dwell" and not zone.get("dwell_enabled", False):
        return
    email_event = dict(event)
    email_event["geofence_type"] = zone.get("type")
    send_message(build_geofence_email(email_event, config), config, logger)
