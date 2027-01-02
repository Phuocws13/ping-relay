from __future__ import annotations

from datetime import datetime, timezone
from math import asin, atan, cos, degrees, exp, floor, log, pi, radians, sin, sqrt, tan
from typing import Any

_EARTH_RADIUS_METERS = 6_371_008.8
_DEFAULT_STOP_RADIUS_METERS = 100.0
_DEFAULT_MIN_STOP_MINUTES = 15.0
_DEFAULT_MAX_GAP_MINUTES = 120.0
_DEFAULT_MIN_TRIP_METERS = 300.0
_MAX_ANALYSIS_POINTS = 20_000
_MAX_ANALYSIS_ACCURACY_METERS = 500.0


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def haversine_meters(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    """Return great-circle distance between two WGS84 coordinates."""
    phi_a, phi_b = radians(lat_a), radians(lat_b)
    delta_phi = radians(lat_b - lat_a)
    delta_lambda = radians(lon_b - lon_a)
    value = sin(delta_phi / 2) ** 2 + cos(phi_a) * cos(phi_b) * sin(delta_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_METERS * asin(sqrt(min(1.0, max(0.0, value))))


def analyze_location_history(
    entries: list[dict[str, Any]],
    *,
    stop_radius_meters: float = _DEFAULT_STOP_RADIUS_METERS,
    min_stop_duration_minutes: float = _DEFAULT_MIN_STOP_MINUTES,
    max_gap_minutes: float = _DEFAULT_MAX_GAP_MINUTES,
    min_trip_distance_meters: float = _DEFAULT_MIN_TRIP_METERS,
) -> dict[str, Any]:
    """Summarize observed reports into cautious stop/trip estimates.

    A stop requires at least two accurate-enough reports within the configured
    radius and a minimum observed time window. Consecutive reports separated by
    a long gap are never connected for distance or trip estimates. These are
    summaries of sightings, not reconstructed GPS tracks or proof of continuous
    presence at a location.
    """
    thresholds = (stop_radius_meters, min_stop_duration_minutes, max_gap_minutes, min_trip_distance_meters)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in thresholds):
        raise ValueError("Movement analysis thresholds must be numeric")
    if (stop_radius_meters <= 0 or min_stop_duration_minutes <= 0 or max_gap_minutes <= 0
            or min_trip_distance_meters <= 0 or max_gap_minutes > 7 * 24 * 60):
        raise ValueError("Movement analysis thresholds are outside the supported range")

    points: list[dict[str, Any]] = []
    excluded_quality = 0
    invalid_points = 0
    for original_index, entry in enumerate(entries[-_MAX_ANALYSIS_POINTS:]):
        if not isinstance(entry, dict):
            invalid_points += 1
            continue
        timestamp = _timestamp(entry.get("last_reported_at"))
        latitude, longitude = entry.get("latitude"), entry.get("longitude")
        if (timestamp is None or isinstance(latitude, bool) or not isinstance(latitude, (int, float))
                or isinstance(longitude, bool) or not isinstance(longitude, (int, float))):
            invalid_points += 1
            continue
        latitude, longitude = float(latitude), float(longitude)
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            invalid_points += 1
            continue
        accuracy = entry.get("accuracy_meters")
        if entry.get("is_inaccurate") is True or entry.get("is_old") is True or (
            isinstance(accuracy, (int, float)) and not isinstance(accuracy, bool)
            and accuracy > _MAX_ANALYSIS_ACCURACY_METERS
        ):
            excluded_quality += 1
            continue
        end_timestamp = _timestamp(entry.get("end_timestamp")) or timestamp
        if end_timestamp < timestamp:
            end_timestamp = timestamp
        points.append({
            "timestamp": timestamp,
            "end_timestamp": end_timestamp,
            "latitude": latitude,
            "longitude": longitude,
            "original_index": original_index,
        })

    points.sort(key=lambda point: (point["timestamp"], point["original_index"]))
    max_gap_seconds = float(max_gap_minutes) * 60
    observed_distance_meters = 0.0
    gaps: list[float] = []
    unobserved_gap_count = 0
    for previous, current in zip(points, points[1:]):
        gap_seconds = max(0.0, (current["timestamp"] - previous["end_timestamp"]).total_seconds())
        gap_minutes = gap_seconds / 60
        gaps.append(gap_minutes)
        if gap_seconds <= max_gap_seconds:
            observed_distance_meters += haversine_meters(
                previous["latitude"], previous["longitude"],
                current["latitude"], current["longitude"],
            )
        else:
            unobserved_gap_count += 1

    stops_internal: list[dict[str, Any]] = []
    index = 0
    while index < len(points):
        cluster = [index]
        sum_lat = points[index]["latitude"]
        sum_lon = points[index]["longitude"]
        next_index = index + 1
        while next_index < len(points):
            previous = points[next_index - 1]
            candidate = points[next_index]
            gap_seconds = (candidate["timestamp"] - previous["timestamp"]).total_seconds()
            if gap_seconds < 0 or gap_seconds > max_gap_seconds:
                break
            center_lat = sum_lat / len(cluster)
            center_lon = sum_lon / len(cluster)
            distance = haversine_meters(
                center_lat, center_lon, candidate["latitude"], candidate["longitude"]
            )
            if distance > stop_radius_meters:
                break
            cluster.append(next_index)
            sum_lat += candidate["latitude"]
            sum_lon += candidate["longitude"]
            next_index += 1

        first = points[cluster[0]]
        last = points[cluster[-1]]
        observed_window = max(0.0, (last["end_timestamp"] - first["timestamp"]).total_seconds() / 60)
        if len(cluster) >= 2 and observed_window >= min_stop_duration_minutes:
            stops_internal.append({
                "start_index": cluster[0],
                "end_index": cluster[-1],
                "start_at": first["timestamp"].isoformat().replace("+00:00", "Z"),
                "end_at": last["end_timestamp"].isoformat().replace("+00:00", "Z"),
                "latitude": round(sum_lat / len(cluster), 6),
                "longitude": round(sum_lon / len(cluster), 6),
                "observed_window_minutes": round(observed_window, 1),
                "report_count": len(cluster),
            })
        index = next_index if next_index > index + 1 else index + 1

    trips: list[dict[str, Any]] = []
    for stop_index, (origin, destination) in enumerate(zip(stops_internal, stops_internal[1:]), start=1):
        route_points = points[origin["end_index"]:destination["start_index"] + 1]
        if len(route_points) < 2:
            continue
        route_gaps = [
            max(0.0, (b["timestamp"] - a["end_timestamp"]).total_seconds())
            for a, b in zip(route_points, route_points[1:])
        ]
        if any(gap < 0 or gap > max_gap_seconds for gap in route_gaps):
            continue
        distance_meters = sum(
            haversine_meters(a["latitude"], a["longitude"], b["latitude"], b["longitude"])
            for a, b in zip(route_points, route_points[1:])
        )
        if distance_meters < min_trip_distance_meters:
            continue
        trips.append({
            "from_stop": stop_index,
            "to_stop": stop_index + 1,
            "start_at": route_points[0]["timestamp"].isoformat().replace("+00:00", "Z"),
            "end_at": route_points[-1]["end_timestamp"].isoformat().replace("+00:00", "Z"),
            "distance_km": round(distance_meters / 1000, 2),
            "observed_window_minutes": round(
                max(0.0, (route_points[-1]["end_timestamp"] - route_points[0]["timestamp"]).total_seconds() / 60), 1
            ),
            "report_count": len(route_points),
        })

    stops = [
        {key: value for key, value in stop.items() if key not in {"start_index", "end_index"}}
        for stop in stops_internal
    ]
    return {
        "summary": {
            "total_reports": len(entries),
            "usable_reports": len(points),
            "excluded_low_quality_reports": excluded_quality,
            "invalid_reports": invalid_points,
            "detected_stops": len(stops),
            "detected_trips": len(trips),
            "estimated_straight_line_km": round(observed_distance_meters / 1000, 2),
            "largest_gap_minutes": round(max(gaps), 1) if gaps else 0.0,
            "unobserved_gap_count": unobserved_gap_count,
        },
        "stops": stops,
        "trips": trips,
        "thresholds": {
            "stop_radius_meters": float(stop_radius_meters),
            "minimum_stop_minutes": float(min_stop_duration_minutes),
            "maximum_connected_gap_minutes": float(max_gap_minutes),
            "minimum_trip_distance_meters": float(min_trip_distance_meters),
            "maximum_accuracy_meters": _MAX_ANALYSIS_ACCURACY_METERS,
        },
    }


_MERCATOR_RADIUS_METERS = 6_378_137.0
_MERCATOR_MAX_LATITUDE = 85.0511287798066
_MAX_HEATMAP_POINTS = 20_000


def build_location_heatmap(
    entries: list[dict[str, Any]],
    *,
    cell_size_meters: float = 120.0,
    max_cells: int = 400,
) -> dict[str, Any]:
    """Aggregate saved sightings into a bounded Web Mercator density grid.

    The caller supplies an already date- and tracker-filtered history window.
    No route is interpolated and no additional data is persisted.
    """
    if not isinstance(entries, list):
        raise ValueError("Heatmap entries must be a list")
    if (
        isinstance(cell_size_meters, bool)
        or not isinstance(cell_size_meters, (int, float))
        or not 25 <= cell_size_meters <= 5_000
    ):
        raise ValueError("Heatmap cell size must be between 25 and 5,000 metres")
    if isinstance(max_cells, bool) or not isinstance(max_cells, int) or not 4 <= max_cells <= 1_000:
        raise ValueError("Heatmap cell limit must be between 4 and 1,000")

    projected: list[tuple[float, float]] = []
    excluded_quality = 0
    invalid_points = 0
    for entry in entries[-_MAX_HEATMAP_POINTS:]:
        if not isinstance(entry, dict):
            invalid_points += 1
            continue
        timestamp = _timestamp(entry.get("last_reported_at"))
        latitude = entry.get("latitude")
        longitude = entry.get("longitude")
        if (
            timestamp is None
            or isinstance(latitude, bool)
            or not isinstance(latitude, (int, float))
            or isinstance(longitude, bool)
            or not isinstance(longitude, (int, float))
            or not (-90 <= latitude <= 90 and -180 <= longitude <= 180)
        ):
            invalid_points += 1
            continue

        accuracy = entry.get("accuracy_meters")
        if (
            entry.get("is_inaccurate") is True
            or entry.get("is_old") is True
            or (
                isinstance(accuracy, (int, float))
                and not isinstance(accuracy, bool)
                and accuracy > _MAX_ANALYSIS_ACCURACY_METERS
            )
        ):
            excluded_quality += 1
            continue

        clamped_latitude = max(
            -_MERCATOR_MAX_LATITUDE,
            min(_MERCATOR_MAX_LATITUDE, float(latitude)),
        )
        latitude_radians = radians(clamped_latitude)
        x = _MERCATOR_RADIUS_METERS * radians(float(longitude))
        y = _MERCATOR_RADIUS_METERS * log(tan(pi / 4 + latitude_radians / 2))
        projected.append((x, y))

    size = float(cell_size_meters)

    def make_cells(cell_size: float) -> dict[tuple[int, int], int]:
        cells: dict[tuple[int, int], int] = {}
        for x, y in projected:
            key = (floor(x / cell_size), floor(y / cell_size))
            cells[key] = cells.get(key, 0) + 1
        return cells

    buckets = make_cells(size)
    while len(buckets) > max_cells and size < 50_000_000:
        size *= 2
        buckets = make_cells(size)

    cells = []
    for (cell_x, cell_y), count in sorted(
        buckets.items(),
        key=lambda item: (-item[1], item[0][0], item[0][1]),
    ):
        center_x = (cell_x + 0.5) * size
        center_y = (cell_y + 0.5) * size
        longitude = (degrees(center_x / _MERCATOR_RADIUS_METERS) + 180) % 360 - 180
        latitude = degrees(
            2 * atan(exp(center_y / _MERCATOR_RADIUS_METERS)) - pi / 2
        )
        latitude = max(
            -_MERCATOR_MAX_LATITUDE,
            min(_MERCATOR_MAX_LATITUDE, latitude),
        )
        cells.append({
            "latitude": round(latitude, 6),
            "longitude": round(longitude, 6),
            "report_count": count,
        })

    return {
        "usable_reports": len(projected),
        "excluded_low_quality_reports": excluded_quality,
        "invalid_reports": invalid_points,
        "cell_size_meters": round(size, 1),
        "cells": cells,
    }
