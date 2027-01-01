from __future__ import annotations

import html
import logging
import os
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime, parseaddr
from pathlib import Path
from string import Template
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .config import resolve_project_path
from .location import validate_freshness
from .models import LocationError, LocationReport


class EmailConfigurationError(RuntimeError):
    """SMTP configuration is incomplete or invalid."""


def google_maps_url(latitude: float, longitude: float, precision: int = 6) -> str:
    lat = f"{latitude:.{precision}f}"
    lon = f"{longitude:.{precision}f}"
    return "https://www.google.com/maps?q=" + quote(f"{lat},{lon}", safe=",")


def _format_timestamp(value: datetime, timezone_name: str) -> str:
    zone = ZoneInfo(timezone_name)
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def build_template_context(
    report: LocationReport,
    config: dict[str, Any],
    is_test: bool = False,
    now: datetime | None = None,
    force_stale: bool = False,
) -> dict[str, str]:
    timezone_name = str(config.get("timezone", "Asia/Ho_Chi_Minh"))
    zone = ZoneInfo(timezone_name)
    current = (now or datetime.now(zone)).astimezone(zone)
    freshness = validate_freshness(report, config, force_stale=force_stale, now=current)
    precision = int(config["location"].get("coordinate_precision", 6))
    lat = f"{report.latitude:.{precision}f}"
    lon = f"{report.longitude:.{precision}f}"
    map_url = google_maps_url(report.latitude, report.longitude, precision)

    if is_test:
        freshness_label = "TEST — SIMULATED DATA"
        status_message = "This is a test email. The coordinates below are simulated and are NOT the FineTrack's location."
    else:
        freshness_label = str(freshness["freshness"])
        status_message = str(freshness["status_message"])

    return {
        "device_name": report.device_name,
        "latitude": lat,
        "longitude": lon,
        "coordinates": f"{lat}, {lon}",
        "map_url": map_url,
        "last_reported_at": _format_timestamp(report.last_reported_at, timezone_name),
        "retrieved_at": current.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "age_text": str(freshness["age_text"]),
        "freshness": freshness_label,
        "status_message": status_message,
        "source": report.source,
        "timezone": timezone_name,
        "test_banner": "TEST EMAIL — SIMULATED LOCATION" if is_test else "",
        "test_prefix": "[TEST] " if is_test else "",
    }


def _render_template(path: Path, values: dict[str, str], is_html: bool) -> str:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EmailConfigurationError(f"Cannot read email template: {path}") from exc
    if is_html:
        safe_values = {key: html.escape(value, quote=True) for key, value in values.items()}
        safe_values["map_url"] = html.escape(values["map_url"], quote=True)
        return Template(content).safe_substitute(safe_values)
    return Template(content).safe_substitute(values)


def build_message(
    report: LocationReport,
    config: dict[str, Any],
    root: Path,
    is_test: bool = False,
    force_stale: bool = False,
) -> EmailMessage:
    values = build_template_context(report, config, is_test=is_test, force_stale=force_stale)
    email_config = config["email"]
    recipients = [address.strip() for address in email_config["recipients"]]
    sender = str(email_config["sender"]).strip()
    subject_template = str(email_config["subject"])
    try:
        subject = subject_template.format(device_name=report.device_name, test_prefix=values["test_prefix"])
    except (KeyError, ValueError) as exc:
        raise EmailConfigurationError("email.subject supports only {device_name} and {test_prefix} placeholders") from exc
    if is_test and not subject.startswith("[TEST]"):
        subject = "[TEST] " + subject

    html_path = resolve_project_path(root, str(email_config.get("html_template", "templates/email.html")))
    text_path = resolve_project_path(root, str(email_config.get("text_template", "templates/email.txt")))
    html_body = _render_template(html_path, values, is_html=True)
    text_body = _render_template(text_path, values, is_html=False)

    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message["Date"] = format_datetime(datetime.now().astimezone())
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def _smtp_settings(config: dict[str, Any], sender: str) -> dict[str, Any]:
    smtp = config["smtp"]
    host = os.getenv("SMTP_HOST", str(smtp.get("host", "smtp.gmail.com"))).strip()
    try:
        port = int(os.getenv("SMTP_PORT", str(smtp.get("port", 587))))
        timeout = int(os.getenv("SMTP_TIMEOUT_SECONDS", str(smtp.get("timeout_seconds", 20))))
    except ValueError as exc:
        raise EmailConfigurationError("SMTP_PORT and SMTP_TIMEOUT_SECONDS must be integers") from exc
    security = os.getenv("SMTP_SECURITY", str(smtp.get("security", "starttls"))).strip().lower()
    username = os.getenv("SMTP_USERNAME", sender).strip()
    password = os.getenv("SMTP_PASSWORD", "")
    if not host or not 1 <= port <= 65535 or timeout <= 0:
        raise EmailConfigurationError("SMTP host, port or timeout is invalid")
    if security not in {"starttls", "ssl"}:
        raise EmailConfigurationError("SMTP_SECURITY must be 'starttls' or 'ssl'")
    if not username or not password:
        raise EmailConfigurationError("SMTP_USERNAME/SMTP_PASSWORD are missing. Configure them in the protected .env file.")
    return {"host": host, "port": port, "timeout": timeout, "security": security, "username": username, "password": password}


def _validate_email_address(address: str, label: str) -> None:
    parsed_name, parsed_address = parseaddr(address)
    if parsed_address != address or "@" not in parsed_address or any(ch in address for ch in "\r\n"):
        raise EmailConfigurationError(f"{label} is not a valid email address")
    if parsed_address.lower().endswith("@example.com") or parsed_address.lower().startswith("your-"):
        raise EmailConfigurationError(f"Replace the example placeholder for {label} in config.json before sending")


def send_message(message: EmailMessage, config: dict[str, Any], logger: logging.Logger) -> None:
    sender = str(config["email"]["sender"]).strip()
    recipients = [address.strip() for address in config["email"]["recipients"]]
    _validate_email_address(sender, "email.sender")
    for index, recipient in enumerate(recipients, start=1):
        _validate_email_address(recipient, f"email.recipients[{index - 1}]")
    settings = _smtp_settings(config, sender)
    context = ssl.create_default_context()

    try:
        if settings["security"] == "ssl":
            with smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=settings["timeout"], context=context) as smtp:
                smtp.login(settings["username"], settings["password"])
                smtp.send_message(message, from_addr=sender, to_addrs=recipients)
        else:
            with smtplib.SMTP(settings["host"], settings["port"], timeout=settings["timeout"]) as smtp:
                smtp.ehlo()
                smtp.starttls(context=context)
                smtp.ehlo()
                smtp.login(settings["username"], settings["password"])
                smtp.send_message(message, from_addr=sender, to_addrs=recipients)
    except (smtplib.SMTPException, OSError) as exc:
        logger.exception("SMTP delivery failed")
        raise RuntimeError(f"SMTP delivery failed: {exc.__class__.__name__}: {exc}") from exc

    logger.info("Location email delivered (recipient_count=%d)", len(recipients))


def send_location_email(
    report: LocationReport,
    config: dict[str, Any],
    root: Path,
    logger: logging.Logger,
    force_stale: bool = False,
    is_test: bool = False,
) -> None:
    if report.is_test and not is_test:
        raise LocationError("Simulated TEST location reports cannot be sent as real tracker emails.")
    message = build_message(report, config, root, is_test=is_test, force_stale=force_stale)
    send_message(message, config, logger)
