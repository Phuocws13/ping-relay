from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .backups import BackupError, verify_backup


_AGE_TIMEOUT_SECONDS = 1800


def _age_executable() -> str:
    executable = shutil.which("age")
    if not executable:
        raise BackupError(
            "The optional 'age' command is not installed. Install age with your operating "
            "system's package manager to use encrypted backup commands; normal backups are unaffected."
        )
    return executable


def _regular_file(path: Path, description: str) -> Path:
    candidate = Path(path).expanduser()
    if candidate.is_symlink() or not candidate.is_file():
        raise BackupError(f"{description} must be an existing regular file, not a symbolic link")
    return candidate.resolve()


def _new_output_path(path: Path, source: Path) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.name or candidate.name in {".", ".."}:
        raise BackupError("Output path must name a file")
    try:
        parent = candidate.parent.resolve(strict=True)
    except OSError as exc:
        raise BackupError("Output directory does not exist or cannot be accessed") from exc
    if not parent.is_dir():
        raise BackupError("Output parent path is not a directory")
    target = parent / candidate.name
    if target.is_symlink() or target.exists():
        raise BackupError("Output file already exists; choose a new filename to avoid overwriting it")
    if target == source:
        raise BackupError("Input and output paths must be different")
    return target


def _run_age(command: list[str]) -> None:
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
            timeout=_AGE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise BackupError("The age operation exceeded the 30-minute safety limit") from exc
    except OSError as exc:
        raise BackupError("Could not execute the optional age command") from exc
    if result.returncode != 0:
        action = "decryption" if "--decrypt" in command else "encryption"
        raise BackupError(
            f"age {action} failed (exit code {result.returncode}). Check the recipient or "
            "private identity and try again; no output was published."
        )


def _publish_without_overwrite(temporary: Path, target: Path) -> None:
    """Publish a completed file without replacing an existing destination."""
    if target.exists() or target.is_symlink():
        raise BackupError("Output file appeared during processing; refusing to overwrite it")
    try:
        os.link(temporary, target)
        target.chmod(0o600)
        return
    except FileExistsError as exc:
        raise BackupError("Output file already exists; refusing to overwrite it") from exc
    except OSError:
        # Some external filesystems do not support hard links. Fall back to an
        # exclusive create; the bytes being copied are already age-encrypted or
        # are a verified archive, and a partial file is removed on any failure.
        descriptor = None
        try:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as destination:
                descriptor = None
                with temporary.open("rb") as source:
                    shutil.copyfileobj(source, destination, length=1024 * 1024)
                destination.flush()
                os.fsync(destination.fileno())
            target.chmod(0o600)
        except FileExistsError as exc:
            raise BackupError("Output file already exists; refusing to overwrite it") from exc
        except OSError as exc:
            raise BackupError(f"Could not publish the output file safely: {exc}") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if target.exists() and target.stat().st_size == 0:
                target.unlink(missing_ok=True)


def _temporary_output(parent: Path):
    temporary_directory = tempfile.TemporaryDirectory(
        prefix=".pingrelay-age-", dir=str(parent)
    )
    directory = Path(temporary_directory.name)
    directory.chmod(0o700)
    return temporary_directory, directory / "payload"


def encrypt_backup(source_path: Path, recipient: str, output_path: Path) -> dict[str, Any]:
    """Encrypt a verified PingRelay backup to an age recipient.

    The public recipient is passed to the age CLI. No private identity, password,
    account session, or network service is accessed by this function.
    """
    source = _regular_file(source_path, "Source backup")
    verified = verify_backup(source)
    recipient_value = str(recipient).strip()
    if not recipient_value.startswith("age1") or any(char.isspace() for char in recipient_value):
        raise BackupError("Recipient must be a single age X25519 public key beginning with 'age1'")
    target = _new_output_path(output_path, source)
    executable = _age_executable()

    temporary_directory, temporary_output = _temporary_output(target.parent)
    try:
        command = [
            executable, "--encrypt", "--recipient", recipient_value,
            "--output", str(temporary_output), str(source),
        ]
        _run_age(command)
        if temporary_output.is_symlink() or not temporary_output.is_file() or temporary_output.stat().st_size <= 0:
            raise BackupError("age reported success but did not produce a valid encrypted output file")
        temporary_output.chmod(0o600)
        _publish_without_overwrite(temporary_output, target)
        return {
            "path": str(target),
            "file": target.name,
            "encrypted": True,
            "archive_bytes": target.stat().st_size,
            "source_file": source.name,
            "source_created_at": verified["created_at"],
            "source_archive_sha256": verified["archive_sha256"],
        }
    finally:
        temporary_directory.cleanup()


def decrypt_backup(
    encrypted_path: Path, identity_path: Path, output_path: Path
) -> dict[str, Any]:
    """Decrypt an age file and verify its PingRelay backup before publishing it."""
    encrypted = _regular_file(encrypted_path, "Encrypted backup")
    identity = _regular_file(identity_path, "Private age identity")
    if os.name == "posix" and stat.S_IMODE(identity.stat().st_mode) & 0o077:
        raise BackupError(
            "Private age identity permissions are too broad; restrict the identity file with chmod 600"
        )
    target = _new_output_path(output_path, encrypted)
    executable = _age_executable()

    temporary_directory, temporary_output = _temporary_output(target.parent)
    try:
        command = [
            executable, "--decrypt", "--identity", str(identity),
            "--output", str(temporary_output), str(encrypted),
        ]
        _run_age(command)
        if temporary_output.is_symlink() or not temporary_output.is_file() or temporary_output.stat().st_size <= 0:
            raise BackupError("age reported success but did not produce a decrypted backup")
        temporary_output.chmod(0o600)
        verified = verify_backup(temporary_output)
        _publish_without_overwrite(temporary_output, target)
        return {
            **verified,
            "path": str(target),
            "file": target.name,
            "encrypted_source": encrypted.name,
            "valid": True,
        }
    finally:
        temporary_directory.cleanup()
