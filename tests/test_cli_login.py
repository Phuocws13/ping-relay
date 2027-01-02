from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ping_relay.cli import _setup_login


class PasswordOnlySetupTests(unittest.TestCase):
    def test_setup_login_saves_hash_and_removes_legacy_username(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / ".env"
            env_path.write_text("PINGRELAY_USERNAME=old-admin\nPINGRELAY_API_TOKEN=keep-this-value\n", encoding="utf-8")
            with patch("ping_relay.cli.getpass", side_effect=["a-strong-dashboard-password", "a-strong-dashboard-password"]):
                self.assertEqual(_setup_login(root), 0)
            saved = env_path.read_text(encoding="utf-8")
            self.assertNotIn("PINGRELAY_USERNAME", saved)
            self.assertIn("PINGRELAY_API_TOKEN=keep-this-value", saved)
            self.assertIn("PINGRELAY_PASSWORD_HASH=", saved)
            self.assertNotIn("a-strong-dashboard-password", saved)
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)

    def test_setup_login_temporary_file_uses_unique_private_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seen = []
            original_mkstemp = __import__("tempfile").mkstemp

            def capture_mkstemp(*args, **kwargs):
                result = original_mkstemp(*args, **kwargs)
                seen.append((result, Path(result[1]), Path(result[1]).stat().st_mode & 0o777))
                return result

            with patch("ping_relay.cli.tempfile.mkstemp", side_effect=capture_mkstemp):
                with patch("ping_relay.cli.getpass", side_effect=[
                    "a-strong-dashboard-password", "a-strong-dashboard-password"
                ]):
                    self.assertEqual(_setup_login(root), 0)

            self.assertEqual(len(seen), 1)
            self.assertTrue(seen[0][1].name.startswith(".env-"))
            self.assertTrue(seen[0][1].name.endswith(".tmp"))
            self.assertEqual(seen[0][2], 0o600)
            self.assertEqual((root / ".env").stat().st_mode & 0o777, 0o600)

    def test_setup_login_does_not_follow_predictable_temp_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "outside-target"
            target.write_text("leave this file untouched", encoding="utf-8")
            (root / ".env.tmp").symlink_to(target)
            with patch("ping_relay.cli.getpass", side_effect=[
                "a-strong-dashboard-password", "a-strong-dashboard-password"
            ]):
                self.assertEqual(_setup_login(root), 0)
            self.assertEqual(target.read_text(encoding="utf-8"), "leave this file untouched")
            self.assertTrue((root / ".env.tmp").is_symlink())
            self.assertFalse((root / ".env").is_symlink())
            self.assertIn("PINGRELAY_PASSWORD_HASH=", (root / ".env").read_text(encoding="utf-8"))

    def test_setup_login_refuses_symlink_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "real-env"
            original = "PINGRELAY_API_TOKEN=keep-this-value\\n"
            target.write_text(original, encoding="utf-8")
            (root / ".env").symlink_to(target)
            with patch("ping_relay.cli.getpass", side_effect=[
                "a-strong-dashboard-password", "a-strong-dashboard-password"
            ]):
                self.assertEqual(_setup_login(root), 1)
            self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_setup_login_does_not_change_env_when_confirmation_differs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / ".env"
            original = "PINGRELAY_API_TOKEN=keep-this-value\n"
            env_path.write_text(original, encoding="utf-8")
            with patch("ping_relay.cli.getpass", side_effect=["a-strong-dashboard-password", "different-password-value"]):
                self.assertEqual(_setup_login(root), 2)
            self.assertEqual(env_path.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
