from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..models import LocationError, LocationReport
from .base import LocationProvider


def write_location_file(path: Path, data: dict[str, Any], default_device_name: str = "PingRelay") -> LocationReport:
    """Validate and atomically replace a location bridge JSON file."""
    if not isinstance(data, dict):
        raise LocationError("Location report must be a JSON object")
    report = LocationReport.from_mapping(data, default_device_name)
    payload = {
        "device_name": report.device_name,
        "latitude": report.latitude,
        "longitude": report.longitude,
        "last_reported_at": report.last_reported_at.isoformat(),
        "source": report.source,
        "is_test": report.is_test,
        "accuracy_meters": report.accuracy_meters,
        "is_inaccurate": report.is_inaccurate,
        "is_old": report.is_old,
        "sample_count": report.sample_count,
        "battery_status": report.battery_status,
        "end_timestamp": report.end_timestamp.isoformat() if report.end_timestamp else None,
        "location_finished": report.location_finished,
    }
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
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
    return report


class JsonFileProvider(LocationProvider):
    """Temporary bridge for tests and future Find My adapter output."""

    def __init__(self, path: Path, device_name: str):
        self.path = path
        self.device_name = device_name

    def get_location(self) -> LocationReport:
        try:
            if self.path.stat().st_size > 65536:
                raise LocationError("Location file is larger than the 64 KiB safety limit")
            data: Any = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise LocationError(
                f"No location report exists at {self.path}. the configured Find My integration is not connected yet; "
                "do not create fake coordinates for a real send. Use 'test-email' to test SMTP instead."
            ) from exc
        except json.JSONDecodeError as exc:
            raise LocationError(f"Location file contains invalid JSON at line {exc.lineno}, column {exc.colno}") from exc
        except UnicodeDecodeError as exc:
            raise LocationError("Location file is not valid UTF-8 text") from exc
        except OSError as exc:
            raise LocationError(f"Cannot read location file: {self.path}") from exc

        if not isinstance(data, dict):
            raise LocationError("Location file must contain a JSON object")
        return LocationReport.from_mapping(data, self.device_name)
