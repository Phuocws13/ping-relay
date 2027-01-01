from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import LocationError, LocationReport
from .base import LocationProvider


class JsonFileProvider(LocationProvider):
    """Temporary bridge for tests and future Find My adapter output."""

    def __init__(self, path: Path, device_name: str):
        self.path = path
        self.device_name = device_name

    def get_location(self) -> LocationReport:
        try:
            data: Any = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise LocationError(
                f"No location report exists at {self.path}. The FineTrack connector is not installed yet; "
                "do not create fake coordinates for a real send. Use 'test-email' to test SMTP instead."
            ) from exc
        except json.JSONDecodeError as exc:
            raise LocationError(f"Location file contains invalid JSON: {self.path}") from exc
        except OSError as exc:
            raise LocationError(f"Cannot read location file: {self.path}") from exc

        if not isinstance(data, dict):
            raise LocationError("Location file must contain a JSON object")
        return LocationReport.from_mapping(data, self.device_name)
