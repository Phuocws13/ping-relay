from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import sys
import tempfile
from getpass import getpass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__
from .backups import BackupError, create_backup, list_backups, resolve_backup_directory, restore_backup, verify_backup
from .backup_encryption import decrypt_backup, encrypt_backup
from .config import ConfigError, PROJECT_ROOT, load_config, load_environment, resolve_project_path
from .email_service import build_message, send_location_email, send_message
from .location import get_provider
from .logging_setup import setup_logging
from .models import LocationError, LocationReport
from .dashboard import hash_dashboard_password, run_dashboard
from .providers.json_file import JsonFileProvider, write_location_file
from .trackers import ensure_tracker_storage_safe, get_tracker, list_trackers, tracker_config


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ping-relay",
        description="Private Ping-relay location dashboard and notification service. The live Find My provider is a separate integration step.",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json (default: project config.json)")
    parser.add_argument("--version", action="version", version=f"Ping-relay {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("check", help="Validate configuration and show readiness")
    preview = commands.add_parser("preview", help="Render a local email preview without sending")
    preview.add_argument("--test-data", action="store_true", help="Use clearly labelled simulated coordinates")
    preview.add_argument("--output", type=Path, default=Path("output/preview.html"), help="HTML preview output path")

    test_email = commands.add_parser("test-email", help="Send a clearly labelled test email using simulated data")
    test_email.add_argument("--confirm", action="store_true", help="Required confirmation that the message uses fake coordinates")

    send = commands.add_parser("send", help="Retrieve a tracker report and send an email")
    send.add_argument("--tracker", help="Tracker ID (required when multiple trackers are configured)")
    send.add_argument("--force-stale", action="store_true", help="Override stale-location blocking; use only after reviewing the age")

    commands.add_parser("status", help="Show non-sensitive service readiness")
    commands.add_parser("findmy-check", help="Check local Find My library readiness without signing in or contacting Apple")
    commands.add_parser("generate-token", help="Generate a random private dashboard/API bearer token")
    commands.add_parser("setup-login", help="Set the dashboard password hash in .env")
    commands.add_parser("backup", help="Create and verify a protected backup of config and application data")
    commands.add_parser("backup-list", help="List available protected Ping-relay backups")
    backup_verify = commands.add_parser("backup-verify", help="Verify a backup archive and every file checksum")
    backup_verify.add_argument("--file", type=Path, required=True, help="Backup archive path or filename")
    backup_restore = commands.add_parser("backup-restore", help="Restore config and data from a verified backup")
    backup_restore.add_argument("--file", type=Path, required=True, help="Backup archive path or filename")
    backup_restore.add_argument("--confirm", action="store_true", help="Confirm service is stopped and files may be replaced")

    backup_encrypt = commands.add_parser("backup-encrypt", help="Encrypt a verified backup to an age public recipient")
    backup_encrypt.add_argument("--file", type=Path, required=True, help="Verified .tar.gz backup archive")
    backup_encrypt.add_argument("--recipient", required=True, help="age X25519 public recipient (age1...)")
    backup_encrypt.add_argument("--output", type=Path, required=True, help="New output path, e.g. /mnt/backup/pingrelay.tar.gz.age")

    backup_decrypt = commands.add_parser("backup-decrypt", help="Decrypt an age backup and verify its Ping-relay manifest")
    backup_decrypt.add_argument("--file", type=Path, required=True, help="Encrypted .age archive")
    backup_decrypt.add_argument("--identity", type=Path, required=True, help="Private age identity file (kept private)")
    backup_decrypt.add_argument("--output", type=Path, required=True, help="New output path for the verified .tar.gz archive")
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


def _get_report(config: dict, root: Path, tracker_id: str | None = None) -> LocationReport:
    selected = get_tracker(config, tracker_id)
    ensure_tracker_storage_safe(root, config, selected["id"])
    scoped = tracker_config(config, selected["id"])
    provider = get_provider(scoped, root)
    return provider.get_location()


def _backup_file_argument(root: Path, value: Path, settings: dict | None = None) -> Path:
    candidate = value.expanduser()
    if candidate.is_absolute():
        return candidate
    resolved = resolve_project_path(root, str(candidate))
    if resolved.exists():
        return resolved
    return resolve_backup_directory(root, settings) / candidate


def _backup_recovery_context(
    args: argparse.Namespace,
) -> tuple[Path, Path, dict, Path, int]:
    """Resolve recovery paths even when the active JSON config is damaged."""
    config_file = args.config.expanduser().resolve() if args.config else (PROJECT_ROOT / "config.json")
    root = config_file.parent.resolve()
    backup_settings: dict = {}
    try:
        raw_config = json.loads(config_file.read_text(encoding="utf-8"))
        if isinstance(raw_config, dict) and isinstance(raw_config.get("backup", {}), dict):
            backup_settings = raw_config.get("backup", {})
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        # A damaged or missing config is exactly when recovery may be needed.
        backup_settings = {}

    try:
        backup_directory = resolve_backup_directory(root, backup_settings)
    except BackupError:
        backup_settings = {}
        backup_directory = resolve_backup_directory(root)

    retention_count = backup_settings.get("retention_count", 7)
    if isinstance(retention_count, bool) or not isinstance(retention_count, int) or not 1 <= retention_count <= 30:
        retention_count = 7
    return root, config_file, backup_settings, backup_directory, retention_count


def _run_backup_list(args: argparse.Namespace) -> int:
    root, _config_file, settings, directory, _retention = _backup_recovery_context(args)
    backups = list_backups(directory)
    if not backups:
        print("No Ping-relay backups found.")
        return 0
    print("Ping-relay backups (newest first):")
    for item in backups:
        purpose = item.get("purpose", "backup")
        print(f"- {item['file']} | {item['created_at']} | {item['archive_bytes']} bytes | {purpose}")
    return 0


def _run_backup_verify(args: argparse.Namespace) -> int:
    root, _config_file, settings, _directory, _retention = _backup_recovery_context(args)
    result = verify_backup(_backup_file_argument(root, args.file, settings))
    _print_backup_summary(result)
    return 0


def _run_backup_restore(args: argparse.Namespace) -> int:
    """Restore without depending on the current config being loadable."""
    if not args.confirm:
        print(
            "Refusing to restore without --confirm. Stop ping-relay.service first, then rerun with --confirm.",
            file=sys.stderr,
        )
        return 2

    root, config_file, settings, directory, retention = _backup_recovery_context(args)
    source = _backup_file_argument(root, args.file, settings)
    result = restore_backup(
        source,
        root,
        config_file=config_file,
        backup_dir=directory,
        app_version=__version__,
        retention_count=retention,
    )
    print(f"Restored {result['restored_files']} file(s) from {result['source_backup']}.")
    print(f"Pre-restore safety backup: {result['safety_backup']}")
    print("Existing files not present in the selected backup were left untouched.")
    if result.get("pruned"):
        print(f"Old backups removed by retention: {len(result['pruned'])}")
    print("Review the restored config and .env, then start ping-relay.service manually.")
    return 0

def _print_backup_summary(result: dict) -> None:
    print(f"Backup: {result['path']}")
    print(f"Created: {result['created_at']}")
    print(f"Files: {result['file_count']}")
    if result.get("purpose") == "pre_restore_safety":
        print("Snapshot type: pre-restore safety copy")
    print(f"Archive size: {result['archive_bytes']} bytes")
    print("Verification: passed (manifest and SHA-256 checksums)")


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
    print(f"Ping-relay {__version__}")
    print(f"Location provider: {provider_state}")
    for tracker in list_trackers(config, include_disabled=True):
        state = "enabled" if tracker["enabled"] else "disabled"
        print("Tracker {}: {} ({}; {})".format(tracker["id"], tracker["name"], state, tracker["provider"]))
    sender = str(config['email'].get('sender', '')).lower()
    recipients = [str(item).lower() for item in config['email'].get('recipients', [])]
    placeholders = (not sender or sender.endswith('@example.com') or sender.startswith('your-')
                    or any(item.endswith('@example.com') or item.startswith('your-') for item in recipients))
    print(f"Email addresses: {'PLACEHOLDERS — edit config.json' if placeholders else 'configured'}")
    print(f"Recipients configured: {len(recipients)}")
    print(f"SMTP password loaded: {'yes' if _smtp_ready() else 'no'}")
    print(f"Private dashboard/API enabled: {'yes' if webhook.get('enabled') else 'no'}")
    print(f"Dashboard/API token loaded: {'yes' if len((os.getenv('PINGRELAY_API_TOKEN', '') or os.getenv('FTRACK_WEBHOOK_TOKEN', '')).strip()) >= 32 else 'no'}")
    print(f"Dashboard password hash configured: {'yes' if os.getenv('PINGRELAY_PASSWORD_HASH', '').strip() else 'no'}")
    history_state = config.get("dashboard", {}).get("history_enabled", False)
    backup = config.get("backup", {})
    print(f"Location history: {'enabled' if history_state else 'disabled'}")
    print(f"Automatic backups: {'enabled' if backup.get('enabled', True) else 'disabled'} (every {backup.get('interval_hours', 24)}h; keep {backup.get('retention_count', 7)})")


def _setup_login(root: Path) -> int:
    print("Set the password used by the Ping-relay web dashboard.")
    password = getpass("New dashboard password (minimum 12 characters): ")
    if len(password) < 12 or len(password) > 1024:
        print("Password must contain 12–1024 characters.", file=sys.stderr)
        return 2
    confirmation = getpass("Confirm dashboard password: ")
    if not secrets.compare_digest(password.encode("utf-8"), confirmation.encode("utf-8")):
        print("Passwords did not match; no changes were made.", file=sys.stderr)
        return 2

    env_path = root / ".env"
    if env_path.is_symlink() or (env_path.exists() and not env_path.is_file()):
        print("Refusing to update .env because it is not a regular file.", file=sys.stderr)
        return 1
    try:
        existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    except OSError as exc:
        print(f"Cannot read .env: {exc}", file=sys.stderr)
        return 1
    values = {"PINGRELAY_PASSWORD_HASH": hash_dashboard_password(password)}
    output: list[str] = []
    written: set[str] = set()
    for line in existing:
        candidate = line.strip()
        if candidate.startswith("export "):
            candidate = candidate[7:].strip()
        key = candidate.split("=", 1)[0].strip() if "=" in candidate and not candidate.startswith("#") else ""
        if key == "PINGRELAY_USERNAME":
            continue
        if key in values:
            if key not in written:
                output.append(f"{key}={values[key]}")
                written.add(key)
        else:
            output.append(line)
    for key, value in values.items():
        if key not in written:
            output.append(f"{key}={value}")
    temporary: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=root)
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write("\n".join(output).rstrip() + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o600)
        os.replace(temporary, env_path)
        temporary = None
    except OSError as exc:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"Could not safely update .env: {exc}", file=sys.stderr)
        return 1
    print("Dashboard password saved. The password itself was not written to disk.")
    print("Restart ping-relay.service to load the new password.")
    return 0


