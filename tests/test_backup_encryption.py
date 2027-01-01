from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ping_relay.backup_encryption import decrypt_backup, encrypt_backup
from ping_relay.backups import BackupError, create_backup, verify_backup
from ping_relay.cli import _parser, _run


class BackupEncryptionTests(unittest.TestCase):
    def _backup(self, root: Path) -> Path:
        (root / "data").mkdir()
        (root / "config.json").write_text(
            '{"device":{"name":"Test"},"location":{"provider":"json_file"}}\n',
            encoding="utf-8",
        )
        (root / ".env").write_text("SMTP_PASSWORD=example-only\n", encoding="utf-8")
        return Path(create_backup(root)["path"])

    def _fake_age_copy(self, command, **kwargs):
        output = Path(command[command.index("--output") + 1])
        source = Path(command[-1])
        shutil.copyfile(source, output)
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    def test_encrypt_verifies_source_and_publishes_private_non_overwriting_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backup = self._backup(root)
            output_dir = root / "off-device"
            output_dir.mkdir()
            output = output_dir / "backup.tar.gz.age"
            with patch("ping_relay.backup_encryption.shutil.which", return_value="/usr/bin/age"), \
                 patch("ping_relay.backup_encryption.subprocess.run", side_effect=self._fake_age_copy) as run:
                result = encrypt_backup(backup, "age1abcdefghijklmnopqrstuvwxyz234567", output)

            self.assertTrue(result["encrypted"])
            self.assertEqual(result["path"], str(output))
            self.assertTrue(output.is_file())
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            command = run.call_args.args[0]
            self.assertIn("--encrypt", command)
            self.assertIn("--recipient", command)
            self.assertIn("age1abcdefghijklmnopqrstuvwxyz234567", command)
            self.assertNotIn("--identity", command)

    def test_encrypt_refuses_an_unverified_source_before_running_age(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "corrupt.tar.gz"
            source.write_bytes(b"not a PingRelay backup")
            output = root / "backup.tar.gz.age"
            with patch("ping_relay.backup_encryption.shutil.which", return_value="/usr/bin/age"), \
                 patch("ping_relay.backup_encryption.subprocess.run") as run:
                with self.assertRaises(BackupError):
                    encrypt_backup(source, "age1abcdefghijklmnopqrstuvwxyz234567", output)
            run.assert_not_called()
            self.assertFalse(output.exists())

    def test_encrypt_requires_age_and_rejects_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backup = self._backup(root)
            output = root / "backup.age"
            with patch("ping_relay.backup_encryption.shutil.which", return_value=None):
                with self.assertRaisesRegex(BackupError, "age.*not installed"):
                    encrypt_backup(backup, "age1abcdefghijklmnopqrstuvwxyz234567", output)
            with patch("ping_relay.backup_encryption.shutil.which", return_value="/usr/bin/age"):
                output.write_text("keep this file", encoding="utf-8")
                with self.assertRaisesRegex(BackupError, "already exists"):
                    encrypt_backup(backup, "age1abcdefghijklmnopqrstuvwxyz234567", output)
            self.assertEqual(output.read_text(encoding="utf-8"), "keep this file")

    def test_encrypt_failure_does_not_publish_partial_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backup = self._backup(root)
            output = root / "backup.age"
            def failed(command, **kwargs):
                Path(command[command.index("--output") + 1]).write_bytes(b"partial")
                return subprocess.CompletedProcess(command, 1, stdout=b"", stderr=b"failed")
            with patch("ping_relay.backup_encryption.shutil.which", return_value="/usr/bin/age"), \
                 patch("ping_relay.backup_encryption.subprocess.run", side_effect=failed):
                with self.assertRaisesRegex(BackupError, "encryption failed"):
                    encrypt_backup(backup, "age1abcdefghijklmnopqrstuvwxyz234567", output)
            self.assertFalse(output.exists())

    def test_decrypt_uses_private_identity_and_verifies_before_publish(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backup = self._backup(root)
            encrypted = root / "backup.tar.gz.age"
            encrypted.write_bytes(b"opaque encrypted payload")
            identity = root / "identity.txt"
            identity.write_text("AGE-SECRET-KEY-1EXAMPLE\n", encoding="utf-8")
            identity.chmod(0o600)
            output = root / "recovered.tar.gz"
            def fake_decrypt(command, **kwargs):
                recovered = Path(command[command.index("--output") + 1])
                shutil.copyfile(backup, recovered)
                return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

            with patch("ping_relay.backup_encryption.shutil.which", return_value="/usr/bin/age"), \
                 patch("ping_relay.backup_encryption.subprocess.run", side_effect=fake_decrypt) as run:
                result = decrypt_backup(encrypted, identity, output)

            self.assertTrue(result["valid"])
            self.assertTrue(verify_backup(output)["valid"])
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            command = run.call_args.args[0]
            self.assertIn("--decrypt", command)
            self.assertIn("--identity", command)
            self.assertIn(str(identity), command)
            self.assertNotIn("AGE-SECRET-KEY-1EXAMPLE", command)

    def test_decrypt_rejects_world_readable_private_identity(self):
        if os.name != "posix":
            self.skipTest("POSIX file permissions are not available")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            encrypted = root / "backup.age"
            encrypted.write_bytes(b"ciphertext")
            identity = root / "identity.txt"
            identity.write_text("private identity", encoding="utf-8")
            identity.chmod(0o644)
            output = root / "recovered.tar.gz"
            with patch("ping_relay.backup_encryption.shutil.which", return_value="/usr/bin/age"), \
                 patch("ping_relay.backup_encryption.subprocess.run") as run:
                with self.assertRaisesRegex(BackupError, "chmod 600"):
                    decrypt_backup(encrypted, identity, output)
            run.assert_not_called()

    def test_decrypt_does_not_publish_unverified_plaintext(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            encrypted = root / "backup.age"
            encrypted.write_bytes(b"ciphertext")
            identity = root / "identity.txt"
            identity.write_text("private", encoding="utf-8")
            identity.chmod(0o600)
            output = root / "recovered.tar.gz"
            def write_invalid(command, **kwargs):
                Path(command[command.index("--output") + 1]).write_bytes(b"invalid plaintext")
                return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
            with patch("ping_relay.backup_encryption.shutil.which", return_value="/usr/bin/age"), \
                 patch("ping_relay.backup_encryption.subprocess.run", side_effect=write_invalid):
                with self.assertRaises(BackupError):
                    decrypt_backup(encrypted, identity, output)
            self.assertFalse(output.exists())

    def test_cli_backup_encrypt_runs_without_loading_config_or_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            backup = root / "backup.tar.gz"
            backup.write_bytes(b"input")
            output = root / "backup.age"
            args = _parser().parse_args([
                "backup-encrypt", "--file", str(backup),
                "--recipient", "age1abcdefghijklmnopqrstuvwxyz234567",
                "--output", str(output),
            ])
            fake_context = (root, root / "config.json", {}, root / "backups", 7)
            result_data = {"path": str(output), "archive_bytes": 50}
            from unittest.mock import ANY
            with patch("ping_relay.cli._backup_recovery_context", return_value=fake_context), \
                 patch("ping_relay.cli._backup_file_argument", return_value=backup), \
                 patch("ping_relay.cli.resolve_project_path", side_effect=lambda root, value: Path(value)), \
                 patch("ping_relay.cli.encrypt_backup", return_value=result_data), \
                 patch("ping_relay.cli.load_config", side_effect=AssertionError("config should not load")), \
                 patch("ping_relay.cli.load_environment", side_effect=AssertionError(".env should not load")):
                result = _run(args)
            self.assertEqual(result, 0)

    def test_cli_parser_exposes_decrypt_command(self):
        args = _parser().parse_args([
            "backup-decrypt", "--file", "backup.age",
            "--identity", "identity.txt", "--output", "recovered.tar.gz",
        ])
        self.assertEqual(args.command, "backup-decrypt")
        self.assertEqual(args.identity, Path("identity.txt"))


if __name__ == "__main__":
    unittest.main()
