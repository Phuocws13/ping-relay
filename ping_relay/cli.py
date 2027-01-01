from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import sys
from getpass import getpass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__
from .config import ConfigError, PROJECT_ROOT, load_config, load_environment, resolve_project_path
from .email_service import build_message, send_location_email, send_message
from .location import get_provider
from .logging_setup import setup_logging
from .models import LocationError, LocationReport
from .dashboard import hash_dashboard_password, run_dashboard
from .providers.json_file import JsonFileProvider, write_location_file


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ping-relay",
        description="Private PingRelay location dashboard and notification service. The live Find My provider is a separate integration step.",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json (default: project config.json)")
    parser.add_argument("--version", action="version", version=f"PingRelay {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("check", help="Validate configuration and show readiness")
    preview = commands.add_parser("preview", help="Render a local email preview without sending")
    preview.add_argument("--test-data", action="store_true", help="Use clearly labelled simulated coordinates")
    preview.add_argument("--output", type=Path, default=Path("output/preview.html"), help="HTML preview output path")

    test_email = commands.add_parser("test-email", help="Send a clearly labelled test email using simulated data")
    test_email.add_argument("--confirm", action="store_true", help="Required confirmation that the message uses fake coordinates")

    send = commands.add_parser("send", help="Retrieve the configured location report and send an email")
    send.add_argument("--force-stale", action="store_true", help="Override stale-location blocking; use only after reviewing the age")

    commands.add_parser("status", help="Show non-sensitive service readiness")
    commands.add_parser("generate-token", help="Generate a random private dashboard/API bearer token")
    commands.add_parser("setup-login", help="Set the dashboard username and password hash in .env")
    simulator = commands.add_parser("simulate-location", help="Write a clearly marked test report to a separate JSON file")
    simulator.add_argument("--latitude", type=float, default=0.0, help="Test latitude (default: 0)")
    simulator.add_argument("--longitude", type=float, default=0.0, help="Test longitude (default: 0)")
    simulator.add_argument("--output", type=Path, default=Path("data/simulated_location.json"), help="Test path; does not overwrite the configured live bridge by default")
    validator = commands.add_parser("validate-location", help="Validate a location bridge JSON file without sending email")
    validator.add_argument("--file", type=Path, default=None, help="File to validate (default: configured live bridge)")
    commands.add_parser("serve", help="Run the private map dashboard and authenticated API")
    return parser


def _test_report(config: dict) -> LocationReport:
    zone = ZoneInfo(str(config.get("timezone", "Asia/Ho_Chi_Minh")))
    now = datetime.now(zone)
    return LocationReport(
        device_name=str(config["device"]["name"]),
        latitude=0.0,
        longitude=0.0,
        last_reported_at=now,
        source="SIMULATED TEST DATA — not a real Find My report",
        is_test=True,
    )


def _get_report(config: dict, root: Path) -> LocationReport:
    provider = get_provider(config, root)
    return provider.get_location()


def _smtp_ready() -> bool:
    return bool(os.getenv("SMTP_PASSWORD", "").strip())


def _print_status(config: dict, root: Path) -> None:
    location = config["location"]
    provider = str(location.get("provider"))
    if provider == "json_file":
        report_path = resolve_project_path(root, str(location.get("file", "data/current_location.json")))
        provider_state = f"JSON bridge: {'present' if report_path.is_file() else 'not created yet'} ({report_path})"
    else:
        provider_state = "Find My provider: selected but not integrated"

    webhook = config["webhook"]
    print(f"PingRelay {__version__}")
    print(f"Location provider: {provider_state}")
    sender = str(config['email'].get('sender', '')).lower()
    recipients = [str(item).lower() for item in config['email'].get('recipients', [])]
    placeholders = (not sender or sender.endswith('@example.com') or sender.startswith('your-')
                    or any(item.endswith('@example.com') or item.startswith('your-') for item in recipients))
    print(f"Email addresses: {'PLACEHOLDERS — edit config.json' if placeholders else 'configured'}")
    print(f"Recipients configured: {len(recipients)}")
    print(f"SMTP password loaded: {'yes' if _smtp_ready() else 'no'}")
    print(f"Private dashboard/API enabled: {'yes' if webhook.get('enabled') else 'no'}")
    print(f"Dashboard/API token loaded: {'yes' if len((os.getenv('PINGRELAY_API_TOKEN', '') or os.getenv('FTRACK_WEBHOOK_TOKEN', '')).strip()) >= 32 else 'no'}")
    print(f"Dashboard username configured: {'yes' if os.getenv('PINGRELAY_USERNAME', '').strip() else 'no'}")
    print(f"Dashboard password hash configured: {'yes' if os.getenv('PINGRELAY_PASSWORD_HASH', '').strip() else 'no'}")
    print("Location history: disabled by default; no coordinates are logged by this app")


def _setup_login(root: Path) -> int:
    print("Set the credentials used by the PingRelay web dashboard.")
    username = input("Dashboard username [admin]: ").strip() or "admin"
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", username):
        print("Username must be 1–40 characters using letters, numbers, dot, underscore, or hyphen.", file=sys.stderr)
        return 2
    password = getpass("New dashboard password (minimum 12 characters): ")
    if len(password) < 12 or len(password) > 1024:
        print("Password must contain 12–1024 characters.", file=sys.stderr)
        return 2
    confirmation = getpass("Confirm dashboard password: ")
    if not secrets.compare_digest(password.encode("utf-8"), confirmation.encode("utf-8")):
        print("Passwords did not match; no changes were made.", file=sys.stderr)
        return 2

    env_path = root / ".env"
    try:
        existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    except OSError as exc:
        print(f"Cannot read .env: {exc}", file=sys.stderr)
        return 1
    values = {
        "PINGRELAY_USERNAME": username,
        "PINGRELAY_PASSWORD_HASH": hash_dashboard_password(password),
    }
    output: list[str] = []
    written: set[str] = set()
    for line in existing:
        candidate = line.strip()
        if candidate.startswith("export "):
            candidate = candidate[7:].strip()
        key = candidate.split("=", 1)[0].strip() if "=" in candidate and not candidate.startswith("#") else ""
        if key in values:
            if key not in written:
                output.append(f"{key}={values[key]}")
                written.add(key)
        else:
            output.append(line)
    for key, value in values.items():
        if key not in written:
            output.append(f"{key}={value}")
    temporary = env_path.with_name(".env.tmp")
    try:
        temporary.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        os.replace(temporary, env_path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        print(f"Could not safely update .env: {exc}", file=sys.stderr)
        return 1
    print(f"Dashboard login saved for user '{username}'. The password itself was not written to disk.")
    print("Restart ping-relay.service to load the new credentials.")
    return 0


def _run(args: argparse.Namespace) -> int:
    config, root = load_config(args.config)
    load_environment(root / ".env")

    if args.command == "generate-token":
        print(secrets.token_urlsafe(36))
        print("Copy this into PINGRELAY_API_TOKEN in .env. FTRACK_WEBHOOK_TOKEN remains accepted as a legacy fallback. Keep it secret and never commit it.")
        return 0

    if args.command == "setup-login":
        return _setup_login(root)

    if args.command == "simulate-location":
        output = resolve_project_path(root, str(args.output))
        report = write_location_file(output, {
            "device_name": str(config["device"]["name"]),
            "latitude": args.latitude,
            "longitude": args.longitude,
            "last_reported_at": datetime.now(ZoneInfo(str(config.get("timezone", "Asia/Ho_Chi_Minh")))).isoformat(),
            "source": "SIMULATED TEST DATA — not a real Find My report",
            "is_test": True,
        }, str(config["device"]["name"]))
        print(f"TEST location report written atomically to: {output}")
        print(f"Coordinates: {report.latitude:.6f}, {report.longitude:.6f}")
        print("This file is separate from the configured live bridge and cannot be emailed as a real location.")
        return 0

    logger = setup_logging(config, root)

    if args.command == "check":
        _print_status(config, root)
        print("Configuration: valid")
        return 0

    if args.command == "status":
        _print_status(config, root)
        return 0

    if args.command == "validate-location":
        path = (resolve_project_path(root, str(args.file)) if args.file
                else resolve_project_path(root, str(config["location"].get("file", "data/current_location.json"))))
        report = JsonFileProvider(path, str(config["device"]["name"])).get_location()
        print("TEST DATA — sending prohibited" if report.is_test else "REAL SOURCE DATA")
        print(f"Valid location report: {report.device_name}")
        print(f"Reported at: {report.last_reported_at.isoformat()}")
        print(f"Coordinates: {report.latitude:.6f}, {report.longitude:.6f}")
        print(f"Source: {report.source}")
        return 0

    if args.command == "preview":
        report = _test_report(config) if args.test_data else _get_report(config, root)
        message = build_message(report, config, root, is_test=args.test_data)
        html_part = message.get_body(preferencelist=("html",))
        output = resolve_project_path(root, str(args.output))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(html_part.get_content() if html_part else "", encoding="utf-8")
        try:
            output.chmod(0o600)
        except OSError:
            pass
        print(f"HTML preview written to: {output}")
        if args.test_data:
            print("WARNING: This preview contains simulated coordinates (0,0), not the tracker's location.")
        return 0

    if args.command == "test-email":
        if not args.confirm:
            print("Refusing to send simulated coordinates without --confirm.", file=sys.stderr)
            print("Run: ./ping-relay test-email --confirm", file=sys.stderr)
            return 2
        report = _test_report(config)
        send_location_email(report, config, root, logger, is_test=True)
        print("Test email sent. It contains simulated coordinates and is clearly labelled TEST.")
        return 0

    if args.command == "send":
        report = _get_report(config, root)
        if report.is_test:
            raise LocationError("Refusing to email a simulated TEST report as a real tracker location.")
        send_location_email(report, config, root, logger, force_stale=args.force_stale)
        print("Location email sent successfully.")
        return 0

    if args.command == "serve":
        run_dashboard(config, root, logger)
        return 0

    raise RuntimeError("Unknown command")


def main() -> int:
    args = _parser().parse_args()
    try:
        return _run(args)
    except (ConfigError, ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        logging.getLogger("ping-relay").exception("Unexpected failure")
        print(f"Unexpected error: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