def _run(args: argparse.Namespace) -> int:
    if args.command == "findmy-check":
        from .findmy_readiness import get_findmy_readiness

        readiness = get_findmy_readiness()
        print("Ping-relay Find My readiness")
        print(f"Optional library: {readiness['package_version']}")
        print(f"Readiness: {str(readiness['state']).replace('_', ' ')}")
        print(f"Details: {readiness['message']}")
        print("Apple sign-in: not attempted")
        print("Network requests: none")
        print("Account/session files: not inspected")
        print("Accessory key material: not inspected")
        print("Live Find My adapter: not implemented; active provider unchanged")
        return 0

    if args.command == "backup-list":
        return _run_backup_list(args)
    if args.command == "backup-verify":
        return _run_backup_verify(args)
    if args.command == "backup-restore":
        return _run_backup_restore(args)
    if args.command == "backup-encrypt":
        root, _config_file, settings, _directory, _retention = _backup_recovery_context(args)
        source = _backup_file_argument(root, args.file, settings)
        output = resolve_project_path(root, str(args.output))
        result = encrypt_backup(source, args.recipient, output)
        print(f"Encrypted backup: {result['path']}")
        print(f"Encrypted size: {result['archive_bytes']} bytes")
        print("Source archive: verified before encryption")
        print("Encryption: age completed successfully")
        print("Private identity: not used on this device")
        print("Copy this encrypted file to storage separate from the Raspberry Pi.")
        return 0
    if args.command == "backup-decrypt":
        root, _config_file, _settings, directory, _retention = _backup_recovery_context(args)
        source = _backup_file_argument(root, args.file, {})
        identity = resolve_project_path(root, str(args.identity))
        output = resolve_project_path(root, str(args.output))
        result = decrypt_backup(source, identity, output)
        print(f"Verified backup: {result['path']}")
        print(f"Created: {result['created_at']}")
        print(f"Files: {result['file_count']}")
        print(f"Archive size: {result['archive_bytes']} bytes")
        print("Verification: passed (manifest and SHA-256 checksums)")
        return 0

    config, root = load_config(args.config)
    load_environment(root / ".env")

    if args.command == "generate-token":
        print(secrets.token_urlsafe(36))
        print("Copy this into PINGRELAY_API_TOKEN in .env. FTRACK_WEBHOOK_TOKEN remains accepted as a legacy fallback. Keep it secret and never commit it.")
        return 0

    if args.command == "setup-login":
        return _setup_login(root)

    backup_settings = config.get("backup", {})
    backup_directory = resolve_backup_directory(root, backup_settings)
    config_file = args.config.expanduser().resolve() if args.config else (root / "config.json")

    if args.command == "backup":
        result = create_backup(
            root,
            config_file=config_file,
            backup_dir=backup_directory,
            app_version=__version__,
            retention_count=int(backup_settings.get("retention_count", 7)),
        )
        _print_backup_summary(result)
        if result.get("pruned"):
            print(f"Old backups removed by retention: {len(result['pruned'])}")
        return 0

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
        try:
            selected = get_tracker(config, args.tracker)
        except ValueError as exc:
            raise LocationError(str(exc)) from exc
        if args.tracker is None and len(list_trackers(config, include_disabled=False)) > 1:
            raise LocationError("Multiple trackers are configured. Specify one with --tracker TRACKER_ID.")
        scoped_config = tracker_config(config, selected["id"])
        report = _get_report(config, root, selected["id"])
        if report.is_test:
            raise LocationError("Refusing to email a simulated TEST report as a real tracker location.")
        send_location_email(report, scoped_config, root, logger, force_stale=args.force_stale)
        print("Location email sent successfully for {}.".format(selected["name"]))
        return 0

    if args.command == "serve":
        run_dashboard(config, root, logger, config_file=config_file)
        return 0

    raise RuntimeError("Unknown command")


def main() -> int:
    args = _parser().parse_args()
    try:
        return _run(args)
    except (BackupError, ConfigError, ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        logging.getLogger("ping-relay").exception("Unexpected failure")
        print(f"Unexpected error: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
