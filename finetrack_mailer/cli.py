from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__
from .config import ConfigError, PROJECT_ROOT, load_config, load_environment, resolve_project_path
from .email_service import build_message, send_location_email, send_message
from .location import get_provider
from .logging_setup import setup_logging
from .models import LocationReport
from .dashboard import run_dashboard


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="finetrack",
        description="Private FineTrack map dashboard and location-to-email service. The live Find My provider is a separate integration step.",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json (default: project config.json)")
    parser.add_argument("--version", action="version", version=f"FineTrack Mailer {__version__}")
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
    print(f"FineTrack Mailer {__version__}")
    print(f"Location provider: {provider_state}")
    sender = str(config['email'].get('sender', '')).lower()
    recipients = [str(item).lower() for item in config['email'].get('recipients', [])]
    placeholders = (not sender or sender.endswith('@example.com') or sender.startswith('your-')
                    or any(item.endswith('@example.com') or item.startswith('your-') for item in recipients))
    print(f"Email addresses: {'PLACEHOLDERS — edit config.json' if placeholders else 'configured'}")
    print(f"Recipients configured: {len(recipients)}")
    print(f"SMTP password loaded: {'yes' if _smtp_ready() else 'no'}")
    print(f"Private dashboard/API enabled: {'yes' if webhook.get('enabled') else 'no'}")
    print(f"Dashboard/API token loaded: {'yes' if len(os.getenv('FTRACK_WEBHOOK_TOKEN', '')) >= 32 else 'no'}")
    print("Location history: disabled by default; no coordinates are logged by this app")


def _run(args: argparse.Namespace) -> int:
    config, root = load_config(args.config)
    load_environment(root / ".env")

    if args.command == "generate-token":
        print(secrets.token_urlsafe(36))
        print("Copy this into FTRACK_WEBHOOK_TOKEN in .env. It unlocks the dashboard/API. Do not paste it into chat or commit it.")
        return 0

    logger = setup_logging(config, root)

    if args.command == "check":
        _print_status(config, root)
        print("Configuration: valid")
        return 0

    if args.command == "status":
        _print_status(config, root)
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
            print("Run: finetrack test-email --confirm", file=sys.stderr)
            return 2
        report = _test_report(config)
        send_location_email(report, config, root, logger, is_test=True)
        print("Test email sent. It contains simulated coordinates and is clearly labelled TEST.")
        return 0

    if args.command == "send":
        report = _get_report(config, root)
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
        logging.getLogger("finetrack-mailer").exception("Unexpected failure")
        print(f"Unexpected error: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
