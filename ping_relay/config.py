from __future__ import annotations

import json
import os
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
