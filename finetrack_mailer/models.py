from __future__ import annotations

from dataclasses import dataclass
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

    @classmethod
    def from_mapping(cls, data: dict[str, Any], default_device_name: str) -> "LocationReport":
        try:
            latitude = float(data["latitude"])
            longitude = float(data["longitude"])
        except (KeyError, TypeError, ValueError) as exc:
            raise LocationError("Location report must contain numeric latitude and longitude") from exc

        if not -90 <= latitude <= 90:
            raise LocationError("Latitude must be between -90 and 90")
        if not -180 <= longitude <= 180:
            raise LocationError("Longitude must be between -180 and 180")

        raw_time = data.get("last_reported_at")
        if not isinstance(raw_time, str) or not raw_time.strip():
            raise LocationError("Location report is missing last_reported_at (ISO 8601 with timezone)")
        try:
            timestamp = datetime.fromisoformat(raw_time.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise LocationError("last_reported_at is not a valid ISO 8601 timestamp") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise LocationError("last_reported_at must include a timezone offset, for example +07:00 or Z")

        device_name = str(data.get("device_name") or default_device_name).strip()
        source = str(data.get("source") or "Find My network").strip()
        if not device_name:
            device_name = default_device_name
        if not source:
            source = "Find My network"

        return cls(
            device_name=device_name,
            latitude=latitude,
            longitude=longitude,
            last_reported_at=timestamp,
            source=source,
        )
