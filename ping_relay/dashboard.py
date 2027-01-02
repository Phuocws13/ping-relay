from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import html
import ipaddress
import socket
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from http.cookies import SimpleCookie
from datetime import date, datetime, timedelta, timezone
from email.utils import parseaddr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import __version__
from .config import resolve_project_path
from .backups import BackupError, create_backup, list_backups, resolve_backup_directory, verify_backup

from .analytics import analyze_location_history, build_location_heatmap
from .email_service import google_maps_url, send_location_email
from .location import get_location_age, get_provider, validate_freshness
from .findmy_readiness import get_findmy_readiness
from .models import LocationError
from .trackers import ensure_tracker_storage_safe, get_tracker, list_trackers, tracker_config, tracker_history_path
from .history import (
    clear_location_history,
    export_location_history_csv,
    export_location_history_gpx,
    query_location_history,
    record_location_report,
)
from .geofence_exchange import export_geofence_events_csv, export_geofences_csv, import_geofences_csv
from .geofences import (
    GeofenceError,
    deliver_geofence_alert,
    evaluate_geofences,
    geofence_state_path,
    geofence_state_summary,
    geofence_events,
    geofence_visits,
    geofences_path,
    load_geofences,
    recent_geofence_events,
    remove_geofence_state,
    reset_geofence_monitoring_state,
    reset_geofence_dwell_tracking_state,
    save_geofences,
    validate_geofence,
)




_PASSWORD_HASH_ITERATIONS = 600_000
_SESSION_IDLE_SECONDS = 30 * 60
_SESSION_MAX_SECONDS = 12 * 60 * 60
_LOGIN_WINDOW_SECONDS = 5 * 60
_LOGIN_MAX_FAILURES = 5
_SESSION_COOKIE = "pingrelay_session"


def hash_dashboard_password(password: str) -> str:
    """Create a salted PBKDF2-SHA256 verifier; the plaintext is never stored."""
    if not isinstance(password, str) or len(password) < 12 or len(password) > 1024:
        raise ValueError("Dashboard password must contain 12–1024 characters")
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PASSWORD_HASH_ITERATIONS)
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    derived_text = base64.urlsafe_b64encode(derived).decode("ascii").rstrip("=")
    return f"pbkdf2_sha256${_PASSWORD_HASH_ITERATIONS}${salt_text}${derived_text}"


def _decode_dashboard_password_hash(encoded: str) -> tuple[int, bytes, bytes]:
    try:
        algorithm, iterations_text, salt_text, digest_text = encoded.split("$", 3)
        iterations = int(iterations_text)
        if algorithm != "pbkdf2_sha256" or not 100_000 <= iterations <= 1_000_000:
            raise ValueError
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        if len(salt) < 16 or len(expected) != 32:
            raise ValueError
        return iterations, salt, expected
    except (ValueError, TypeError, base64.binascii.Error) as exc:
        raise ValueError("Invalid PINGRELAY_PASSWORD_HASH; run ./ping-relay setup-login again") from exc


def verify_dashboard_password(password: str, encoded: str) -> bool:
    try:
        iterations, salt, expected = _decode_dashboard_password_hash(encoded)
    except ValueError:
        return False
    if not isinstance(password, str) or len(password) > 1024:
        password = ""
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def _reserve_login_attempt(shared: dict[str, Any], client_ip: str, now: float) -> int | None:
    """Reserve a rate-limit slot before doing expensive password work."""
    with shared["lock"]:
        failures = shared["login_failures"]
        attempts = [
            stamp for stamp in failures.get(client_ip, [])
            if now - stamp < _LOGIN_WINDOW_SECONDS
        ]
        if len(attempts) >= _LOGIN_MAX_FAILURES:
            return max(1, int(_LOGIN_WINDOW_SECONDS - (now - attempts[0])))
        attempts.append(now)
        failures[client_ip] = attempts
        if len(failures) > 128:
            candidates = [address for address in failures if address != client_ip]
            if candidates:
                oldest_ip = min(
                    candidates,
                    key=lambda address: failures[address][-1] if failures[address] else 0,
                )
                failures.pop(oldest_ip, None)
        return None


