from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from . import __version__


_FORMAT_VERSION = 1
_BACKUP_PREFIX = "pingrelay-backup-"
_BACKUP_SUFFIX = ".tar.gz"
_MAX_ENTRIES = 10_000
_MAX_FILE_BYTES = 512 * 1024 * 1024
_MAX_TOTAL_BYTES = 1024 * 1024 * 1024
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024


class BackupError(ValueError):
    """A backup could not be created, verified, listed, or restored safely."""


def resolve_backup_directory(root: Path, settings: dict[str, Any] | None = None) -> Path:
    """Resolve a private backup directory contained within the project root."""
    project_root = Path(root).expanduser().resolve()
    options = settings if isinstance(settings, dict) else {}
    raw = options.get("directory", "backups")
    if not isinstance(raw, str) or not raw.strip():
        raise BackupError("backup.directory must be a non-empty relative path")
    relative = Path(raw.strip())
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise BackupError("backup.directory must stay inside the project root")
    if relative.parts[0] != "backups":
        raise BackupError("backup.directory must stay inside the Git-ignored backups/ directory")
    destination = (project_root / relative).resolve()
    try:
        destination.relative_to(project_root)
    except ValueError as exc:
        raise BackupError("backup.directory must stay inside the project root") from exc
    current = project_root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise BackupError("backup.directory cannot contain symbolic links")
    return destination


def _normalise_backup_directory(root: Path, requested: Path | None) -> Path:
    project_root = Path(root).expanduser().resolve()
    if requested is None:
        return resolve_backup_directory(project_root)
    candidate = Path(requested).expanduser()
    if candidate.is_symlink():
        raise BackupError("Backup directory must not be a symbolic link")
    if not candidate.is_absolute():
        candidate = project_root / candidate
    try:
        relative = candidate.absolute().relative_to(project_root)
    except ValueError as exc:
        raise BackupError("Backup directory must stay inside the project root") from exc
    if not relative.parts or relative.parts[0] != "backups":
        raise BackupError("Backup directory must stay inside the Git-ignored backups/ directory")
    current = project_root
    for part in relative.parts:
        if part in {"", ".", ".."}:
            raise BackupError("Backup directory must be a safe path inside the project root")
        current = current / part
        if current.is_symlink():
            raise BackupError("Backup directory cannot contain symbolic links")
    destination = candidate.resolve()
    try:
        destination.relative_to(project_root)
    except ValueError as exc:
        raise BackupError("Backup directory must stay inside the project root") from exc
    return destination


def _ensure_private_directory(directory: Path) -> None:
    if directory.is_symlink():
        raise BackupError("Backup directory must not be a symbolic link")
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not directory.is_dir():
            raise BackupError("Backup path exists but is not a directory")
        directory.chmod(0o700)
    except OSError as exc:
        raise BackupError(f"Cannot prepare private backup directory: {exc}") from exc


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > _MAX_FILE_BYTES:
                raise BackupError(f"File is too large to back up safely: {path.name}")
            digest.update(chunk)
    return digest.hexdigest(), size


def _collect_backup_files(
    root: Path, config_file: Path, *, allow_missing_config: bool = False
) -> list[tuple[str, Path]]:
    project_root = Path(root).resolve()
    config_path = Path(config_file).expanduser()
    if not config_path.is_absolute():
        config_path = project_root / config_path
    if config_path.is_symlink():
        raise BackupError("The configured JSON file must not be a symbolic link")
    if config_path.exists() and not config_path.is_file():
        raise BackupError("The configured JSON path is not a regular file")
    if not config_path.exists() and not allow_missing_config:
        raise BackupError("The configured JSON file is missing")
    if config_path.exists():
        try:
            config_path.resolve().relative_to(project_root)
        except ValueError as exc:
            raise BackupError("The configured JSON file must be inside the project root") from exc

    files: list[tuple[str, Path]] = []
    if config_path.is_file():
        files.append(("config/config.json", config_path.resolve()))
    env_path = project_root / ".env"
    if env_path.is_symlink():
        raise BackupError(".env must not be a symbolic link")
    if env_path.exists():
        if not env_path.is_file():
            raise BackupError(".env exists but is not a regular file")
        files.append(("config/.env", env_path))

    data_root = project_root / "data"
    if data_root.is_symlink():
        raise BackupError("The data directory must not be a symbolic link")
    if data_root.exists():
        if not data_root.is_dir():
            raise BackupError("The data path exists but is not a directory")
        def walk_error(error: OSError) -> None:
            raise BackupError(f"Cannot enumerate application data for backup: {error}")

        for current, directories, filenames in os.walk(
            data_root, topdown=True, onerror=walk_error, followlinks=False
        ):
            current_path = Path(current)
            directories[:] = sorted(
                name for name in directories
                if not (current_path / name).is_symlink()
                and (current_path / name).is_dir()
            )
            for filename in sorted(filenames):
                source = current_path / filename
                if source.is_symlink() or filename.endswith(".tmp") or not source.is_file():
                    continue
                relative = source.relative_to(project_root).as_posix()
                files.append((relative, source))

    names = [name for name, _ in files]
    if len(names) != len(set(names)):
        raise BackupError("The selected backup files contain duplicate archive paths")
    if len(files) > _MAX_ENTRIES:
        raise BackupError("Too many application data files for one backup")
    return sorted(files, key=lambda item: item[0])


