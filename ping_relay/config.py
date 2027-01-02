from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ConfigError(ValueError):
    """Configuration is missing or invalid."""


def load_environment(env_path: Path) -> None:
    """Load simple KEY=VALUE entries without overriding the process environment."""
    if not env_path.exists():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ConfigError(f"Cannot read environment file: {env_path}") from exc

    for line_number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            raise ConfigError(f"Invalid .env entry on line {line_number}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not key.replace("_", "").isalnum():
            raise ConfigError(f"Invalid environment variable name on line {line_number}")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _require_mapping(parent: dict[str, Any], key: str) -> dict[str, Any]:
    value = parent.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"'{key}' must be a JSON object")
    return value


def _validate_trackers(config: dict[str, Any]) -> None:
    if "trackers" not in config:
        return
    entries = config["trackers"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 16:
        raise ConfigError("trackers must be an array containing 1–16 tracker objects")
    ids: set[str] = set()
    files: set[str] = set()
    enabled_count = 0
    for index, tracker in enumerate(entries):
        prefix = f"trackers[{index}]"
        if not isinstance(tracker, dict):
            raise ConfigError(f"{prefix} must be a JSON object")
        tracker_id = tracker.get("id")
        if not isinstance(tracker_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", tracker_id):
            raise ConfigError(f"{prefix}.id must use 1–32 lowercase letters, numbers, hyphens, or underscores")
        if tracker_id in ids:
            raise ConfigError(f"Duplicate tracker ID: {tracker_id}")
        ids.add(tracker_id)
        name = tracker.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80 or any(ord(ch) < 32 for ch in name):
            raise ConfigError(f"{prefix}.name must be 1–80 printable characters")
        provider = tracker.get("provider", config["location"].get("provider", "json_file"))
        if provider not in {"json_file", "findmy"}:
            raise ConfigError(f"{prefix}.provider must be json_file or findmy")
        device_type = tracker.get("device_type", "find_my_accessory")
        if device_type not in {"apple_airtag", "ugreen_finetrack", "find_my_accessory", "unknown"}:
            raise ConfigError(f"{prefix}.device_type must be apple_airtag, ugreen_finetrack, find_my_accessory, or unknown")
        enabled = tracker.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"{prefix}.enabled must be true or false")
        if enabled:
            enabled_count += 1
        file_value = tracker.get("file")
        if file_value is None:
            file_value = (config["location"].get("file", "data/current_location.json") if tracker_id == "default" else f"data/trackers/{tracker_id}/current_location.json")
        if not isinstance(file_value, str) or not file_value.strip():
            raise ConfigError(f"{prefix}.file must be a non-empty relative path")
        file_path = Path(file_value)
        if tracker_id != "default":
            expected_prefix = ("data", "trackers", tracker_id)
            if file_path.is_absolute() or ".." in file_path.parts or file_path.parts[:3] != expected_prefix:
                raise ConfigError(f"{prefix}.file must stay inside data/trackers/{tracker_id}/")
        elif file_path.is_absolute() or ".." in file_path.parts:
            raise ConfigError(f"{prefix}.file must be a safe relative path for the default tracker")
        normalized_file = file_path.as_posix()
        if normalized_file in files:
            raise ConfigError(f"Multiple trackers cannot share the same location file: {normalized_file}")
        files.add(normalized_file)
        max_age = tracker.get("max_age_minutes", config["location"].get("max_age_minutes", 360))
        if isinstance(max_age, bool) or not isinstance(max_age, int) or not 1 <= max_age <= 10080:
            raise ConfigError(f"{prefix}.max_age_minutes must be an integer from 1 to 10080")
        stale_policy = tracker.get("stale_policy", config["location"].get("stale_policy", "warn"))
        if stale_policy not in {"warn", "block"}:
            raise ConfigError(f"{prefix}.stale_policy must be warn or block")
        precision = tracker.get("coordinate_precision", config["location"].get("coordinate_precision", 6))
        if isinstance(precision, bool) or not isinstance(precision, int) or not 0 <= precision <= 8:
            raise ConfigError(f"{prefix}.coordinate_precision must be an integer from 0 to 8")
    if enabled_count < 1:
        raise ConfigError("At least one tracker must be enabled")

def load_config(config_path: Path | None = None) -> tuple[dict[str, Any], Path]:
    path = config_path or (PROJECT_ROOT / "config.json")
    path = path.expanduser().resolve()
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"Configuration file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {path} (line {exc.lineno}, column {exc.colno}): {exc.msg}") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read configuration file: {path}") from exc

    if not isinstance(config, dict):
        raise ConfigError("The configuration root must be a JSON object")

    device = _require_mapping(config, "device")
    location = _require_mapping(config, "location")
    email = _require_mapping(config, "email")
    smtp = _require_mapping(config, "smtp")
    webhook = _require_mapping(config, "webhook")
    logging_config = _require_mapping(config, "logging")
    dashboard = config.setdefault("dashboard", {})
    if not isinstance(dashboard, dict):
        raise ConfigError("'dashboard' must be a JSON object")

    if not str(device.get("name", "")).strip():
        raise ConfigError("device.name must not be empty")
    if location.get("provider") not in {"json_file", "findmy"}:
        raise ConfigError("location.provider must be 'json_file' or 'findmy'")
    _validate_trackers(config)
    if not isinstance(location.get("max_age_minutes", 360), int) or location.get("max_age_minutes", 360) <= 0:
        raise ConfigError("location.max_age_minutes must be a positive integer")
    if location.get("stale_policy", "warn") not in {"warn", "block"}:
        raise ConfigError("location.stale_policy must be 'warn' or 'block'")
    precision = location.get("coordinate_precision", 6)
    if not isinstance(precision, int) or not 0 <= precision <= 8:
        raise ConfigError("location.coordinate_precision must be an integer from 0 to 8")

    recipients = email.get("recipients")
    if not isinstance(recipients, list) or not recipients or any(not isinstance(x, str) or not x.strip() for x in recipients):
        raise ConfigError("email.recipients must be a non-empty array of email addresses")
    if not str(email.get("sender", "")).strip():
        raise ConfigError("email.sender must be set")
    if not str(email.get("subject", "")).strip():
        raise ConfigError("email.subject must not be empty")

    try:
        ZoneInfo(str(config.get("timezone", "Asia/Ho_Chi_Minh")))
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"Unknown timezone: {config.get('timezone')}") from exc

    security = smtp.get("security", "starttls")
    if security not in {"starttls", "ssl"}:
        raise ConfigError("smtp.security must be 'starttls' or 'ssl'; insecure SMTP is not supported")
    port = smtp.get("port", 587 if security == "starttls" else 465)
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError("smtp.port must be an integer from 1 to 65535")

    if not isinstance(webhook.get("enabled", False), bool):
        raise ConfigError("webhook.enabled must be true or false")
    if not isinstance(webhook.get("port", 8787), int) or not 1 <= webhook.get("port", 8787) <= 65535:
        raise ConfigError("webhook.port must be an integer from 1 to 65535")
    if not isinstance(logging_config.get("level", "INFO"), str):
        raise ConfigError("logging.level must be a string")

    refresh_seconds = dashboard.get("refresh_seconds", 30)
    if not isinstance(refresh_seconds, int) or isinstance(refresh_seconds, bool) or not 10 <= refresh_seconds <= 600:
        raise ConfigError("dashboard.refresh_seconds must be an integer from 10 to 600")

    backup = config.setdefault("backup", {})
    if not isinstance(backup, dict):
        raise ConfigError("'backup' must be a JSON object")
    backup_enabled = backup.setdefault("enabled", True)
    if not isinstance(backup_enabled, bool):
        raise ConfigError("backup.enabled must be true or false")
    backup_interval = backup.setdefault("interval_hours", 24)
    if isinstance(backup_interval, bool) or not isinstance(backup_interval, int) or not 1 <= backup_interval <= 168:
        raise ConfigError("backup.interval_hours must be an integer from 1 to 168")
    backup_retention = backup.setdefault("retention_count", 7)
    if isinstance(backup_retention, bool) or not isinstance(backup_retention, int) or not 1 <= backup_retention <= 30:
        raise ConfigError("backup.retention_count must be an integer from 1 to 30")
    backup_directory = backup.setdefault("directory", "backups")
    if (not isinstance(backup_directory, str) or not backup_directory.strip()
            or Path(backup_directory).is_absolute()
            or not Path(backup_directory).parts
            or any(part in {"", ".", ".."} for part in Path(backup_directory).parts)
            or Path(backup_directory).parts[0] != "backups"):
        raise ConfigError("backup.directory must be a safe relative path inside the Git-ignored backups/ directory")
    return config, path.parent


def resolve_project_path(root: Path, raw_path: str) -> Path:
    path = Path(raw_path).expanduser()
    return path.resolve() if path.is_absolute() else (root / path).resolve()
