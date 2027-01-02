from __future__ import annotations

import csv
from collections import deque
import hashlib
import io
import json
import os
import tempfile
from xml.sax.saxutils import escape
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_ALLOWED_RETENTION_DAYS = {1, 3, 7, 14}
_MAX_HISTORY_ENTRIES = 20000
_MAX_QUERY_POINTS = _MAX_HISTORY_ENTRIES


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


def _checkpoint_path(path: Path) -> Path:
    return path.with_name(path.name + ".cursor")


def _report_fingerprint(report: dict[str, Any]) -> str:
    timestamp = _parse_time(report.get("last_reported_at"))
    if timestamp is None:
        raise ValueError("Location history requires a timezone-aware report timestamp")
    signature = [
        str(report.get("device_name", "Tracker"))[:80],
        timestamp.isoformat(),
        float(report["latitude"]),
        float(report["longitude"]),
        str(report.get("source", "Location source"))[:120],
        str(report.get("end_timestamp") or ""),
        report.get("accuracy_meters"),
        report.get("is_inaccurate") is True,
        report.get("is_old") is True,
        report.get("sample_count", 1),
        report.get("battery_status"),
        report.get("location_finished"),
    ]
    canonical = json.dumps(signature, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_checkpoint(path: Path) -> str | None:
    try:
        value = _checkpoint_path(path).read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        return None
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        return None
    return value


def _write_checkpoint(path: Path, fingerprint: str) -> None:
    checkpoint = _checkpoint_path(path)
    checkpoint.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(
        prefix=checkpoint.name + ".", suffix=".tmp", dir=checkpoint.parent
    )
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            stream.write(fingerprint + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, checkpoint)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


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


def _load_recent_snapshot(
    path: Path, retention_days: int, now: datetime
) -> tuple[list[dict[str, Any]], int]:
    """Load the bounded history window in one pass and report the source line count."""
    if retention_days not in _ALLOWED_RETENTION_DAYS:
        raise ValueError("History retention must be 1, 3, 7, or 14 days")
    cutoff = now - timedelta(days=retention_days)
    recent_lines: deque[str] = deque(maxlen=_MAX_HISTORY_ENTRIES)
    original_count = 0
    try:
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                original_count += 1
                recent_lines.append(line)
    except FileNotFoundError:
        return [], 0
    except UnicodeDecodeError as exc:
        raise ValueError("Location history file is not valid UTF-8") from exc
    entries: list[dict[str, Any]] = []
    for line in recent_lines:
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
    return entries, original_count


def _load_recent(path: Path, retention_days: int, now: datetime) -> list[dict[str, Any]]:
    return _load_recent_snapshot(path, retention_days, now)[0]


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
    fingerprint = _report_fingerprint(report)
    # Preserve the last observed source report independently from the rolling
    # history window, so expiry or an explicit clear cannot immediately re-add it.
    if _read_checkpoint(path) == fingerprint:
        return len(entries)
    signature = (str(report.get("device_name", "")), timestamp.isoformat(),
                 float(latitude), float(longitude), str(report.get("source", "")))
    for existing in entries:
        existing_timestamp = _parse_time(existing.get("last_reported_at"))
        existing_signature = (str(existing.get("device_name", "")),
            (existing_timestamp or timestamp).isoformat(), float(existing.get("latitude", 0)),
            float(existing.get("longitude", 0)), str(existing.get("source", "")))
        if existing_signature == signature[:5]:
            changed = False
            accuracy = report.get("accuracy_meters")
            if isinstance(accuracy, (int, float)) and not isinstance(accuracy, bool):
                if existing.get("accuracy_meters") != float(accuracy):
                    existing["accuracy_meters"] = float(accuracy)
                    changed = True
            for flag in ("is_inaccurate", "is_old"):
                if report.get(flag) is True and existing.get(flag) is not True:
                    existing[flag] = True
                    changed = True
            sample_count = report.get("sample_count", 1)
            if isinstance(sample_count, int) and not isinstance(sample_count, bool):
                if sample_count > int(existing.get("sample_count", 1)):
                    existing["sample_count"] = sample_count
                    changed = True
            battery_status = report.get("battery_status")
            if isinstance(battery_status, int) and not isinstance(battery_status, bool) and battery_status in {0, 1, 2, 3, 4}:
                if existing.get("battery_status") != battery_status:
                    existing["battery_status"] = battery_status
                    changed = True
            end_timestamp = _parse_time(report.get("end_timestamp"))
            prior_end_timestamp = _parse_time(existing.get("end_timestamp"))
            if end_timestamp is not None and (prior_end_timestamp is None or end_timestamp > prior_end_timestamp):
                existing["end_timestamp"] = end_timestamp.isoformat()
                changed = True
            if report.get("location_finished") is True and existing.get("location_finished") is not True:
                existing["location_finished"] = True
                changed = True
            if changed:
                _atomic_write(path, entries)
            _write_checkpoint(path, fingerprint)
            return len(entries)
    accuracy = report.get("accuracy_meters")
    battery_status = report.get("battery_status")
    entries.append({
        "device_name": str(report.get("device_name", "Tracker"))[:80],
        "latitude": float(latitude),
        "longitude": float(longitude),
        "last_reported_at": timestamp.isoformat(),
        "source": str(report.get("source", "Location source"))[:120],
        "recorded_at": current.isoformat(),
        "accuracy_meters": float(accuracy) if isinstance(accuracy, (int, float)) and not isinstance(accuracy, bool) else None,
        "is_inaccurate": report.get("is_inaccurate") is True,
        "is_old": report.get("is_old") is True,
        "sample_count": int(report.get("sample_count", 1)) if isinstance(report.get("sample_count", 1), int) and not isinstance(report.get("sample_count", 1), bool) else 1,
        "battery_status": battery_status if isinstance(battery_status, int) and not isinstance(battery_status, bool) and battery_status in {0, 1, 2, 3, 4} else None,
        "end_timestamp": (
            _parse_time(report.get("end_timestamp")).isoformat()
            if _parse_time(report.get("end_timestamp")) is not None else None
        ),
        "location_finished": (
            report.get("location_finished")
            if isinstance(report.get("location_finished"), bool) else None
        ),
    })
    _atomic_write(path, entries[-_MAX_HISTORY_ENTRIES:])
    _write_checkpoint(path, fingerprint)
    return len(entries)


def query_location_history(path: Path, retention_days: int = 7,
                           start_time: datetime | None = None,
                           end_time: datetime | None = None,
                           limit: int = _MAX_QUERY_POINTS,
                           now: datetime | None = None) -> tuple[list[dict[str, Any]], int]:
    """Return chronologically ordered points in [start_time, end_time), plus the full match count."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_QUERY_POINTS:
        raise ValueError(f"History query limit must be between 1 and {_MAX_QUERY_POINTS}")

    if start_time is not None and (start_time.tzinfo is None or start_time.utcoffset() is None):
        raise ValueError("History start time must include a time zone")
    if end_time is not None and (end_time.tzinfo is None or end_time.utcoffset() is None):
        raise ValueError("History end time must include a time zone")
    start = start_time.astimezone(timezone.utc) if start_time is not None else None
    end = end_time.astimezone(timezone.utc) if end_time is not None else None
    if start is not None and end is not None and start >= end:
        raise ValueError("History start time must be earlier than its end time")

    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    entries, original_count = _load_recent_snapshot(path, retention_days, current)
    if len(entries) != original_count:
        _atomic_write(path, entries)

    minimum_time = datetime.min.replace(tzinfo=timezone.utc)
    filtered: list[tuple[datetime, datetime, dict[str, Any]]] = []
    for entry in entries:
        timestamp = _parse_time(entry.get("last_reported_at"))
        if timestamp is None or (start is not None and timestamp < start) or (end is not None and timestamp >= end):
            continue
        recorded = _parse_time(entry.get("recorded_at")) or minimum_time
        filtered.append((timestamp, recorded, entry))
    filtered.sort(key=lambda item: (item[0], item[1]))
    total_count = len(filtered)
    return [item[2] for item in filtered[-limit:]], total_count


def read_location_history(path: Path, retention_days: int = 7, limit: int = 100,
                          now: datetime | None = None) -> list[dict[str, Any]]:
    entries, _ = query_location_history(path, retention_days, limit=limit, now=now)
    return list(reversed(entries))


def _safe_csv_text(value: Any) -> str:
    text = "".join(char for char in str(value) if ord(char) >= 32 and ord(char) != 127)
    if text.lstrip(" ").startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _safe_xml_text(value: Any) -> str:
    def valid_xml_character(char: str) -> bool:
        code = ord(char)
        return code in (0x9, 0xA, 0xD) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF
    return "".join(char for char in str(value) if valid_xml_character(char))


def export_location_history_csv(entries: list[dict[str, Any]]) -> str:
    """Serialize ordered history entries as UTF-8 CSV text."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow([
        "device_name", "latitude", "longitude", "reported_at_utc",
        "recorded_at_utc", "source", "accuracy_meters", "sample_count",
        "is_inaccurate", "is_old", "battery_status", "end_timestamp_utc",
        "location_finished", "google_maps_url",
    ])
    for entry in entries:
        reported = _parse_time(entry.get("last_reported_at"))
        recorded = _parse_time(entry.get("recorded_at"))
        if reported is None or recorded is None:
            continue
        latitude = float(entry["latitude"])
        longitude = float(entry["longitude"])
        writer.writerow([
            _safe_csv_text(str(entry.get("device_name", "Tracker"))[:80]),
            format(latitude, ".8f"),
            format(longitude, ".8f"),
            reported.isoformat().replace("+00:00", "Z"),
            recorded.isoformat().replace("+00:00", "Z"),
            _safe_csv_text(str(entry.get("source", "Location source"))[:120]),
            "" if entry.get("accuracy_meters") is None else format(float(entry["accuracy_meters"]), ".1f"),
            str(entry.get("sample_count", 1)),
            "true" if entry.get("is_inaccurate") is True else "false",
            "true" if entry.get("is_old") is True else "false",
            "" if entry.get("battery_status") is None else str(entry.get("battery_status")),
            (
                _parse_time(entry.get("end_timestamp")).isoformat().replace("+00:00", "Z")
                if _parse_time(entry.get("end_timestamp")) is not None else ""
            ),
            "" if entry.get("location_finished") is None else ("true" if entry.get("location_finished") is True else "false"),
            f"https://www.google.com/maps?q={latitude:.8f},{longitude:.8f}",
        ])
    return output.getvalue()


