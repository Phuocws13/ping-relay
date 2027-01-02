from __future__ import annotations

from dataclasses import dataclass
import math
from datetime import datetime, timezone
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
    accuracy_meters: float | None = None
    is_inaccurate: bool = False
    is_old: bool = False
    sample_count: int = 1
    battery_status: int | None = None
    end_timestamp: datetime | None = None
    location_finished: bool | None = None

    @classmethod
    def from_mapping(cls, data: dict[str, Any], default_device_name: str) -> "LocationReport":
        raw_latitude = data.get("latitude", data.get("lat"))
        raw_longitude = data.get("longitude", data.get("lng"))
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

        raw_timestamp_ms = data.get("timestampMs")
        if raw_timestamp_ms is not None:
            if (isinstance(raw_timestamp_ms, bool) or not isinstance(raw_timestamp_ms, int)
                    or not 0 <= raw_timestamp_ms <= 253402300799999):
                raise LocationError("timestampMs must be a valid Unix timestamp in milliseconds")
            try:
                timestamp = datetime.fromtimestamp(raw_timestamp_ms / 1000, timezone.utc)
            except (OverflowError, OSError, ValueError) as exc:
                raise LocationError("timestampMs is outside the supported date range") from exc
        else:
            raw_time = data.get("last_reported_at", data.get("timestamp"))
            if not isinstance(raw_time, str) or not raw_time.strip():
                raise LocationError("Location report is missing last_reported_at/timestamp (ISO 8601 with timezone)")
            try:
                timestamp = datetime.fromisoformat(raw_time.strip().replace("Z", "+00:00"))
            except ValueError as exc:
                raise LocationError("last_reported_at/timestamp is not a valid ISO 8601 timestamp") from exc
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise LocationError("Location report timestamp must include a timezone offset, for example +07:00 or Z")

        raw_end_ms = data.get("endTimestampMs")
        if raw_end_ms is not None:
            if (isinstance(raw_end_ms, bool) or not isinstance(raw_end_ms, int)
                    or not 0 <= raw_end_ms <= 253402300799999):
                raise LocationError("endTimestampMs must be a valid Unix timestamp in milliseconds")
            try:
                end_timestamp = datetime.fromtimestamp(raw_end_ms / 1000, timezone.utc)
            except (OverflowError, OSError, ValueError) as exc:
                raise LocationError("endTimestampMs is outside the supported date range") from exc
        else:
            raw_end_time = data.get("end_timestamp")
            if raw_end_time is None:
                end_timestamp = None
            elif not isinstance(raw_end_time, str):
                raise LocationError("end_timestamp must be an ISO 8601 string when provided")
            else:
                try:
                    end_timestamp = datetime.fromisoformat(raw_end_time.strip().replace("Z", "+00:00"))
                except ValueError as exc:
                    raise LocationError("end_timestamp is not a valid ISO 8601 timestamp") from exc
                if end_timestamp.tzinfo is None or end_timestamp.utcoffset() is None:
                    raise LocationError("end_timestamp must include a timezone offset")
        if end_timestamp is not None and end_timestamp < timestamp:
            raise LocationError("end_timestamp cannot be earlier than the report timestamp")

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

        raw_accuracy = data.get("accuracy_meters", data.get("accuracy"))
        if raw_accuracy is None:
            accuracy_meters = None
        elif (isinstance(raw_accuracy, bool) or not isinstance(raw_accuracy, (int, float))
                or not math.isfinite(float(raw_accuracy)) or not 0 <= float(raw_accuracy) <= 1_000_000):
            raise LocationError("accuracy_meters must be a finite number between 0 and 1000000")
        else:
            accuracy_meters = float(raw_accuracy)

        raw_inaccurate = data.get("is_inaccurate", data.get("isInaccurate", False))
        raw_old = data.get("is_old", data.get("isOld", False))
        if not isinstance(raw_inaccurate, bool) or not isinstance(raw_old, bool):
            raise LocationError("is_inaccurate and is_old must be JSON booleans")

        raw_sample_count = data.get("sample_count", data.get("sampleCount", 1))
        if (isinstance(raw_sample_count, bool) or not isinstance(raw_sample_count, int)
                or not 1 <= raw_sample_count <= 1_000_000):
            raise LocationError("sample_count must be an integer between 1 and 1000000")

        raw_battery_status = data.get("battery_status")
        if raw_battery_status is None and isinstance(data.get("battery"), dict):
            raw_battery_status = data["battery"].get("status")
        if raw_battery_status is None and data.get("battery") is not None and not isinstance(data.get("battery"), dict):
            raise LocationError("battery must be an object when provided")
        if raw_battery_status is None:
            battery_status = None
        elif (isinstance(raw_battery_status, bool) or not isinstance(raw_battery_status, int)
                or raw_battery_status not in {0, 1, 2, 3, 4}):
            raise LocationError("battery_status must be an integer from 0 (unknown) to 4 (critical)")
        else:
            battery_status = raw_battery_status

        raw_location_finished = data.get("location_finished", data.get("locationFinished"))
        if raw_location_finished is not None and not isinstance(raw_location_finished, bool):
            raise LocationError("location_finished/locationFinished must be a JSON boolean")

        return cls(
            device_name=device_name,
            latitude=latitude,
            longitude=longitude,
            last_reported_at=timestamp,
            source=source,
            is_test=is_test,
            accuracy_meters=accuracy_meters,
            is_inaccurate=raw_inaccurate,
            is_old=raw_old,
            sample_count=raw_sample_count,
            battery_status=battery_status,
            end_timestamp=end_timestamp,
            location_finished=raw_location_finished,
        )
