from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_ALLOWED_RETENTION_DAYS = {1, 3, 7, 14}
_MAX_HISTORY_ENTRIES = 20000


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _atomic_write(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            for entry in entries:
                stream.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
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


def _load_recent(path: Path, retention_days: int, now: datetime) -> list[dict[str, Any]]:
    if retention_days not in _ALLOWED_RETENTION_DAYS:
        raise ValueError("History retention must be 1, 3, 7, or 14 days")
    cutoff = now - timedelta(days=retention_days)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    except UnicodeDecodeError as exc:
        raise ValueError("Location history file is not valid UTF-8") from exc
    entries: list[dict[str, Any]] = []
    for line in lines[-_MAX_HISTORY_ENTRIES:]:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        recorded = _parse_time(item.get("recorded_at"))
        timestamp = _parse_time(item.get("last_reported_at"))
        latitude, longitude = item.get("latitude"), item.get("longitude")
        if (recorded is None or timestamp is None or recorded < cutoff
                or isinstance(latitude, bool) or not isinstance(latitude, (int, float))
                or isinstance(longitude, bool) or not isinstance(longitude, (int, float))
                or not -90 <= float(latitude) <= 90 or not -180 <= float(longitude) <= 180):
            continue
        entries.append(item)
    return entries


def record_location_report(path: Path, report: dict[str, Any], retention_days: int = 7,
                           now: datetime | None = None) -> int:
    """Record a real report once; simulated reports are deliberately excluded."""
    if report.get("is_test") is True:
        return 0
    timestamp = _parse_time(report.get("last_reported_at"))
    if timestamp is None:
        raise ValueError("Location history requires a timezone-aware report timestamp")
    latitude, longitude = report.get("latitude"), report.get("longitude")
    if (isinstance(latitude, bool) or not isinstance(latitude, (int, float))
            or isinstance(longitude, bool) or not isinstance(longitude, (int, float))
            or not -90 <= float(latitude) <= 90 or not -180 <= float(longitude) <= 180):
        raise ValueError("Location history requires valid numeric coordinates")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    entries = _load_recent(path, retention_days, current)
    signature = (str(report.get("device_name", "")), timestamp.isoformat(),
                 float(latitude), float(longitude), str(report.get("source", "")))
    for existing in entries:
        existing_timestamp = _parse_time(existing.get("last_reported_at"))
        existing_signature = (str(existing.get("device_name", "")),
            (existing_timestamp or timestamp).isoformat(), float(existing.get("latitude", 0)),
            float(existing.get("longitude", 0)), str(existing.get("source", "")))
        if existing_signature == signature:
            return len(entries)
    entries.append({"device_name": str(report.get("device_name", "Tracker"))[:80],
        "latitude": float(latitude), "longitude": float(longitude), "last_reported_at": timestamp.isoformat(),
        "source": str(report.get("source", "Location source"))[:120], "recorded_at": current.isoformat()})
    _atomic_write(path, entries[-_MAX_HISTORY_ENTRIES:])
    return len(entries)


def read_location_history(path: Path, retention_days: int = 7, limit: int = 100,
                          now: datetime | None = None) -> list[dict[str, Any]]:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        original_count = len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0
    except UnicodeDecodeError as exc:
        raise ValueError("Location history file is not valid UTF-8") from exc
    entries = _load_recent(path, retention_days, current)
    # Rewrite only when expired, invalid, or over-limit entries were actually removed.
    # Ordinary dashboard polls should not cause repeated SD-card writes.
    if path.exists() and len(entries) != original_count:
        _atomic_write(path, entries)
    return list(reversed(entries[-max(1, min(500, limit)):]))


def clear_location_history(path: Path) -> None:
    if path.exists():
        path.unlink()