def _safe_archive_name(name: str) -> bool:
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name or name.startswith("/"):
        return False
    pure = PurePosixPath(name)
    if pure.as_posix() != name or any(part in {"", ".", ".."} for part in pure.parts):
        return False
    if name in {"config/config.json", "config/.env"}:
        return True
    return name.startswith("data/") and len(pure.parts) >= 2


def _manifest_bytes(manifest: dict[str, Any]) -> bytes:
    return (json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _read_manifest(archive: tarfile.TarFile) -> tuple[dict[str, Any], dict[str, tarfile.TarInfo]]:
    try:
        members = archive.getmembers()
    except (tarfile.TarError, OSError) as exc:
        raise BackupError("Backup archive directory is corrupt") from exc
    if not members or len(members) > _MAX_ENTRIES + 1:
        raise BackupError("Backup archive has an invalid number of entries")

    by_name: dict[str, tarfile.TarInfo] = {}
    for member in members:
        if member.name in by_name:
            raise BackupError("Backup archive contains duplicate entries")
        if not member.isfile():
            raise BackupError("Backup archive contains a non-regular file entry")
        by_name[member.name] = member

    manifest_member = by_name.get("manifest.json")
    if manifest_member is None or manifest_member.size > _MAX_MANIFEST_BYTES:
        raise BackupError("Backup manifest is missing or too large")
    stream = archive.extractfile(manifest_member)
    if stream is None:
        raise BackupError("Backup manifest cannot be read")
    try:
        manifest = json.loads(stream.read(_MAX_MANIFEST_BYTES + 1).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError("Backup manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict) or manifest.get("format_version") != _FORMAT_VERSION:
        raise BackupError("Unsupported or invalid PingRelay backup format")
    purpose = manifest.get("purpose", "backup")
    if purpose not in {"backup", "pre_restore_safety"}:
        raise BackupError("Backup manifest has an unsupported purpose")
    records = manifest.get("files")
    minimum_files = 0 if purpose == "pre_restore_safety" else 1
    if not isinstance(records, list) or not minimum_files <= len(records) <= _MAX_ENTRIES:
        raise BackupError("Backup manifest has an invalid file list")

    expected: dict[str, dict[str, Any]] = {}
    total_size = 0
    for record in records:
        if not isinstance(record, dict):
            raise BackupError("Backup manifest contains an invalid file record")
        name = record.get("path")
        size = record.get("size")
        digest = record.get("sha256")
        if not _safe_archive_name(name):
            raise BackupError("Backup manifest contains an unsafe file path")
        if name in expected:
            raise BackupError("Backup manifest contains duplicate file paths")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= _MAX_FILE_BYTES:
            raise BackupError("Backup manifest contains an invalid file size")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise BackupError("Backup manifest contains an invalid SHA-256 digest")
        total_size += size
        if total_size > _MAX_TOTAL_BYTES:
            raise BackupError("Backup archive exceeds the supported total size")
        expected[name] = record

    if purpose == "backup" and "config/config.json" not in expected:
        raise BackupError("Backup does not contain config/config.json")
    if set(by_name) != {"manifest.json", *expected.keys()}:
        raise BackupError("Backup contains files that are not listed in its manifest")
    return manifest, {name: by_name[name] for name in expected}


def verify_backup(path: Path) -> dict[str, Any]:
    """Validate archive structure, the manifest, and every file checksum."""
    backup_path = Path(path).expanduser()
    if backup_path.is_symlink() or not backup_path.is_file():
        raise BackupError("Backup file does not exist or is not a regular file")
    try:
        with tarfile.open(backup_path, mode="r:gz") as archive:
            manifest, members = _read_manifest(archive)
            records_by_name = {record["path"]: record for record in manifest["files"]}
            config_bytes: bytes | None = None
            total_size = 0
            for name, member in members.items():
                record = records_by_name[name]
                if member.size != record["size"]:
                    raise BackupError("Backup member size does not match its manifest")
                stream = archive.extractfile(member)
                if stream is None:
                    raise BackupError("Backup member cannot be read")
                digest = hashlib.sha256()
                actual_size = 0
                captured = bytearray() if name == "config/config.json" else None
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    actual_size += len(chunk)
                    total_size += len(chunk)
                    if actual_size > _MAX_FILE_BYTES or total_size > _MAX_TOTAL_BYTES:
                        raise BackupError("Backup exceeds the supported size limits")
                    digest.update(chunk)
                    if captured is not None:
                        captured.extend(chunk)
                        if len(captured) > _MAX_MANIFEST_BYTES:
                            raise BackupError("Backed-up config.json is unexpectedly large")
                if actual_size != record["size"] or digest.hexdigest() != record["sha256"]:
                    raise BackupError(f"Checksum verification failed for {name}")
                if captured is not None:
                    config_bytes = bytes(captured)
            if manifest.get("purpose", "backup") == "backup":
                if config_bytes is None:
                    raise BackupError("Backup config.json is missing")
                try:
                    config_value = json.loads(config_bytes.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise BackupError("Backed-up config.json is not valid UTF-8 JSON") from exc
                if not isinstance(config_value, dict):
                    raise BackupError("Backed-up config.json must contain a JSON object")
    except BackupError:
        raise
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise BackupError(f"Backup archive could not be read: {exc}") from exc

    created_at = manifest.get("created_at")
    if not isinstance(created_at, str):
        raise BackupError("Backup creation timestamp is missing")
    try:
        parsed_created_at = datetime.fromisoformat(created_at)
    except ValueError as exc:
        raise BackupError("Backup creation timestamp is invalid") from exc
    if parsed_created_at.tzinfo is None:
        raise BackupError("Backup creation timestamp must include a time zone")

    archive_digest, archive_size = _hash_file(backup_path)
    return {
        "valid": True,
        "file": backup_path.name,
        "path": str(backup_path),
        "created_at": created_at,
        "app_version": str(manifest.get("app_version", "unknown")),
        "purpose": str(manifest.get("purpose", "backup")),
        "file_count": len(members),
        "uncompressed_bytes": sum(item["size"] for item in manifest["files"]),
        "archive_bytes": archive_size,
        "archive_sha256": archive_digest,
    }


def list_backups(directory: Path, *, verify: bool = False) -> list[dict[str, Any]]:
    """List only PingRelay-named backup archives; never follows symbolic links."""
    path = Path(directory)
    if path.is_symlink():
        raise BackupError("Backup directory must not be a symbolic link")
    if not path.exists():
        return []
    if not path.is_dir():
        raise BackupError("Backup path is not a directory")
    candidates = []
    for item in path.iterdir():
        if (
            item.name.startswith(_BACKUP_PREFIX)
            and item.name.endswith(_BACKUP_SUFFIX)
            and not item.is_symlink()
            and item.is_file()
        ):
            candidates.append(item)
    candidates.sort(key=lambda item: item.stat().st_mtime_ns, reverse=True)

    results: list[dict[str, Any]] = []
    for item in candidates:
        if verify:
            try:
                results.append(verify_backup(item))
            except BackupError as exc:
                results.append({
                    "valid": False,
                    "file": item.name,
                    "archive_bytes": item.stat().st_size,
                    "error": str(exc),
                })
        else:
            stat_result = item.stat()
            created_at = datetime.fromtimestamp(stat_result.st_mtime, timezone.utc).isoformat()
            purpose = "unknown"
            try:
                # The manifest is the first tar member. Read only that member so
                # listing several large archives does not decompress every payload.
                with tarfile.open(item, mode="r:gz") as archive:
                    manifest_member = archive.next()
                    if manifest_member is None or manifest_member.name != "manifest.json" or not manifest_member.isfile():
                        raise BackupError("Backup manifest is missing or is not the first archive member")
                    if manifest_member.size > _MAX_MANIFEST_BYTES:
                        raise BackupError("Backup manifest is too large")
                    manifest_stream = archive.extractfile(manifest_member)
                    if manifest_stream is None:
                        raise BackupError("Backup manifest cannot be read")
                    manifest = json.loads(manifest_stream.read(_MAX_MANIFEST_BYTES + 1).decode("utf-8"))
                if not isinstance(manifest, dict):
                    raise BackupError("Backup manifest is invalid")
                created_at = str(manifest.get("created_at") or created_at)
                purpose = str(manifest.get("purpose", "backup"))
            except (BackupError, OSError, tarfile.TarError, EOFError, UnicodeDecodeError, json.JSONDecodeError):
                pass
            results.append({
                "valid": None,
                "file": item.name,
                "created_at": created_at,
                "purpose": purpose,
                "archive_bytes": stat_result.st_size,
            })
    return results


def prune_backups(directory: Path, retention_count: int) -> list[str]:
    """Delete only PingRelay backup archives beyond the configured newest-N count."""
    if isinstance(retention_count, bool) or not isinstance(retention_count, int) or not 1 <= retention_count <= 30:
        raise BackupError("Backup retention count must be from 1 to 30")
    path = Path(directory)
    if path.is_symlink():
        raise BackupError("Backup directory must not be a symbolic link")
    if not path.exists():
        return []
    candidates = [
        item for item in path.iterdir()
        if item.name.startswith(_BACKUP_PREFIX)
        and item.name.endswith(_BACKUP_SUFFIX)
        and not item.is_symlink()
        and item.is_file()
    ]
    candidates.sort(key=lambda item: item.stat().st_mtime_ns, reverse=True)
    removed: list[str] = []
    for item in candidates[retention_count:]:
        try:
            item.unlink()
            removed.append(item.name)
        except OSError as exc:
            raise BackupError(f"Could not prune old backup {item.name}: {exc}") from exc
    return removed


def create_backup(
    root: Path,
    *,
    config_file: Path | None = None,
    backup_dir: Path | None = None,
    app_version: str = __version__,
    retention_count: int | None = 7,
    safety_snapshot: bool = False,
) -> dict[str, Any]:
    """Create and verify a permission-restricted, atomic compressed backup."""
    project_root = Path(root).expanduser().resolve()
    configured_file = config_file or (project_root / "config.json")
    destination = _normalise_backup_directory(project_root, backup_dir)
    _ensure_private_directory(destination)

    selected_files = _collect_backup_files(
        project_root, configured_file, allow_missing_config=safety_snapshot
    )
    records = []
    for name, source in selected_files:
        digest, size = _hash_file(source)
        records.append({"path": name, "size": size, "sha256": digest})

    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest = {
        "format_version": _FORMAT_VERSION,
        "app_version": str(app_version),
        "purpose": "pre_restore_safety" if safety_snapshot else "backup",
        "created_at": created_at,
        "files": records,
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    final_path = destination / f"{_BACKUP_PREFIX}{stamp}{_BACKUP_SUFFIX}"
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".pingrelay-backup-", suffix=".tmp",
            dir=destination, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            os.fchmod(temporary.fileno(), 0o600)
        with tarfile.open(temporary_path, mode="w:gz", compresslevel=6, format=tarfile.PAX_FORMAT) as archive:
            manifest_data = _manifest_bytes(manifest)
            info = tarfile.TarInfo("manifest.json")
            info.size = len(manifest_data)
            info.mode = 0o600
            info.mtime = int(datetime.now(timezone.utc).timestamp())
            archive.addfile(info, io.BytesIO(manifest_data))
            for name, source in selected_files:
                info = tarfile.TarInfo(name)
                info.size = source.stat().st_size
                info.mode = 0o600
                info.mtime = int(source.stat().st_mtime)
                with source.open("rb") as stream:
                    archive.addfile(info, stream)
        os.chmod(temporary_path, 0o600)
        verify_backup(temporary_path)
        os.replace(temporary_path, final_path)
        temporary_path = None
        final_path.chmod(0o600)
    except (OSError, tarfile.TarError) as exc:
        raise BackupError(f"Could not create backup: {exc}") from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass

    verified = verify_backup(final_path)
    removed = (
        prune_backups(destination, retention_count)
        if retention_count is not None and not safety_snapshot else []
    )
    return {**verified, "pruned": removed}


def _safe_restore_target(root: Path, config_file: Path, name: str) -> Path:
    project_root = Path(root).resolve()
    if name == "config/config.json":
        target = Path(config_file).expanduser()
        if not target.is_absolute():
            target = project_root / target
        if target.is_symlink():
            raise BackupError("Refusing to overwrite a symbolic-link config file")
        target = target.absolute()
    elif name == "config/.env":
        target = project_root / ".env"
    else:
        if not _safe_archive_name(name) or not name.startswith("data/"):
            raise BackupError("Refusing an unsafe restore target")
        target = project_root.joinpath(*PurePosixPath(name).parts)

    try:
        relative = target.relative_to(project_root)
    except ValueError as exc:
        raise BackupError("Restore target escapes the project root") from exc
    current = project_root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise BackupError("Refusing to restore through a symbolic link")
    return target


def _atomic_restore_file(source: Any, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.parent.is_symlink() or target.is_symlink():
        raise BackupError("Refusing to restore through a symbolic link")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".pingrelay-restore-", suffix=".tmp",
            dir=target.parent, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                temporary.write(chunk)
            temporary.flush()
            os.fsync(temporary.fileno())
            os.fchmod(temporary.fileno(), 0o600)
        os.replace(temporary_path, target)
        temporary_path = None
        target.chmod(0o600)
    except OSError as exc:
        raise BackupError(f"Could not restore {target.name}: {exc}") from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def restore_backup(
    backup_file: Path,
    root: Path,
    *,
    config_file: Path | None = None,
    backup_dir: Path | None = None,
    app_version: str = __version__,
    retention_count: int = 7,
) -> dict[str, Any]:
    """Verify first, make a pre-restore snapshot, then atomically replace each file."""
    project_root = Path(root).expanduser().resolve()
    configured_file = config_file or (project_root / "config.json")
    requested_backup = Path(backup_file).expanduser()
    if requested_backup.is_symlink():
        raise BackupError("Backup archive must not be a symbolic link")
    backup_path = requested_backup.resolve()
    verified = verify_backup(backup_path)
    destination = _normalise_backup_directory(project_root, backup_dir)
    safety = create_backup(
        project_root,
        config_file=configured_file,
        backup_dir=destination,
        app_version=app_version,
        retention_count=None,
        safety_snapshot=True,
    )

    # Verify again after the safety snapshot, preventing restore from an archive
    # that was replaced between the initial validation and the write phase.
    second_check = verify_backup(backup_path)
    if second_check["archive_sha256"] != verified["archive_sha256"]:
        raise BackupError("Backup file changed during restore preparation; no files were restored")

    restored = 0
    try:
        with tarfile.open(backup_path, mode="r:gz") as archive:
            manifest, members = _read_manifest(archive)
            for name, member in members.items():
                target = _safe_restore_target(project_root, configured_file, name)
                stream = archive.extractfile(member)
                if stream is None:
                    raise BackupError(f"Could not read backup member {name}")
                with stream:
                    _atomic_restore_file(stream, target)
                restored += 1
    except BackupError as exc:
        raise BackupError(
            f"Restore stopped after {restored} file(s). A pre-restore safety backup is available at "
            f"{safety['path']}. Details: {exc}"
        ) from exc
    except (OSError, tarfile.TarError) as exc:
        raise BackupError(
            f"Restore stopped after {restored} file(s). A pre-restore safety backup is available at "
            f"{safety['path']}. Details: {exc}"
        ) from exc

    removed = prune_backups(destination, retention_count)
    return {
        "restored_files": restored,
        "source_backup": backup_path.name,
        "safety_backup": safety["path"],
        "removed_existing_files": False,
        "pruned": removed,
    }