def export_location_history_gpx(entries: list[dict[str, Any]]) -> str:
    """Export each observed report as a GPX waypoint, not an inferred travel track."""
    names = {str(entry.get("device_name", "Tracker"))[:80] for entry in entries}
    export_name = _safe_xml_text(next(iter(names)) if len(names) == 1 else "PingRelay location history")
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="PingRelay" xmlns="http://www.topografix.com/GPX/1/1">',
        f"<metadata><name>{escape(export_name)}</name></metadata>",
    ]
    for entry in entries:
        reported = _parse_time(entry.get("last_reported_at"))
        if reported is None:
            continue
        latitude = float(entry["latitude"])
        longitude = float(entry["longitude"])
        timestamp = reported.isoformat().replace("+00:00", "Z")
        device_name = _safe_xml_text(str(entry.get("device_name", "Tracker"))[:80])
        parts.extend([
            f'<wpt lat="{latitude:.8f}" lon="{longitude:.8f}">',
            f"<time>{timestamp}</time>",
            f"<name>{escape(device_name)}</name>",
            "<desc>Observed location report. The route between reports is unknown.</desc>",
            "</wpt>",
        ])
    parts.append("</gpx>")
    return "\n".join(parts) + "\n"

def clear_location_history(path: Path) -> None:
    if path.exists():
        # Remember the newest observed report by its one-way digest, not its
        # coordinates, so the background worker does not immediately restore it.
        try:
            entries = _load_recent(path, 14, datetime.now(timezone.utc))
        except (OSError, ValueError):
            entries = []
        if entries:
            latest = max(
                entries,
                key=lambda item: (
                    _parse_time(item.get("last_reported_at")) or datetime.min.replace(tzinfo=timezone.utc),
                    _parse_time(item.get("recorded_at")) or datetime.min.replace(tzinfo=timezone.utc),
                ),
            )
            _write_checkpoint(path, _report_fingerprint(latest))
        path.unlink()
