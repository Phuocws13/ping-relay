from __future__ import annotations

from dataclasses import dataclass
import math
from datetime import datetime
from typing import Any


class LocationError(RuntimeError):
    """A location report is unavailable or invalid."""


@dataclass(frozen=True)
class LocationReport:
    device_name: str
    latitude: float
    longitude: float
    last_reported_at: datetime
    source: str
    is_test: bool = False

    @classmethod
    def from_mapping(cls, data: dict[str, Any], default_device_name: str) -> "LocationReport":
        raw_latitude = data.get("latitude")
        raw_longitude = data.get("longitude")
        if (isinstance(raw_latitude, bool) or not isinstance(raw_latitude, (int, float))
                or isinstance(raw_longitude, bool) or not isinstance(raw_longitude, (int, float))):
            raise LocationError("Location report must contain numeric latitude and longitude")
        latitude = float(raw_latitude)
        longitude = float(raw_longitude)
        if not math.isfinite(latitude) or not math.isfinite(longitude):
            raise LocationError("Latitude and longitude must be finite numbers")
        if not -90 <= latitude <= 90:
            raise LocationError("Latitude must be between -90 and 90")
        if not -180 <= longitude <= 180:
            raise LocationError("Longitude must be between -180 and 180")

        is_test = data.get("is_test", False)
        if not isinstance(is_test, bool):
            raise LocationError("is_test must be a JSON boolean when provided")

        raw_time = data.get("last_reported_at")
        if not isinstance(raw_time, str) or not raw_time.strip():
            raise LocationError("Location report is missing last_reported_at (ISO 8601 with timezone)")
        try:
            timestamp = datetime.fromisoformat(raw_time.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise LocationError("last_reported_at is not a valid ISO 8601 timestamp") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise LocationError("last_reported_at must include a timezone offset, for example +07:00 or Z")

        raw_device_name = data.get("device_name", default_device_name)
        raw_source = data.get("source", "Find My network")
        if not isinstance(raw_device_name, str) or not isinstance(raw_source, str):
            raise LocationError("device_name and source must be strings")
        device_name = raw_device_name.strip() or default_device_name
        source = raw_source.strip() or "Find My network"
        if len(device_name) > 80 or len(source) > 120:
            raise LocationError("device_name must be at most 80 characters and source at most 120 characters")
        if any(ord(ch) < 32 for ch in device_name + source):
            raise LocationError("device_name and source cannot contain control characters")

        return cls(
            device_name=device_name,
            latitude=latitude,
            longitude=longitude,
            last_reported_at=timestamp,
            source=source,
            is_test=is_test,
        )
