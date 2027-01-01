from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import resolve_project_path
from .models import LocationError, LocationReport
from .providers import JsonFileProvider


class StaleLocationError(LocationError):
    """The report is older than the configured send threshold."""


def get_provider(config: dict[str, Any], root: Path):
    settings = config["location"]
    provider_name = settings.get("provider")
    if provider_name == "json_file":
        file_path = resolve_project_path(root, str(settings.get("file", "data/current_location.json")))
        return JsonFileProvider(file_path, str(config["device"]["name"]))
    if provider_name == "findmy":
        raise LocationError(
            "The Find My provider has not been connected yet. The email/trigger system is ready, "
            "but connection and report retrieval for the selected Apple Find My accessory (45297 / CM816) have not been verified."
        )
    raise LocationError(f"Unsupported location provider: {provider_name}")


def get_location_age(report: LocationReport, timezone_name: str, now: datetime | None = None) -> tuple[float, str]:
    zone = ZoneInfo(timezone_name)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=zone)
    delta = current.astimezone(timezone.utc) - report.last_reported_at.astimezone(timezone.utc)
    minutes = delta.total_seconds() / 60
    if minutes < -5:
        return minutes, f"timestamp is {round(abs(minutes))} minute(s) in the future"
    if minutes < 0:
        return minutes, "reported just now (source clock is slightly ahead of the Pi)"
    if minutes < 1:
        return minutes, "less than a minute ago"
    if minutes < 60:
        return minutes, f"about {round(minutes)} minute(s) ago"
    hours = minutes / 60
    if hours < 48:
        return minutes, f"about {hours:.1f} hour(s) ago"
    return minutes, f"about {hours / 24:.1f} day(s) ago"


def validate_freshness(
    report: LocationReport,
    config: dict[str, Any],
    force_stale: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    timezone_name = str(config.get("timezone", "Asia/Ho_Chi_Minh"))
    age_minutes, age_text = get_location_age(report, timezone_name, now)
    settings = config["location"]
    threshold = int(settings.get("max_age_minutes", 360))
    future_timestamp = age_minutes < -5
    stale = future_timestamp or age_minutes > threshold

    if future_timestamp:
        freshness = "TIME CHECK REQUIRED"
        status_message = "The report timestamp is in the future. Verify the Pi and source clocks."
    elif stale:
        freshness = "STALE LOCATION"
        status_message = f"This is an old report (older than the configured {threshold}-minute threshold). It may not show the tracker's current position."
    else:
        freshness = "RECENT REPORT"
        status_message = "This is the latest report returned by the configured source, not a guaranteed live GPS position."

    if stale and settings.get("stale_policy", "warn") == "block" and not force_stale:
        raise StaleLocationError(
            f"Location report is stale or has a future timestamp ({age_text}). Sending is blocked by configuration. "
            "Review the timestamp, or use --force-stale only when you understand the risk."
        )

    return {
        "age_minutes": age_minutes,
        "age_text": age_text,
        "freshness": freshness,
        "status_message": status_message,
        "is_stale": stale,
    }