def _check_login_password(shared: dict[str, Any], password: str, encoded: str) -> bool:
    """Serialize PBKDF2 work without holding the lock used by dashboard requests."""
    with shared["password_check_lock"]:
        return verify_dashboard_password(password, encoded)


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Limit handler threads and idle sockets on the resource-constrained Pi."""

    request_queue_size = 16
    request_timeout_seconds = 15

    def __init__(self, *args: Any, max_workers: int = 8, **kwargs: Any) -> None:
        if isinstance(max_workers, bool) or not isinstance(max_workers, int) or not 1 <= max_workers <= 64:
            raise ValueError("max_workers must be an integer from 1 to 64")
        self.max_workers = max_workers
        self._worker_slots = threading.BoundedSemaphore(max_workers)
        super().__init__(*args, **kwargs)

    def get_request(self):
        request, client_address = super().get_request()
        try:
            request.settimeout(self.request_timeout_seconds)
        except OSError:
            request.close()
            raise
        return request, client_address

    def process_request(self, request, client_address) -> None:
        if not self._worker_slots.acquire(blocking=False):
            body = b'{"ok":false,"error":"server_busy"}'
            response = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"X-Content-Type-Options: nosniff\r\n"
                b"Cache-Control: no-store\r\n"
                b"Retry-After: 2\r\n"
                b"Connection: close\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                + body
            )
            try:
                request.sendall(response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._worker_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._worker_slots.release()


class DashboardConfigurationError(RuntimeError):
    """The private dashboard cannot start with the supplied configuration."""


_ASSETS = {
    "/assets/app.css": ("app.css", "text/css; charset=utf-8"),
    "/assets/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


def _validate_bind_address(address: str, tailscale_only: bool) -> None:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError as exc:
        raise DashboardConfigurationError("webhook.bind must be an IP address, not a hostname") from exc
    if not tailscale_only:
        if ip.is_unspecified:
            raise DashboardConfigurationError("Binding to 0.0.0.0/:: is disabled; use loopback or a specific private interface address")
        return
    if ip.is_loopback:
        return
    if ip not in ipaddress.ip_network("100.64.0.0/10"):
        raise DashboardConfigurationError("With allow_tailscale_only=true, bind to 127.0.0.1 or the Pi's 100.64.0.0/10 Tailscale IP")


def _read_activity(path: Path, limit: int = 12) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    events: list[dict[str, Any]] = []
    for line in reversed(lines):
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                events.append(item)
        except json.JSONDecodeError:
            continue
    return events


def _append_activity(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Keep a small event log. It records no coordinates, map URLs, email bodies, or secrets.
    existing = []
    if path.exists():
        try:
            existing = path.read_text(encoding="utf-8").splitlines()[-49:]
        except OSError:
            existing = []
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text("\n".join([*existing, line]) + "\n", encoding="utf-8")
    try:
        temporary.chmod(0o600)
    except OSError:
        pass
    os.replace(temporary, path)


def _activity_path(root: Path, config: dict[str, Any]) -> Path:
    raw = str(config.get("dashboard", {}).get("activity_file", "data/dashboard_activity.jsonl"))
    candidate = Path(raw).expanduser()
    return candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()


def _location_history_path(root: Path, config: dict[str, Any]) -> Path:
    raw = str(config.get("dashboard", {}).get("location_history_file", "data/location_history.jsonl"))
    candidate = Path(raw).expanduser()
    return candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()


def _record_history_if_enabled(status: dict[str, Any], config: dict[str, Any], path: Path,
                               history_lock: Any, logger: logging.Logger) -> None:
    dashboard = config.get("dashboard", {})
    report = status.get("report")
    if not dashboard.get("history_enabled", False) or not report or report.get("is_test", False):
        return
    retention = int(dashboard.get("history_retention_days", 7))
    try:
        with history_lock:
            record_location_report(path, report, retention)
    except (OSError, ValueError):
        logger.exception("Could not update private location history")


def _collect_history_once(config: dict[str, Any], root: Path, path: Path,
                          history_lock: Any, logger: logging.Logger) -> None:
    """Collect history and evaluate configured geofences without browser activity."""
    history_enabled = bool(config.get("dashboard", {}).get("history_enabled", False))
    zones = load_geofences(geofences_path(root))
    if not history_enabled and not zones:
        return

    zones_by_id = {zone["id"]: zone for zone in zones}
    for entry in list_trackers(config, include_disabled=False):
        current_path = tracker_history_path(root, config, entry["id"])
        scoped = tracker_config(config, entry["id"])
        status = _format_report(scoped, root, force_refresh=True)
        status["tracker_id"] = entry["id"]
        status["tracker_name"] = entry["name"]
        _record_history_if_enabled(status, scoped, current_path, history_lock, logger)

        report = status.get("report")
        if not report or not zones:
            continue
        try:
            with history_lock:
                events = evaluate_geofences(
                    geofence_state_path(root),
                    zones,
                    report,
                    entry["id"],
                    entry["name"],
                    max_report_age_minutes=int(scoped.get("location", {}).get("max_age_minutes", 360)),
                )
        except (OSError, ValueError):
            logger.exception("Could not evaluate geofences for tracker %s", entry["id"])
            continue

        for event in events:
            zone = zones_by_id.get(event["geofence_id"], {})
            try:
                _append_activity(_activity_path(root, config), {
                    "timestamp": event["timestamp"],
                    "kind": "success" if event["event"] == "entry" else "warning",
                    "title": (
                        f"{event['tracker_name']} entered {event['geofence_name']}"
                        if event["event"] == "entry"
                        else f"{event['tracker_name']} exited {event['geofence_name']}"
                        if event["event"] == "exit"
                        else f"{event['tracker_name']} remains outside {event['geofence_name']}"
                    ),
                    "detail": (
                        "Geofence entry detected from a new location report."
                        if event["event"] == "entry"
                        else (
                            f"Geofence exit detected. Visit duration: {event['duration_minutes']} minute(s)."
                            if event["event"] == "exit" and event.get("duration_minutes") is not None
                            else "Geofence exit detected from a new location report."
                            if event["event"] == "exit"
                            else (
                                f"Outside state observed across fresh reports for {event['duration_minutes']} minute(s). "
                                "This is not proof of continuous presence or absence."
                            )
                        )
                    ),
                })
            except OSError:
                logger.exception("Could not record geofence transition activity")
            try:
                deliver_geofence_alert(event, zone, scoped, logger)
            except Exception:
                logger.exception(
                    "Geofence email alert failed (zone=%s event=%s)",
                    event.get("geofence_id"), event.get("event"),
                )


def _history_collection_worker(shared: dict[str, Any], root: Path, path: Path,
                               history_lock: Any, logger: logging.Logger,
                               stop_event: threading.Event,
                               wake_event: threading.Event) -> None:
    """Collect history in the service process without depending on browser activity."""
    while not stop_event.is_set():
        with shared["lock"]:
            current_config = copy.deepcopy(shared["config"])
        dashboard = current_config.get("dashboard", {})
        history_enabled = bool(dashboard.get("history_enabled", False))
        try:
            geofences_enabled = bool(load_geofences(geofences_path(root)))
        except GeofenceError:
            logger.exception("Private geofence definitions could not be loaded")
            geofences_enabled = False
        enabled = history_enabled or geofences_enabled
        interval = max(10, min(600, int(dashboard.get("refresh_seconds", 30)))) if enabled else 60

        if enabled:
            try:
                _collect_history_once(current_config, root, path, history_lock, logger)
            except Exception:
                logger.exception("Background location-history/geofence collection failed")

        # A settings change wakes the worker immediately; otherwise poll at the
        # configured automatic-refresh interval. No browser session is required.
        if wake_event.wait(timeout=interval):
            wake_event.clear()


def _format_report(config: dict[str, Any], root: Path, force_refresh: bool = False) -> dict[str, Any]:
    timezone_name = str(config.get("timezone", "Asia/Ho_Chi_Minh"))
    checked_at = datetime.now(ZoneInfo(timezone_name)).isoformat()
    try:
        provider = get_provider(config, root)
        report = provider.refresh() if force_refresh else provider.get_location()
    except Exception as exc:
        message = str(exc)
        lowered = message.lower()
        waiting_markers = (
            "no location report exists",
            "not installed yet",
            "not been connected yet",
            "not connected yet",
            "waiting for first report",
        )
        state = "waiting" if any(marker in lowered for marker in waiting_markers) else "unavailable"
        return {
            "state": state,
            "message": message[:240],
            "report": None,
            "can_send": False,
            "checked_at": checked_at,
        }

    # Recalculate age on every status poll so a report can become stale while the
    # page remains open, without needing a new coordinate report.
    status_config = copy.deepcopy(config)
    status_config["location"]["stale_policy"] = "warn"
    freshness = validate_freshness(report, status_config)
    precision = int(config["location"].get("coordinate_precision", 6))
    zone = ZoneInfo(timezone_name)
    timestamp_local = report.last_reported_at.astimezone(zone)
    age_minutes, age_text = get_location_age(report, timezone_name)
    stale_blocked = bool(freshness["is_stale"] and config["location"].get("stale_policy") == "block")
    payload = {
        "device_name": report.device_name,
        "latitude": report.latitude,
        "longitude": report.longitude,
        "latitude_text": f"{report.latitude:.{precision}f}",
        "longitude_text": f"{report.longitude:.{precision}f}",
        "coordinates": f"{report.latitude:.{precision}f}, {report.longitude:.{precision}f}",
        "map_url": google_maps_url(report.latitude, report.longitude, precision),
        "last_reported_at": report.last_reported_at.isoformat(),
        "last_reported_display": timestamp_local.strftime("%d %b %Y, %H:%M:%S %Z"),
        "age_minutes": round(age_minutes, 1),
        "age_text": age_text,
        "freshness": freshness["freshness"],
        "status_message": freshness["status_message"],
        "is_stale": bool(freshness["is_stale"]),
        "source": report.source,
        "accuracy_meters": report.accuracy_meters,
        "is_inaccurate": report.is_inaccurate,
        "is_old": report.is_old,
        "sample_count": report.sample_count,
        "battery_status": report.battery_status,
        "end_timestamp": report.end_timestamp.isoformat() if report.end_timestamp else None,
        "location_finished": report.location_finished,
    }
    if report.is_test:
        return {
            "state": "test",
            "message": "SIMULATED TEST DATA — this is not the tracker's location. Email sending is disabled.",
            "report": {**payload, "is_test": True},
            "can_send": False,
            "blocked_reason": "This is simulated TEST data and cannot be sent as a real location.",
            "checked_at": checked_at,
        }
    return {
        "state": "stale" if freshness["is_stale"] else "available",
        "message": freshness["status_message"],
        "report": {**payload, "is_test": False},
        "can_send": not stale_blocked,
        "blocked_reason": "The report exceeds the configured age limit and stale_policy is set to block." if stale_blocked else None,
        "checked_at": checked_at,
    }

def _dashboard_status_payload(
    config: dict[str, Any],
    root: Path,
    tracker_id: str | None = None,
    force_refresh_id: str | None = None,
    shared: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read every enabled tracker and retain the legacy active-location response shape."""
    entries = list_trackers(config, include_disabled=False)
    selected = get_tracker(config, tracker_id)
    tracker_results: list[dict[str, Any]] = []
    active_status: dict[str, Any] | None = None
    for entry in entries:
        history_path = tracker_history_path(root, config, entry["id"])
        scoped = tracker_config(config, entry["id"])
        status = _format_report(
            scoped,
            root,
            force_refresh=(entry["id"] == force_refresh_id),
        )
        status["tracker_id"] = entry["id"]
        status["tracker_name"] = entry["name"]
        tracker_results.append({
            "id": entry["id"],
            "name": entry["name"],
            "device_type": entry.get("device_type", "find_my_accessory"),
            "enabled": True,
            "location": status,
        })
        _record_history_if_enabled(
            status, scoped, history_path,
            shared["history_lock"] if shared is not None else threading.Lock(),
            logging.getLogger("ping-relay"),
        )
        if entry["id"] == selected["id"]:
            active_status = status
            if shared is not None:
                _record_provider_check(shared, status)

    if active_status is None:
        raise ValueError("The selected tracker is not enabled")
    timezone_name = str(config.get("timezone", "Asia/Ho_Chi_Minh"))
    checked_at = active_status.get("checked_at") or datetime.now(ZoneInfo(timezone_name)).isoformat()
    return {
        "ok": True,
        "service": "online",
        "version": __version__,
        "device_name": selected["name"],
        "active_tracker_id": selected["id"],
        "trackers": tracker_results,
        "timezone": timezone_name,
        "recipient_count": len(config["email"].get("recipients", [])),
        "smtp_ready": bool(os.getenv("SMTP_PASSWORD", "").strip()),
        "location": active_status,
        "refresh_seconds": int(config.get("dashboard", {}).get("refresh_seconds", 30)),
        "map_zoom": int(config.get("dashboard", {}).get("map_zoom", 15)),
        "server_time": datetime.now(ZoneInfo(timezone_name)).isoformat(),
        "checked_at": checked_at,
    }


def _dashboard_settings_document(config: dict[str, Any]) -> dict[str, Any]:
    """Persist shared preferences and settings for every tracker independently."""
    dashboard = config.get("dashboard", {})
    shared = {
        "timezone": str(config.get("timezone", "Asia/Ho_Chi_Minh")),
        "refresh_seconds": int(dashboard.get("refresh_seconds", 30)),
        "map_zoom": int(dashboard.get("map_zoom", 15)),
        "history_enabled": bool(dashboard.get("history_enabled", False)),
        "history_retention_days": int(dashboard.get("history_retention_days", 7)),
        "recipients": list(config["email"].get("recipients", [])),
        "subject": str(config["email"].get("subject", "Ping-relay Location — {device_name}")),
    }
    per_tracker: dict[str, dict[str, Any]] = {}
    for entry in list_trackers(config, include_disabled=True):
        per_tracker[entry["id"]] = {
            "device_name": entry["name"],
            "max_age_minutes": int(entry.get("max_age_minutes", 360)),
            "stale_policy": str(entry.get("stale_policy", "warn")),
            "coordinate_precision": int(entry.get("coordinate_precision", 6)),
        }
    return {"shared": shared, "tracker_settings": per_tracker}


