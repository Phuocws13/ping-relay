from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from ping_relay.cli import _normalize_command, _parser, main


class CliCommandStructureTests(unittest.TestCase):
    def parse(self, *tokens: str):
        return _normalize_command(_parser().parse_args(list(tokens)))

    def test_root_help_lists_grouped_commands(self):
        output = _parser().format_help()
        for command in ("status", "version", "location", "email", "auth", "backup", "findmy", "serve"):
            self.assertIn(command, output)
        self.assertIn("Legacy command forms", output)

    def test_running_without_arguments_displays_help_successfully(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["ping-relay"]), contextlib.redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertIn("Commands:", output.getvalue())
        self.assertIn("location", output.getvalue())

    def test_help_command_resolves_nested_command(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["ping-relay", "help", "backup", "restore"]):
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(), 0)
        self.assertIn("--confirm", output.getvalue())
        self.assertIn("--file", output.getvalue())

    def test_help_command_rejects_unknown_command(self):
        output = io.StringIO()
        errors = io.StringIO()
        with patch.object(sys, "argv", ["ping-relay", "help", "not-a-command"]):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                self.assertEqual(main(), 2)
        self.assertIn("Unknown command", errors.getvalue())

    def test_location_group_and_short_alias(self):
        parsed = self.parse("location", "validate", "--file", "sample.json")
        self.assertEqual(parsed.command, "validate-location")
        self.assertEqual(parsed.file, Path("sample.json"))

        parsed = self.parse("loc", "simulate", "--latitude", "10.5", "--longitude", "106.7")
        self.assertEqual(parsed.command, "simulate-location")
        self.assertEqual(parsed.latitude, 10.5)
        self.assertEqual(parsed.longitude, 106.7)

    def test_email_group_and_alias_preserve_options(self):
        parsed = self.parse("email", "send", "--tracker", "default", "--force-stale")
        self.assertEqual(parsed.command, "send")
        self.assertEqual(parsed.tracker, "default")
        self.assertTrue(parsed.force_stale)

        parsed = self.parse("mail", "preview", "--test-data", "--output", "preview.html")
        self.assertEqual(parsed.command, "preview")
        self.assertTrue(parsed.test_data)
        self.assertEqual(parsed.output, Path("preview.html"))

        parsed = self.parse("email", "test", "--confirm")
        self.assertEqual(parsed.command, "test-email")
        self.assertTrue(parsed.confirm)

    def test_auth_group(self):
        parsed = self.parse("auth", "setup-password")
        self.assertEqual(parsed.command, "setup-login")

        parsed = self.parse("auth", "token")
        self.assertEqual(parsed.command, "generate-token")

    def test_backup_group_and_default_create(self):
        parsed = self.parse("backup")
        self.assertEqual(parsed.command, "backup")

        parsed = self.parse("backup", "create")
        self.assertEqual(parsed.command, "backup")

        parsed = self.parse("backup", "list")
        self.assertEqual(parsed.command, "backup-list")

        parsed = self.parse("backup", "verify", "--file", "snapshot.tar.gz")
        self.assertEqual(parsed.command, "backup-verify")
        self.assertEqual(parsed.file, Path("snapshot.tar.gz"))

        parsed = self.parse("backup", "restore", "--file", "snapshot.tar.gz", "--confirm")
        self.assertEqual(parsed.command, "backup-restore")
        self.assertTrue(parsed.confirm)

        parsed = self.parse(
            "backup", "encrypt", "--file", "snapshot.tar.gz",
            "--recipient", "age1example", "--output", "/mnt/snapshot.age",
        )
        self.assertEqual(parsed.command, "backup-encrypt")
        self.assertEqual(parsed.recipient, "age1example")

        parsed = self.parse(
            "backup", "decrypt", "--file", "snapshot.age",
            "--identity", "identity.txt", "--output", "restored.tar.gz",
        )
        self.assertEqual(parsed.command, "backup-decrypt")
        self.assertEqual(parsed.identity, Path("identity.txt"))

    def test_findmy_group_is_metadata_check_only_command(self):
        parsed = self.parse("findmy", "check")
        self.assertEqual(parsed.command, "findmy-check")

    def test_global_config_option_works_before_and_after_command(self):
        parsed = self.parse("-c", "/tmp/pingrelay.json", "backup", "list")
        self.assertEqual(parsed.config, Path("/tmp/pingrelay.json"))

        parsed = self.parse("location", "validate", "--config", "/tmp/pingrelay.json")
        self.assertEqual(parsed.config, Path("/tmp/pingrelay.json"))

        parsed = self.parse("status", "--config", "/tmp/pingrelay.json")
        self.assertEqual(parsed.config, Path("/tmp/pingrelay.json"))

        parsed = self.parse("check", "--config", "/tmp/pingrelay.json")
        self.assertEqual(parsed.config, Path("/tmp/pingrelay.json"))

    def test_legacy_commands_remain_accepted(self):
        cases = {
            ("check",): "check",
            ("diagnose",): "check",
            ("status",): "status",
            ("findmy-check",): "findmy-check",
            ("generate-token",): "generate-token",
            ("setup-login",): "setup-login",
            ("backup",): "backup",
            ("backup-list",): "backup-list",
            ("backup-verify", "--file", "a.tar.gz"): "backup-verify",
            ("backup-restore", "--file", "a.tar.gz", "--confirm"): "backup-restore",
            ("backup-encrypt", "--file", "a.tar.gz", "--recipient", "age1x", "--output", "a.age"): "backup-encrypt",
            ("backup-decrypt", "--file", "a.age", "--identity", "id.txt", "--output", "a.tar.gz"): "backup-decrypt",
            ("simulate-location",): "simulate-location",
            ("validate-location",): "validate-location",
            ("preview",): "preview",
            ("test-email", "--confirm"): "test-email",
            ("send", "--tracker", "default"): "send",
        }
        for tokens, expected in cases.items():
            with self.subTest(tokens=tokens):
                self.assertEqual(self.parse(*tokens).command, expected)

    def test_version_short_option(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["ping-relay", "-v"]):
            with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as raised:
                main()
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("Ping-relay", output.getvalue())


if __name__ == "__main__":
    unittest.main()
