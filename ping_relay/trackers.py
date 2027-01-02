from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any


_TRACKER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def list_trackers(config: dict[str, Any], *, include_disabled: bool = True) -> list[dict[str, Any]]:
    """Return normalized tracker entries; legacy device/location becomes the default tracker."""
    raw = config.get("trackers")
    if raw is None:
        device = config.get("device", {})
        location = config.get("location", {})
        entries = [{
            "id": "default",
            "name": str(device.get("name", "Tracker")),
            "provider": str(location.get("provider", "json_file")),
            "device_type": "find_my_accessory",
            "file": str(location.get("file", "data/current_location.json")),
            "enabled": True,
            "max_age_minutes": location.get("max_age_minutes", 360),
            "stale_policy": location.get("stale_policy", "warn"),
            "coordinate_precision": location.get("coordinate_precision", 6),
        }]
    else:
        if not isinstance(raw, list):
            raise ValueError("trackers must be a JSON array")
        location_defaults = config.get("location", {})
        entries = []
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("Each tracker must be a JSON object")
            tracker_id = str(item.get("id", "")).strip()
            entries.append({
                "id": tracker_id,
                "name": str(item.get("name", "")).strip(),
                "provider": str(item.get("provider", location_defaults.get("provider", "json_file"))),
                "device_type": str(item.get("device_type", "find_my_accessory")),
                "file": str(item.get("file", (location_defaults.get("file", "data/current_location.json") if tracker_id == "default" else f"data/trackers/{tracker_id}/current_location.json"))),
                "enabled": item.get("enabled", True),
                "max_age_minutes": item.get("max_age_minutes", location_defaults.get("max_age_minutes", 360)),
                "stale_policy": item.get("stale_policy", location_defaults.get("stale_policy", "warn")),
                "coordinate_precision": item.get("coordinate_precision", location_defaults.get("coordinate_precision", 6)),
            })
    if not include_disabled:
        entries = [item for item in entries if item["enabled"] is True]
    return entries


def get_tracker(config: dict[str, Any], tracker_id: str | None = None) -> dict[str, Any]:
    entries = list_trackers(config, include_disabled=True)
    if tracker_id is None or not str(tracker_id).strip():
        for entry in entries:
            if entry.get("enabled") is True:
                return entry
        raise ValueError("No enabled trackers are configured")
    requested = str(tracker_id).strip()
    for entry in entries:
        if entry["id"] == requested:
            if entry.get("enabled") is not True:
                raise ValueError(f"Tracker '{requested}' is disabled")
            return entry
    raise ValueError(f"Unknown tracker ID: {requested}")


def tracker_config(config: dict[str, Any], tracker_id: str | None = None) -> dict[str, Any]:
    """Return a legacy-shaped config scoped to one tracker for provider and email code."""
    entry = get_tracker(config, tracker_id)
    scoped = copy.deepcopy(config)
    scoped["device"] = dict(scoped.get("device", {}))
    scoped["device"]["name"] = entry["name"]
    scoped["location"] = {
        **dict(scoped.get("location", {})),
        "provider": entry["provider"],
        "file": entry["file"],
        "max_age_minutes": entry["max_age_minutes"],
        "stale_policy": entry["stale_policy"],
        "coordinate_precision": entry["coordinate_precision"],
    }
    return scoped


def ensure_tracker_storage_safe(root: Path, config: dict[str, Any], tracker_id: str | None = None) -> None:
    """Reject symlinks that could redirect a secondary tracker's private files."""
    entry = get_tracker(config, tracker_id)
    if config.get("trackers") is None or entry["id"] == "default":
        return

    project_root = Path(root).expanduser().resolve()
    tracker_root = project_root / "data" / "trackers" / entry["id"]
    expected_paths = (
        Path(entry["file"]),
        Path("data") / "trackers" / entry["id"] / "location_history.jsonl",
    )
    for relative in expected_paths:
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Tracker storage paths must remain inside the tracker's own directory")
        current = project_root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Tracker storage paths must not traverse symbolic links")
        resolved = current.resolve(strict=False)
        try:
            resolved.relative_to(tracker_root.resolve(strict=False))
        except ValueError as exc:
            raise ValueError("Tracker storage paths must remain inside the tracker's own directory") from exc


def tracker_history_path(root: Path, config: dict[str, Any], tracker_id: str | None = None) -> Path:
    """Resolve history while preserving the legacy default tracker's existing file."""
    entry = get_tracker(config, tracker_id)
    ensure_tracker_storage_safe(root, config, entry["id"])
    dashboard = config.get("dashboard", {})
    if config.get("trackers") is None or entry["id"] == "default":
        raw = str(dashboard.get("location_history_file", "data/location_history.jsonl"))
    else:
        raw = f"data/trackers/{entry['id']}/location_history.jsonl"
    candidate = Path(raw).expanduser()
    return candidate.resolve() if candidate.is_absolute() else (Path(root) / candidate).resolve()


def validate_tracker_id(value: Any) -> bool:
    return isinstance(value, str) and _TRACKER_ID.fullmatch(value) is not None