def _public_settings(config: dict[str, Any], tracker_id: str | None = None) -> dict[str, Any]:
    email = config["email"]
    selected = get_tracker(config, tracker_id)
    scoped = tracker_config(config, selected["id"])
    location = scoped["location"]
    dashboard = config.get("dashboard", {})
    return {
        "tracker_id": selected["id"],
        "tracker_name": selected["name"],
        "device_name": str(scoped["device"]["name"]),
        "timezone": str(config.get("timezone", "Asia/Ho_Chi_Minh")),
        "max_age_minutes": int(location.get("max_age_minutes", 360)),
        "stale_policy": str(location.get("stale_policy", "warn")),
        "coordinate_precision": int(location.get("coordinate_precision", 6)),
        "refresh_seconds": int(dashboard.get("refresh_seconds", 30)),
        "map_zoom": int(dashboard.get("map_zoom", 15)),
        "history_enabled": bool(dashboard.get("history_enabled", False)),
        "history_retention_days": int(dashboard.get("history_retention_days", 7)),
        "sender": str(email.get("sender", "")),
        "recipients": list(email.get("recipients", [])),
        "subject": str(email.get("subject", "Ping-relay Location — {device_name}")),
    }


def _validate_settings_update(
    config: dict[str, Any],
    payload: Any,
    tracker_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Settings payload must be a JSON object")
    allowed_fields = {
        "device_name", "timezone", "max_age_minutes", "stale_policy",
        "coordinate_precision", "refresh_seconds", "map_zoom", "recipients", "subject",
        "history_enabled", "history_retention_days",
    }
    unknown_fields = set(payload) - allowed_fields
    if unknown_fields:
        raise ValueError("Unsupported settings field: " + ", ".join(sorted(str(item) for item in unknown_fields)))
    updated = copy.deepcopy(config)
    selected = get_tracker(updated, tracker_id)
    selected_id = selected["id"]
    scoped = tracker_config(updated, selected_id)
    target_device = scoped["device"]
    target_location = scoped["location"]

    if "device_name" in payload:
        value = payload["device_name"]
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80 or any(ch in value for ch in "\r\n"):
            raise ValueError("Tracker display name must be 1–80 characters on one line")
        target_device["name"] = value.strip()

    if "timezone" in payload:
        value = payload["timezone"]
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 64:
            raise ValueError("Enter a valid IANA time-zone name, such as Asia/Ho_Chi_Minh")
        try:
            ZoneInfo(value.strip())
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Unknown time zone. Use an IANA name such as Asia/Ho_Chi_Minh or UTC.") from exc
        updated["timezone"] = value.strip()

    if "max_age_minutes" in payload:
        value = payload["max_age_minutes"]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10080:
            raise ValueError("Maximum report age must be an integer from 1 to 10080 minutes")
        target_location["max_age_minutes"] = value

    if "stale_policy" in payload:
        value = payload["stale_policy"]
        if not isinstance(value, str) or value not in {"warn", "block"}:
            raise ValueError("Stale-location policy must be 'warn' or 'block'")
        target_location["stale_policy"] = value

    if "coordinate_precision" in payload:
        value = payload["coordinate_precision"]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 8:
            raise ValueError("Coordinate precision must be an integer from 0 to 8")
        target_location["coordinate_precision"] = value

    if "refresh_seconds" in payload:
        value = payload["refresh_seconds"]
        if isinstance(value, bool) or not isinstance(value, int) or not 10 <= value <= 600:
            raise ValueError("Dashboard refresh interval must be 10–600 seconds")
        updated.setdefault("dashboard", {})["refresh_seconds"] = value

    if "map_zoom" in payload:
        value = payload["map_zoom"]
        if isinstance(value, bool) or not isinstance(value, int) or not 3 <= value <= 19:
            raise ValueError("Default map zoom must be an integer from 3 to 19")
        updated.setdefault("dashboard", {})["map_zoom"] = value

    if "history_enabled" in payload:
        value = payload["history_enabled"]
        if not isinstance(value, bool):
            raise ValueError("Location history enabled must be true or false")
        updated.setdefault("dashboard", {})["history_enabled"] = value

    if "history_retention_days" in payload:
        value = payload["history_retention_days"]
        if isinstance(value, bool) or value not in {1, 3, 7, 14}:
            raise ValueError("Location history retention must be 1, 3, 7, or 14 days")
        updated.setdefault("dashboard", {})["history_retention_days"] = value

    if "recipients" in payload:
        value = payload["recipients"]
        if not isinstance(value, list) or not 1 <= len(value) <= 10:
            raise ValueError("Provide between 1 and 10 recipient email addresses")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                raise ValueError("Every recipient must be an email address")
            address = item.strip()
            _, parsed = parseaddr(address)
            if parsed != address or "@" not in address or any(ch in address for ch in "\r\n"):
                raise ValueError(f"Invalid recipient email address: {address[:80]}")
            if address.lower().endswith("@example.com") or address.lower().startswith("your-"):
                raise ValueError("Example placeholder addresses cannot be saved")
            if address.casefold() not in seen:
                cleaned.append(address)
                seen.add(address.casefold())
        if not cleaned:
            raise ValueError("At least one recipient is required")
        updated["email"]["recipients"] = cleaned

    if "subject" in payload:
        value = payload["subject"]
        if not isinstance(value, str) or not value.strip() or len(value) > 180 or any(ch in value for ch in "\r\n"):
            raise ValueError("Email subject must be 1–180 characters on one line")
        placeholders = re.findall(r"\{([^{}]+)\}", value)
        if any(item not in {"device_name", "test_prefix"} for item in placeholders) or value.count("{") != len(placeholders) or value.count("}") != len(placeholders):
            raise ValueError("Subject may use {device_name} and {test_prefix} placeholders only")
        try:
            value.format(device_name="Ping-relay", test_prefix="")
        except (KeyError, ValueError) as exc:
            raise ValueError("Subject may use {device_name} and {test_prefix} placeholders only") from exc
        updated["email"]["subject"] = value.strip()

    if updated.get("trackers") is None:
        updated["device"] = target_device
        updated["location"] = target_location
    else:
        for item in updated["trackers"]:
            if item["id"] == selected_id:
                item["name"] = target_device["name"]
                item["max_age_minutes"] = target_location["max_age_minutes"]
                item["stale_policy"] = target_location["stale_policy"]
                item["coordinate_precision"] = target_location["coordinate_precision"]
                break
    return updated



def _settings_storage_path(root: Path, config: dict[str, Any]) -> Path:
    raw = str(config.get("dashboard", {}).get("settings_file", "data/dashboard_settings.json"))
    candidate = Path(raw).expanduser()
    return candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()


def _save_dashboard_settings(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        temporary.chmod(0o600)
    except OSError:
        pass
    os.replace(temporary, path)


def _load_dashboard_settings(config: dict[str, Any], path: Path, logger: logging.Logger) -> dict[str, Any]:
    if not path.exists():
        return config
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict) and isinstance(saved.get("shared"), dict):
            updated = _validate_settings_update(config, saved["shared"])
            per_tracker = saved.get("tracker_settings", {})
            if not isinstance(per_tracker, dict):
                raise ValueError("Tracker settings must be a JSON object")
            for tracker_id, settings in per_tracker.items():
                entries = list_trackers(updated, include_disabled=True)
                entry = next((item for item in entries if item["id"] == tracker_id), None)
                if entry is None:
                    continue
                if entry["enabled"]:
                    updated = _validate_settings_update(updated, settings, tracker_id)
                    continue
                # Validate and apply saved preferences to a disabled tracker without
                # making it selectable or starting its provider.
                staged = copy.deepcopy(updated)
                for item in staged["trackers"]:
                    if item["id"] == tracker_id:
                        item["enabled"] = True
                        break
                staged = _validate_settings_update(staged, settings, tracker_id)
                for item in staged["trackers"]:
                    if item["id"] == tracker_id:
                        item["enabled"] = False
                        break
                updated = staged
            return updated
        # Backward compatibility with settings files written before tracker support.
        legacy_id = "default" if any(item["id"] == "default" for item in list_trackers(config)) else None
        return _validate_settings_update(config, saved, legacy_id)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.error("Ignoring invalid dashboard settings file (%s)", exc.__class__.__name__)
        return config


def _geofence_date_window(
    query: dict[str, list[str]], zone: ZoneInfo
) -> tuple[date, date, datetime, datetime]:
    today = datetime.now(zone).date()
    start_text = query.get("from", [""])[0].strip()
    end_text = query.get("to", [""])[0].strip()
    end_day = date.fromisoformat(end_text) if end_text else today
    start_day = date.fromisoformat(start_text) if start_text else end_day - timedelta(days=29)
    if start_day > end_day:
        raise ValueError("Visit report start date must not be after its end date")
    start_time = datetime.combine(start_day, datetime.min.time(), tzinfo=zone)
    end_time = datetime.combine(end_day + timedelta(days=1), datetime.min.time(), tzinfo=zone)
    return start_day, end_day, start_time, end_time


def _history_date_window(
    query: dict[str, list[str]], zone: ZoneInfo, retention_days: int
) -> tuple[date | None, date | None, datetime | None, datetime | None]:
    start_text = query.get("from", [""])[0].strip()
    end_text = query.get("to", [""])[0].strip()
    start_day = date.fromisoformat(start_text) if start_text else None
    end_day = date.fromisoformat(end_text) if end_text else None
    if not start_text and not end_text:
        end_day = datetime.now(zone).date()
        start_day = end_day - timedelta(days=retention_days)
    if start_day and end_day and start_day > end_day:
        raise ValueError("History start date must not be after its end date")
    start_time = (
        datetime.combine(start_day, datetime.min.time(), tzinfo=zone)
        if start_day else None
    )
    end_time = (
        datetime.combine(end_day + timedelta(days=1), datetime.min.time(), tzinfo=zone)
        if end_day else None
    )
    return start_day, end_day, start_time, end_time



def _backup_collection_worker(
    shared: dict[str, Any],
    root: Path,
    config_file: Path,
    logger: logging.Logger,
    stop_event: threading.Event,
) -> None:
    """Create a verified backup on startup when due, then at the configured interval."""
    while not stop_event.is_set():
        with shared["lock"]:
            current_config = copy.deepcopy(shared["config"])
        settings = current_config.get("backup", {})
        enabled = bool(settings.get("enabled", True))
        interval_hours = max(1, min(168, int(settings.get("interval_hours", 24))))
        wait_seconds = interval_hours * 3600
        if enabled:
            try:
                directory = resolve_backup_directory(root, settings)
                existing = list_backups(directory)
                due = not existing
                if existing:
                    try:
                        latest = verify_backup(directory / existing[0]["file"])
                    except BackupError:
                        due = True
                    else:
                        created = datetime.fromisoformat(latest["created_at"])
                        due = (
                            latest.get("purpose", "backup") != "backup"
                            or (datetime.now(timezone.utc) - created.astimezone(timezone.utc)).total_seconds() >= wait_seconds
                        )
                if due:
                    result = create_backup(
                        root,
                        config_file=config_file,
                        backup_dir=directory,
                        app_version=__version__,
                        retention_count=int(settings.get("retention_count", 7)),
                    )
                    logger.info(
                        "Automatic Ping-relay backup created and verified (%s, %d file(s))",
                        result["file"], result["file_count"],
                    )
            except Exception:
                logger.exception("Automatic Ping-relay backup failed; the service will continue")
                wait_seconds = min(wait_seconds, 15 * 60)
        if stop_event.wait(timeout=wait_seconds):
            break


def _directory_access_state(path: Path) -> str:
    try:
        if not path.exists():
            return "missing"
        if not path.is_dir():
            return "invalid"
        return "writable" if os.access(path, os.R_OK | os.W_OK | os.X_OK) else "not_writable"
    except OSError:
        return "unavailable"


def _record_provider_check(shared: dict[str, Any], status: dict[str, Any]) -> None:
    report = status.get("report") if isinstance(status.get("report"), dict) else {}
    item = {
        "checked_at": str(status.get("checked_at") or ""),
        "state": str(status.get("state") or "unknown"),
        "message": str(status.get("message") or "")[:180],
        "last_reported_at": str(report.get("last_reported_at") or ""),
        "report_age_text": str(report.get("age_text") or ""),
    }
    with shared["lock"]:
        shared["last_provider_check"] = item


def _record_email_attempt(shared: dict[str, Any], timestamp: str, state: str, detail: str) -> None:
    with shared["lock"]:
        shared["last_email_attempt"] = {
            "timestamp": timestamp,
            "state": state,
            "detail": detail[:180],
        }


def _diagnostics_snapshot(
    config: dict[str, Any],
    root: Path,
    *,
    service_started_at: str,
    service_started_monotonic: float,
    last_provider_check: dict[str, Any] | None,
    last_email_attempt: dict[str, Any] | None,
    history_worker_running: bool,
    backup_worker_running: bool = False,
) -> dict[str, Any]:
    """Build authenticated local diagnostics; never include coordinates or secrets."""
    now = datetime.now(ZoneInfo(str(config.get("timezone", "Asia/Ho_Chi_Minh"))))
    location = config.get("location", {})
    dashboard = config.get("dashboard", {})
    provider_name = str(location.get("provider", "unknown"))
    provider_check = dict(last_provider_check or {})
    provider_file_state = "not_applicable"
    provider_file_name = ""

    if provider_name == "json_file":
        raw_file = str(location.get("file", "data/current_location.json"))
        provider_file_name = Path(raw_file).name
        source_path = resolve_project_path(root, raw_file)
        try:
            provider_file_state = (
                "readable" if source_path.is_file() and os.access(source_path, os.R_OK)
                else "missing" if not source_path.exists()
                else "not_readable"
            )
        except OSError:
            provider_file_state = "unavailable"
        provider_label = "JSON file bridge"
        adapter_state = "implemented"
    elif provider_name == "findmy":
        provider_label = "Apple Find My"
        adapter_state = "not_implemented"
        provider_check = {
            "checked_at": provider_check.get("checked_at", ""),
            "state": "not_implemented",
            "message": "Find My report retrieval for accessory 45297 / CM816 is not connected yet.",
            "last_reported_at": "",
            "report_age_text": "",
        }
    else:
        provider_label = "Unknown provider"
        adapter_state = "unsupported"

    smtp = config.get("smtp", {})
    email = config.get("email", {})
    smtp_host = (os.getenv("SMTP_HOST") or str(smtp.get("host", "smtp.gmail.com"))).strip()
    try:
        smtp_port = int(os.getenv("SMTP_PORT", str(smtp.get("port", 587))))
        if not 1 <= smtp_port <= 65535:
            smtp_port = None
    except (TypeError, ValueError):
        smtp_port = None
    smtp_security = (os.getenv("SMTP_SECURITY") or str(smtp.get("security", "starttls"))).strip().lower()
    smtp_username = (os.getenv("SMTP_USERNAME") or str(email.get("sender", ""))).strip()
    smtp_credentials_configured = bool(smtp_username and os.getenv("SMTP_PASSWORD", "").strip())

    data_directory = _directory_access_state(root / "data")
    log_file = resolve_project_path(root, str(config.get("logging", {}).get("file", "logs/ping-relay.log")))
    logs_directory = _directory_access_state(log_file.parent)
    try:
        disk = shutil.disk_usage(root)
        free_bytes, total_bytes = int(disk.free), int(disk.total)
    except OSError:
        free_bytes, total_bytes = None, None
    storage_state = (
        "low_space" if free_bytes is not None and free_bytes < 128 * 1024 * 1024
        else "healthy" if data_directory == "writable" and logs_directory == "writable" and free_bytes is not None
        else "warning"
    )

    webhook = config.get("webhook", {})
    bind = str(webhook.get("bind", "127.0.0.1"))
    port = int(webhook.get("port", 8787))
    tailscale_only = bool(webhook.get("allow_tailscale_only", True))
    try:
        bind_ip = ipaddress.ip_address(bind)
        if bind_ip.is_loopback:
            bind_scope = "Loopback interface"
            network_state = "loopback"
            network_detail = "Only local clients or a local proxy can reach this bind address."
        elif bind_ip.version == 4 and bind_ip in ipaddress.ip_network("100.64.0.0/10"):
            bind_scope = "Tailscale IPv4 address"
            network_state = "tailscale_configured"
            network_detail = "The dashboard is bound to a Tailscale-range address. Ping-relay does not query tailscaled, so daemon connectivity is not verified here."
        else:
            bind_scope = "Specific network interface"
            network_state = "private_interface"
            network_detail = "A specific interface is configured. Tailscale daemon status is not checked by Ping-relay."
    except ValueError:
        bind_scope = "Invalid bind address"
        network_state = "warning"
        network_detail = "The configured bind address could not be parsed."

    history_enabled = bool(dashboard.get("history_enabled", False))
    history_state = (
        "collecting" if history_enabled and history_worker_running
        else "worker_stopped" if history_enabled
        else "disabled"
    )

    backup_settings = config.get("backup", {})
    backup_enabled = bool(backup_settings.get("enabled", True))
    backup_directory_name = str(backup_settings.get("directory", "backups")).replace("\\", "/").rstrip("/").split("/")[-1]
    backup_directory_state = "missing"
    backup_items: list[dict[str, Any]] = []
    try:
        backup_directory = resolve_backup_directory(root, backup_settings)
        backup_directory_state = _directory_access_state(backup_directory)
        backup_items = list_backups(backup_directory)
    except (BackupError, OSError):
        backup_directory_state = "unavailable"
    latest_backup = backup_items[0] if backup_items else {}
    backup_state = (
        "disabled" if not backup_enabled
        else "worker_stopped" if not backup_worker_running
        else "snapshot_present" if latest_backup and backup_directory_state == "writable"
        else "warning" if backup_directory_state in {"unavailable", "not_writable", "invalid"}
        else "backup_pending"
    )
    return {
        "checked_at": now.isoformat(),
        "service": {
            "state": "online",
            "version": __version__,
            "started_at": service_started_at,
            "uptime_seconds": max(0, int(time.monotonic() - service_started_monotonic)),
        },
        "findmy_readiness": get_findmy_readiness(),
        "provider": {
            "label": provider_label,
            "adapter_state": adapter_state,
            "state": str(provider_check.get("state") or "not_checked"),
            "message": str(provider_check.get("message") or "No provider check has completed in this session.")[:180],
            "checked_at": str(provider_check.get("checked_at") or ""),
            "last_reported_at": str(provider_check.get("last_reported_at") or ""),
            "report_age_text": str(provider_check.get("report_age_text") or ""),
            "file_name": provider_file_name,
            "file_state": provider_file_state,
        },
        "email": {
            "state": "configured" if smtp_credentials_configured and smtp_host and smtp_port else "needs_setup",
            "host": smtp_host,
            "port": smtp_port,
            "security": smtp_security,
            "credentials_configured": smtp_credentials_configured,
            "last_attempt": dict(last_email_attempt or {}),
            "connection_probe": "not_performed",
        },
        "storage": {
            "state": storage_state,
            "data_directory": data_directory,
            "logs_directory": logs_directory,
            "free_bytes": free_bytes,
            "total_bytes": total_bytes,
        },
        "network": {
            "state": network_state,
            "bind_address": bind,
            "port": port,
            "scope": bind_scope,
            "tailscale_only_enforced": tailscale_only,
            "daemon_status": "not_checked",
            "detail": network_detail,
        },
        "history": {
            "state": history_state,
            "enabled": history_enabled,
            "worker_running": bool(history_enabled and history_worker_running),
            "thread_alive": bool(history_worker_running),
            "retention_days": int(dashboard.get("history_retention_days", 7)),
            "refresh_seconds": int(dashboard.get("refresh_seconds", 30)),
        },
        "backups": {
            "state": backup_state,
            "enabled": backup_enabled,
            "worker_running": bool(backup_enabled and backup_worker_running),
            "directory": backup_directory_name,
            "directory_state": backup_directory_state,
            "count": len(backup_items),
            "latest_created_at": str(latest_backup.get("created_at") or ""),
            "interval_hours": int(backup_settings.get("interval_hours", 24)),
            "retention_count": int(backup_settings.get("retention_count", 7)),
        },
    }


def run_dashboard(
    config: dict[str, Any],
    root: Path,
    logger: logging.Logger,
    *,
    config_file: Path | None = None,
) -> None:
    settings = config["webhook"]
    if not settings.get("enabled", False):
        raise DashboardConfigurationError("Private dashboard/API is disabled in config.json (webhook.enabled must be true)")

    token = (os.getenv("PINGRELAY_API_TOKEN", "") or os.getenv("FTRACK_WEBHOOK_TOKEN", "")).strip()
    if len(token) < 32:
        raise DashboardConfigurationError("Set PINGRELAY_API_TOKEN in .env (or retain FTRACK_WEBHOOK_TOKEN as a legacy fallback)")
    dashboard_password_hash = os.getenv("PINGRELAY_PASSWORD_HASH", "").strip()
    try:
        _decode_dashboard_password_hash(dashboard_password_hash)
    except ValueError as exc:
        raise DashboardConfigurationError("Configure the dashboard password with ./ping-relay setup-login") from exc

    bind = str(settings.get("bind", "127.0.0.1"))
    port = int(settings.get("port", 8787))
    legacy_send_path = str(settings.get("path", "/send"))
    if not legacy_send_path.startswith("/") or "?" in legacy_send_path or "#" in legacy_send_path:
        raise DashboardConfigurationError("webhook.path must be a simple absolute path, e.g. /send")
    _validate_bind_address(bind, bool(settings.get("allow_tailscale_only", True)))

    cooldown = max(0, int(settings.get("cooldown_seconds", 30)))
    settings_path = _settings_storage_path(root, config)
    config = _load_dashboard_settings(config, settings_path, logger)
    # Migrate only the former built-in default; preserve any user-customized subject.
    if config["email"].get("subject") == "FineTrack Location — {device_name}":
        config["email"]["subject"] = "Ping-relay Location — {device_name}"
    history_stop = threading.Event()
    history_wakeup = threading.Event()
    backup_stop = threading.Event()
    service_config_file = config_file or (root / "config.json")
    service_started_monotonic = time.monotonic()
    service_started_at = datetime.now(ZoneInfo(str(config.get("timezone", "Asia/Ho_Chi_Minh")))).isoformat()
    shared: dict[str, Any] = {
        "config": config,
        "last_request": 0.0,
        "sessions": {},
        "login_failures": {},
        "lock": threading.RLock(),
        "password_check_lock": threading.Lock(),
        "history_lock": threading.Lock(),
        "history_wakeup": history_wakeup,
        "service_started_at": service_started_at,
        "service_started_monotonic": service_started_monotonic,
        "last_provider_check": None,
        "last_email_attempt": None,
        "history_thread": None,
        "backup_thread": None,
    }
    activity_path = _activity_path(root, config)
    location_history_path = _location_history_path(root, config)
    static_root = Path(__file__).resolve().parents[1] / "static"

    class Handler(BaseHTTPRequestHandler):
        server_version = "Ping-relay"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            # Do not log Authorization headers, request bodies, coordinates, or query strings.
            logger.info("Dashboard HTTP %s %s", self.command, urlsplit(self.path).path[:100])

        def _reply(self, code: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            for header, value in (extra_headers or {}).items():
                self.send_header(header, value)
            self.end_headers()
            self.wfile.write(body)

        def _download(self, body: bytes, content_type: str, filename: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)

        def _security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' https://unpkg.com; "
                "style-src 'self' https://unpkg.com 'unsafe-inline'; "
                "img-src 'self' data: https://tile.openstreetmap.org https://server.arcgisonline.com https://tiles.maps.eox.at; "
                "connect-src 'self'; font-src 'self' data:; object-src 'none'; "
                "base-uri 'self'; form-action 'self'; frame-src 'none'; frame-ancestors 'none'",
            )

        def _bearer_authorized(self) -> bool:
            supplied = self.headers.get("Authorization", "")
            return hmac.compare_digest(supplied, "Bearer " + token)

        def _session_token(self) -> str:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
                morsel = cookie.get(_SESSION_COOKIE)
                return morsel.value if morsel else ""
            except Exception:
                return ""

        def _session_user(self) -> str | None:
            raw = self._session_token()
            if not raw:
                return None
            session_key = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            now = time.time()
            with shared["lock"]:
                session = shared["sessions"].get(session_key)
                if not session:
                    return None
                if (now - session["last_seen"] > _SESSION_IDLE_SECONDS
                        or now - session["created"] > _SESSION_MAX_SECONDS):
                    shared["sessions"].pop(session_key, None)
                    return None
                session["last_seen"] = now
                return str(session["username"])

        def _same_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if origin:
                try:
                    parsed = urlsplit(origin)
                    return (
                        parsed.scheme == "http"
                        and parsed.netloc.casefold() == self.headers.get("Host", "").casefold()
                        and not parsed.username
                        and not parsed.password
                    )
                except ValueError:
                    return False
            return self.headers.get("Sec-Fetch-Site", "").casefold() != "cross-site"

        def _require_auth(self) -> bool:
            if self._bearer_authorized():
                return True
            if self._session_user():
                if self.command == "POST" and not self._same_origin():
                    self._reply(403, {"ok": False, "error": "cross_origin_request_blocked"})
                    return False
                return True
            self._reply(401, {"ok": False, "error": "unauthorized"})
            return False

        def _login(self) -> None:
            if not self._same_origin():
                self._reply(403, {"ok": False, "error": "cross_origin_request_blocked"})
                return
            try:
                payload = self._read_json(maximum=4096)
            except ValueError as exc:
                self._reply(400, {"ok": False, "error": str(exc)})
                return
            if not isinstance(payload, dict):
                self._reply(400, {"ok": False, "error": "invalid_credentials"})
                return
            password = payload.get("password", "")
            if not isinstance(password, str) or len(password) > 1024:
                self._reply(400, {"ok": False, "error": "invalid_credentials"})
                return

            client_ip = str(self.client_address[0])
            attempt_time = time.monotonic()
            retry_after = _reserve_login_attempt(shared, client_ip, attempt_time)
            if retry_after is not None:
                self._reply(429, {"ok": False, "error": "too_many_attempts", "retry_after_seconds": retry_after},
                            {"Retry-After": str(retry_after)})
                return

            # PBKDF2 is deliberately outside the general state lock. A separate
            # lock limits CPU work to one password check on the Pi Zero 2 W.
            if not _check_login_password(shared, password, dashboard_password_hash):
                self._reply(401, {"ok": False, "error": "invalid_credentials"})
                return

            now = time.time()
            with shared["lock"]:
                shared["login_failures"].pop(client_ip, None)
                for key, session in list(shared["sessions"].items()):
                    if (now - session["last_seen"] > _SESSION_IDLE_SECONDS
                            or now - session["created"] > _SESSION_MAX_SECONDS):
                        shared["sessions"].pop(key, None)
                raw_session = secrets.token_urlsafe(32)
                session_key = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
                shared["sessions"][session_key] = {"username": "dashboard", "created": now, "last_seen": now}
                while len(shared["sessions"]) > 64:
                    oldest = min(shared["sessions"], key=lambda key: shared["sessions"][key]["last_seen"])
                    shared["sessions"].pop(oldest, None)

            cookie_value = f"{_SESSION_COOKIE}={raw_session}; Path=/; HttpOnly; SameSite=Strict; Max-Age={_SESSION_MAX_SECONDS}"
            self._reply(200, {"ok": True, "expires_in": _SESSION_MAX_SECONDS},
                        {"Set-Cookie": cookie_value})

        def _logout(self) -> None:
            raw = self._session_token()
            if raw:
                session_key = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                with shared["lock"]:
                    shared["sessions"].pop(session_key, None)
            self._reply(200, {"ok": True, "message": "logged_out"},
                        {"Set-Cookie": f"{_SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"})

        def _read_json(self, maximum: int = 8192) -> Any:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ValueError("Invalid Content-Length") from exc
            if length < 0 or length > maximum:
                raise ValueError("Request body is too large")
            if length == 0:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("Request body must be valid JSON") from exc

        def _serve_file(self, path: Path, content_type: str) -> None:
            try:
                body = path.read_bytes()
            except OSError:
                self._reply(404, {"ok": False, "error": "asset_not_found"})
                return
            if path.name == "index.html":
                hostname = html.escape(socket.gethostname())
                body = body.replace(b"__PINGRELAY_HOSTNAME__", hostname.encode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            request_path = urlsplit(self.path).path
            if request_path == "/health":
                self._reply(200, {"ok": True, "service": "ping-relay"})
                return
            if request_path == "/":
                self._serve_file(static_root / "index.html", "text/html; charset=utf-8")
                return
            if request_path in _ASSETS:
                filename, content_type = _ASSETS[request_path]
                self._serve_file(static_root / filename, content_type)
                return
            if request_path == "/api/session":
                username = self._session_user()
                self._reply(200, {"ok": True, "authenticated": bool(username)})
                return
            if request_path.startswith("/api/") and not self._require_auth():
                return
            if request_path == "/api/diagnostics":
                with shared["lock"]:
                    current_config = copy.deepcopy(shared["config"])
                    last_provider_check = copy.deepcopy(shared.get("last_provider_check"))
                    last_email_attempt = copy.deepcopy(shared.get("last_email_attempt"))
                    started_at = str(shared["service_started_at"])
                    started_monotonic = float(shared["service_started_monotonic"])
                    history_worker = shared.get("history_thread")
                    backup_worker = shared.get("backup_thread")
                snapshot = _diagnostics_snapshot(
                    current_config,
                    root,
                    service_started_at=started_at,
                    service_started_monotonic=started_monotonic,
                    last_provider_check=last_provider_check,
                    last_email_attempt=last_email_attempt,
                    history_worker_running=bool(history_worker and history_worker.is_alive()),
                    backup_worker_running=bool(backup_worker and backup_worker.is_alive()),
                )
                self._reply(200, {"ok": True, "diagnostics": snapshot})
                return
            if request_path == "/api/status":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                requested_tracker = query.get("tracker_id", [None])[0]
                with shared["lock"]:
                    current_config = copy.deepcopy(shared["config"])
                try:
                    payload = _dashboard_status_payload(
                        current_config, root, requested_tracker, shared=shared
                    )
                except ValueError as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:160]})
                    return
                self._reply(200, payload)
                return
            if request_path == "/api/history":
                self._reply(200, {"ok": True, "events": _read_activity(activity_path)})
                return
            if request_path == "/api/location-history/export":
                with shared["lock"]:
                    current_config = copy.deepcopy(shared["config"])
                dashboard_settings = current_config.get("dashboard", {})
                retention = int(dashboard_settings.get("history_retention_days", 7))
                zone = ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                export_format = query.get("format", ["csv"])[0].strip().lower()
                try:
                    selected = get_tracker(current_config, query.get("tracker_id", [None])[0])
                    selected_history_path = tracker_history_path(root, current_config, selected["id"])
                except ValueError as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:160]})
                    return
                if export_format not in {"csv", "gpx"}:
                    self._reply(400, {"ok": False, "error": "unsupported_history_export_format"})
                    return
                try:
                    start_day, end_day, start_time, end_time = _history_date_window(query, zone, retention)
                    with shared["history_lock"]:
                        entries, total_count = query_location_history(
                            selected_history_path, retention, start_time, end_time, limit=20000
                        )
                    if export_format == "csv":
                        body_text = export_location_history_csv(entries)
                        content_type = "text/csv; charset=utf-8"
                        extension = "csv"
                    else:
                        body_text = export_location_history_gpx(entries)
                        content_type = "application/gpx+xml; charset=utf-8"
                        extension = "gpx"
                    first_day = start_day.isoformat() if start_day else "all"
                    last_day = end_day.isoformat() if end_day else "dates"
                    filename = f"pingrelay-{selected['id']}-history-{first_day}-to-{last_day}.{extension}"
                    body = body_text.encode("utf-8")
                    logger.info("Location history exported for tracker %s (%s, %d report(s))",
                                selected["id"], export_format, total_count)
                except (OSError, ValueError, OverflowError):
                    logger.exception("Could not prepare private location history export")
                    self._reply(400, {"ok": False, "error": "location_history_export_failed"})
                    return
                self._download(body, content_type, filename)
                return

            if request_path == "/api/location-history":
                with shared["lock"]:
                    current_config = copy.deepcopy(shared["config"])
                dashboard_settings = current_config.get("dashboard", {})
                enabled = bool(dashboard_settings.get("history_enabled", False))
                retention = int(dashboard_settings.get("history_retention_days", 7))
                refresh_seconds = int(dashboard_settings.get("refresh_seconds", 30))
                zone = ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                try:
                    selected = get_tracker(current_config, query.get("tracker_id", [None])[0])
                    selected_history_path = tracker_history_path(root, current_config, selected["id"])
                    start_day, end_day, start_time, end_time = _history_date_window(query, zone, retention)
                except ValueError as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:160]})
                    return
                except OverflowError:
                    self._reply(400, {"ok": False, "error": "invalid_history_date_range"})
                    return
                try:
                    all_entries, total_count = query_location_history(
                        selected_history_path, retention, start_time, end_time, limit=20000
                    )
                    insights = analyze_location_history(all_entries)
                    heatmap = build_location_heatmap(all_entries)
                    entries = all_entries[-1500:]
                    for entry in entries:
                        entry["coordinates"] = f"{float(entry['latitude']):.6f}, {float(entry['longitude']):.6f}"
                        entry["map_url"] = google_maps_url(float(entry["latitude"]), float(entry["longitude"]), 6)
                        entry["reported_display"] = datetime.fromisoformat(entry["last_reported_at"]).astimezone(
                            zone
                        ).strftime("%d %b %Y, %H:%M:%S %Z")
                    self._reply(200, {
                        "ok": True,
                        "tracker_id": selected["id"],
                        "tracker_name": selected["name"],
                        "enabled": enabled,
                        "retention_days": retention,
                        "refresh_seconds": refresh_seconds,
                        "from": start_day.isoformat() if start_day else None,
                        "to": end_day.isoformat() if end_day else None,
                        "entries": entries,
                        "insights": insights,
                        "heatmap": heatmap,
                        "total_count": total_count,
                        "truncated": total_count > len(entries),
                    })
                except (OSError, ValueError):
                    logger.exception("Could not read private location history for tracker %s", selected["id"])
                    self._reply(500, {"ok": False, "error": "location_history_unavailable"})
                return
            if request_path == "/api/geofences/events/export":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                try:
                    with shared["lock"]:
                        current_config = copy.deepcopy(shared["config"])
                    selected = get_tracker(current_config, query.get("tracker_id", [None])[0])
                    start_day, end_day, start_time, end_time = _geofence_date_window(
                        query, ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))
                    )
                    zone_filter = query.get("geofence_id", [None])[0]
                    with shared["history_lock"]:
                        zones = [
                            item for item in load_geofences(geofences_path(root))
                            if item.get("tracker_id") == selected["id"]
                        ]
                        if zone_filter and not any(item["id"] == zone_filter for item in zones):
                            raise ValueError("Unknown geofence for the selected tracker")
                        events = geofence_events(
                            geofence_state_path(root), selected["id"], zone_filter, start_time, end_time
                        )
                    content = export_geofence_events_csv(events).encode("utf-8")
                    filename = f"pingrelay-{selected['id']}-events-{start_day}-{end_day}.csv"
                    self._download(content, "text/csv; charset=utf-8", filename)
                except (OSError, ValueError, OverflowError) as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:180]})
                return
            if request_path == "/api/geofences/export":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                try:
                    with shared["lock"]:
                        current_config = copy.deepcopy(shared["config"])
                    selected = get_tracker(current_config, query.get("tracker_id", [None])[0])
                    with shared["history_lock"]:
                        zones = [
                            item for item in load_geofences(geofences_path(root))
                            if item.get("tracker_id") == selected["id"]
                        ]
                    content = export_geofences_csv(zones).encode("utf-8")
                    filename = f"pingrelay-{selected['id']}-geofences.csv"
                    self._download(content, "text/csv; charset=utf-8", filename)
                except (OSError, ValueError) as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:180]})
                return
            if request_path in {"/api/geofences", "/api/geofences/visits", "/api/geofences/events"}:
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                try:
                    with shared["lock"]:
                        current_config = copy.deepcopy(shared["config"])
                    selected = get_tracker(current_config, query.get("tracker_id", [None])[0])
                    scoped_config = tracker_config(current_config, selected["id"])
                    state_freshness_window = min(
                        120, int(scoped_config.get("location", {}).get("max_age_minutes", 360))
                    )
                    zone_filter = query.get("geofence_id", [None])[0]
                    with shared["history_lock"]:
                        zones = [
                            item for item in load_geofences(geofences_path(root))
                            if item.get("tracker_id") == selected["id"]
                        ]
                        state_summary = geofence_state_summary(
                            geofence_state_path(root), zones, selected["id"]
                        )
                        if request_path == "/api/geofences":
                            for item in zones:
                                last_reported_at = state_summary.get(item["id"], {}).get("last_reported_at")
                                item["last_reported_at"] = last_reported_at
                                item["state_age_minutes"] = None
                                item["current_state"] = None
                                if last_reported_at:
                                    try:
                                        state_time = datetime.fromisoformat(last_reported_at.replace("Z", "+00:00"))
                                        if state_time.tzinfo is not None and state_time.utcoffset() is not None:
                                            age_minutes = (datetime.now(timezone.utc) - state_time.astimezone(timezone.utc)).total_seconds() / 60
                                            item["state_age_minutes"] = round(age_minutes, 1)
                                            if 0 <= age_minutes <= state_freshness_window:
                                                item["current_state"] = state_summary.get(item["id"], {}).get("inside")
                                    except (TypeError, ValueError, OverflowError):
                                        pass
                                all_visits = geofence_visits(
                                    geofence_state_path(root), selected["id"], item["id"]
                                )
                                item["visit_count"] = len(all_visits)
                                item["total_visit_minutes"] = sum(
                                    int(visit.get("duration_minutes") or 0) for visit in all_visits
                                )
                                item["visits"] = all_visits[:20]
                                item["recent_events"] = recent_geofence_events(
                                    geofence_state_path(root), selected["id"], item["id"], limit=20
                                )
                            self._reply(200, {
                                "ok": True,
                                "tracker_id": selected["id"],
                                "tracker_name": selected["name"],
                                "zones": zones,
                            })
                            return
                        start_day, end_day, start_time, end_time = _geofence_date_window(
                            query, ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))
                        )
                        if zone_filter and not any(item["id"] == zone_filter for item in zones):
                            raise ValueError("Unknown geofence for the selected tracker")
                        if request_path == "/api/geofences/visits":
                            visits = geofence_visits(
                                geofence_state_path(root), selected["id"], zone_filter, start_time, end_time
                            )
                            response_payload = {
                                "ok": True,
                                "tracker_id": selected["id"],
                                "from": start_day.isoformat(),
                                "to": end_day.isoformat(),
                                "visits": visits[:1000],
                                "total_count": len(visits),
                            }
                        else:
                            events = geofence_events(
                                geofence_state_path(root), selected["id"], zone_filter, start_time, end_time
                            )
                            response_payload = {
                                "ok": True,
                                "tracker_id": selected["id"],
                                "from": start_day.isoformat(),
                                "to": end_day.isoformat(),
                                "events": events[:100],
                                "total_count": len(events),
                            }
                    self._reply(200, response_payload)
                except (OSError, ValueError, OverflowError) as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:180]})
                return
            if request_path == "/api/settings":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                requested_tracker = query.get("tracker_id", [None])[0]
                with shared["lock"]:
                    try:
                        settings_payload = _public_settings(shared["config"], requested_tracker)
                    except ValueError as exc:
                        self._reply(400, {"ok": False, "error": str(exc)[:160]})
                        return
                self._reply(200, {"ok": True, "settings": settings_payload})
                return
            self._reply(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:
            request_path = urlsplit(self.path).path
            if request_path == "/api/login":
                self._login()
                return
            if request_path == "/api/logout":
                if not self._require_auth():
                    return
                self._logout()
                return
            if request_path not in {
                "/api/send", "/api/settings", "/api/refresh", "/api/location-history/clear",
                "/api/geofences/save", "/api/geofences/delete", "/api/geofences/import", legacy_send_path,
            }:
                self._reply(404, {"ok": False, "error": "not_found"})
                return
            if not self._require_auth():
                return

            try:
                payload = self._read_json(maximum=1_100_000 if request_path == "/api/geofences/import" else 8192)
            except ValueError as exc:
                self._reply(400, {"ok": False, "error": str(exc)})
                return
            if not isinstance(payload, dict):
                self._reply(400, {"ok": False, "error": "Request body must be a JSON object"})
                return

            if request_path == "/api/geofences/import":
                try:
                    with shared["lock"]:
                        current_config = copy.deepcopy(shared["config"])
                    requested_tracker = payload.get("tracker_id")
                    if requested_tracker is None and len(list_trackers(current_config, include_disabled=False)) > 1:
                        raise ValueError("Specify tracker_id when multiple trackers are configured")
                    selected = get_tracker(current_config, requested_tracker)
                    csv_text = payload.get("csv")
                    imported = import_geofences_csv(csv_text, selected["id"])
                    with shared["history_lock"]:
                        zones = load_geofences(geofences_path(root))
                        if len(zones) + len(imported) > 100:
                            raise ValueError("Import would exceed the 100-geofence limit")
                        existing_ids = {item["id"] for item in zones}
                        if any(item["id"] in existing_ids for item in imported):
                            raise ValueError("Imported geofence IDs conflict with existing zones")
                        zones.extend(imported)
                        save_geofences(geofences_path(root), zones)
                    shared["history_wakeup"].set()
                    self._reply(200, {
                        "ok": True,
                        "tracker_id": selected["id"],
                        "tracker_name": selected["name"],
                        "imported_count": len(imported),
                    })
                except (OSError, ValueError) as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:220]})
                return

            if request_path == "/api/geofences/save":
                try:
                    with shared["lock"]:
                        current_config = copy.deepcopy(shared["config"])
                    requested_tracker = payload.get("tracker_id")
                    if requested_tracker is None and len(list_trackers(current_config, include_disabled=False)) > 1:
                        raise ValueError("Specify tracker_id when multiple trackers are configured")
                    selected = get_tracker(current_config, requested_tracker)
                    candidate = dict(payload)
                    candidate["tracker_id"] = selected["id"]
                    zone = validate_geofence(candidate)
                    with shared["history_lock"]:
                        zones = load_geofences(geofences_path(root))
                        existing = next((item for item in zones if item["id"] == zone["id"]), None)
                        if existing and existing.get("tracker_id") != selected["id"]:
                            raise ValueError("That geofence belongs to a different tracker")
                        if existing:
                            zone["created_at"] = existing.get("created_at", zone["created_at"])
                            zone["updated_at"] = datetime.now(timezone.utc).isoformat()
                            geometry_changed = any(
                                existing.get(field) != zone.get(field)
                                for field in ("type", "center", "radius_meters", "vertices", "path", "width_meters", "enabled")
                            )
                            dwell_settings_changed = (
                                existing.get("dwell_enabled", False) != zone.get("dwell_enabled", False)
                                or existing.get("dwell_minutes") != zone.get("dwell_minutes")
                            )
                            if geometry_changed:
                                reset_geofence_monitoring_state(geofence_state_path(root), zone["id"])
                            elif dwell_settings_changed:
                                reset_geofence_dwell_tracking_state(geofence_state_path(root), zone["id"])
                            zones = [zone if item["id"] == zone["id"] else item for item in zones]
                        else:
                            zones.append(zone)
                        save_geofences(geofences_path(root), zones)
                    shared["history_wakeup"].set()
                    self._reply(200, {"ok": True, "geofence": zone})
                except (OSError, ValueError) as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:180]})
                return

            if request_path == "/api/geofences/delete":
                try:
                    geofence_id = payload.get("id")
                    if not isinstance(geofence_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", geofence_id):
                        raise ValueError("A valid geofence ID is required")
                    with shared["lock"]:
                        current_config = copy.deepcopy(shared["config"])
                    requested_tracker = payload.get("tracker_id")
                    if requested_tracker is None and len(list_trackers(current_config, include_disabled=False)) > 1:
                        raise ValueError("Specify tracker_id when multiple trackers are configured")
                    selected = get_tracker(current_config, requested_tracker)
                    with shared["history_lock"]:
                        zones = load_geofences(geofences_path(root))
                        existing = next((item for item in zones if item["id"] == geofence_id), None)
                        if not existing or existing.get("tracker_id") != selected["id"]:
                            raise ValueError("Geofence not found for the selected tracker")
                        save_geofences(
                            geofences_path(root),
                            [item for item in zones if item["id"] != geofence_id],
                        )
                        remove_geofence_state(geofence_state_path(root), geofence_id)
                    self._reply(200, {"ok": True, "deleted_id": geofence_id})
                except (OSError, ValueError) as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:180]})
                return

            if request_path == "/api/location-history/clear":
                try:
                    with shared["lock"]:
                        current_config = copy.deepcopy(shared["config"])
                    if payload.get("tracker_id") is None and len(list_trackers(current_config, include_disabled=False)) > 1:
                        self._reply(400, {"ok": False, "error": "tracker_id_required"})
                        return
                    selected = get_tracker(current_config, payload.get("tracker_id"))
                    selected_history_path = tracker_history_path(root, current_config, selected["id"])
                    with shared["history_lock"]:
                        clear_location_history(selected_history_path)
                    self._reply(200, {"ok": True, "tracker_id": selected["id"], "message": "location_history_cleared"})
                except ValueError as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:160]})
                except OSError:
                    logger.exception("Could not clear private location history")
                    self._reply(500, {"ok": False, "error": "location_history_clear_failed"})
                return

            if request_path == "/api/settings":
                try:
                    requested_tracker = payload.get("tracker_id")
                    clean_payload = {key: value for key, value in payload.items() if key != "tracker_id"}
                    with shared["lock"]:
                        if requested_tracker is None and len(list_trackers(shared["config"], include_disabled=False)) > 1:
                            raise ValueError("Multiple trackers are configured. Specify tracker_id.")
                        updated = _validate_settings_update(shared["config"], clean_payload, requested_tracker)
                        saved_payload = _dashboard_settings_document(updated)
                        _save_dashboard_settings(settings_path, saved_payload)
                        shared["config"] = updated
                        shared["history_wakeup"].set()
                        settings_result = _public_settings(updated, requested_tracker)
                    logger.info("Ping-relay dashboard settings updated for tracker %s", settings_result["tracker_id"])
                    self._reply(200, {"ok": True, "settings": settings_result})
                except (ValueError, OSError) as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:200]})
                return

            if request_path == "/api/refresh":
                with shared["lock"]:
                    current_config = copy.deepcopy(shared["config"])
                requested_tracker = payload.get("tracker_id")
                if requested_tracker is None and len(list_trackers(current_config, include_disabled=False)) > 1:
                    self._reply(400, {"ok": False, "error": "tracker_id_required"})
                    return
                try:
                    selected = get_tracker(current_config, requested_tracker)
                    status_payload = _dashboard_status_payload(
                        current_config,
                        root,
                        selected["id"],
                        force_refresh_id=selected["id"],
                        shared=shared,
                    )
                except ValueError as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:160]})
                    return
                status = status_payload["location"]
                checked_at = status.get("checked_at") or datetime.now(
                    ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))
                ).isoformat()
                report = status.get("report")
                if report:
                    kind = "success" if status.get("state") == "available" else "warning"
                    title = "Location source checked: " + selected["name"]
                    detail = "Latest report read; source timestamp: " + str(report["last_reported_at"])
                elif status.get("state") == "waiting":
                    kind, title = "warning", "Waiting for first report: " + selected["name"]
                    detail = status.get("message", "No location report is available yet.")
                else:
                    kind, title = "error", "Location source unavailable: " + selected["name"]
                    detail = status.get("message", "The configured location source could not be read.")
                try:
                    _append_activity(activity_path, {
                        "timestamp": checked_at,
                        "kind": kind,
                        "title": title,
                        "detail": detail[:180],
                    })
                except OSError:
                    logger.exception("Could not record manual location refresh")
                logger.info("Ping-relay tracker %s manually refreshed (state=%s)", selected["id"], status.get("state"))
                status_payload["refresh_mode"] = "provider_refresh"
                self._reply(200, status_payload)
                return

            if not isinstance(payload, dict) or payload.get("action", "send") != "send":
                self._reply(400, {"ok": False, "error": "unsupported_action"})
                return

            with shared["lock"]:
                now = time.monotonic()
                wait_left = cooldown - (now - shared["last_request"])
                if wait_left > 0:
                    self._reply(429, {"ok": False, "error": "cooldown", "retry_after_seconds": int(wait_left) + 1})
                    return
                try:
                    selected = get_tracker(shared["config"], payload.get("tracker_id"))
                except ValueError as exc:
                    self._reply(400, {"ok": False, "error": str(exc)[:160]})
                    return
                if payload.get("tracker_id") is None and len(list_trackers(shared["config"], include_disabled=False)) > 1:
                    self._reply(400, {"ok": False, "error": "tracker_id_required"})
                    return
                shared["last_request"] = now
                current_config = copy.deepcopy(shared["config"])
                scoped_config = tracker_config(current_config, selected["id"])

            ensure_tracker_storage_safe(root, current_config, selected["id"])

            attempt_at = datetime.now(ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))).isoformat()
            _record_email_attempt(shared, attempt_at, "sending", "Sending " + selected["name"] + " location email.")
            try:
                report = get_provider(scoped_config, root).get_location()
                if report.is_test:
                    raise LocationError("Simulated TEST reports cannot be emailed as a real tracker location.")
                send_location_email(report, scoped_config, root, logger)
                timestamp = datetime.now(ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))).isoformat()
                try:
                    _append_activity(activity_path, {
                        "timestamp": timestamp,
                        "kind": "success",
                        "title": "Location email sent: " + selected["name"],
                        "detail": f"Tracker {selected['id']} · delivered to {len(current_config['email'].get('recipients', []))} recipient(s)",
                    })
                except OSError:
                    logger.exception("Email sent, but dashboard activity could not be written")
                _record_email_attempt(
                    shared, timestamp, "sent",
                    f"{selected['name']} delivered to {len(current_config['email'].get('recipients', []))} configured recipient(s).",
                )
                logger.info("Ping-relay dashboard-triggered location email sent for tracker %s", selected["id"])
                self._reply(200, {"ok": True, "message": "Location email sent successfully for " + selected["name"]})
            except LocationError as exc:
                failed_at = datetime.now(ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))).isoformat()
                _record_email_attempt(shared, failed_at, "not_sent", str(exc)[:180])
                try:
                    _append_activity(activity_path, {
                        "timestamp": datetime.now().astimezone().isoformat(),
                        "kind": "warning",
                        "title": "Location email not sent: " + selected["name"],
                        "detail": ("Tracker " + selected["id"] + " · " + str(exc))[:180],
                    })
                except OSError:
                    logger.exception("Could not record failed location request in dashboard activity")
                self._reply(409, {"ok": False, "error": str(exc)[:240]})
            except Exception as exc:
                failed_at = datetime.now(ZoneInfo(str(current_config.get("timezone", "Asia/Ho_Chi_Minh")))).isoformat()
                _record_email_attempt(shared, failed_at, "failed", f"Delivery failed ({exc.__class__.__name__}). Check service logs.")
                logger.exception("Dashboard-triggered send failed")
                try:
                    _append_activity(activity_path, {
                        "timestamp": datetime.now().astimezone().isoformat(),
                        "kind": "error",
                        "title": "Email delivery failed: " + selected["name"],
                        "detail": "Tracker " + selected["id"] + " · " + exc.__class__.__name__ + ": " + str(exc)[:120],
                    })
                except OSError:
                    logger.exception("Could not record failed email delivery in dashboard activity")
                self._reply(502, {"ok": False, "error": f"Email delivery failed ({exc.__class__.__name__})"})

    server = _BoundedThreadingHTTPServer((bind, port), Handler)
    history_thread = threading.Thread(
        target=_history_collection_worker,
        args=(shared, root, location_history_path, shared["history_lock"], logger,
              history_stop, history_wakeup),
        name="pingrelay-location-history",
        daemon=True,
    )
    with shared["lock"]:
        shared["history_thread"] = history_thread
    history_thread.start()
    backup_thread = threading.Thread(
        target=_backup_collection_worker,
        args=(shared, root, service_config_file, logger, backup_stop),
        name="pingrelay-backup-collector",
        daemon=True,
    )
    with shared["lock"]:
        shared["backup_thread"] = backup_thread
    backup_thread.start()
    logger.info("Ping-relay background location-history collector started")
    logger.info("Ping-relay automatic backup worker started")
    logger.info("Ping-relay private dashboard listening on %s:%d", bind, port)
    print(f"Ping-relay private dashboard listening on http://{bind}:{port}/")
    print("Dashboard login uses password-only sessions; bearer authentication remains available for API integrations.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("Stopping Ping-relay dashboard...")
    finally:
        history_stop.set()
        history_wakeup.set()
        backup_stop.set()
        history_thread.join(timeout=2)
        backup_thread.join(timeout=2)
        server.server_close()
