from __future__ import annotations

import hashlib
from argparse import Namespace
from contextlib import redirect_stdout
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path

from ping_relay.cli import _run_backup_restore
from ping_relay.backups import (
    BackupError,
    create_backup,
    list_backups,
    prune_backups,
    resolve_backup_directory,
    restore_backup,
    verify_backup,
)


class BackupTests(unittest.TestCase):
    def _project(self, root: Path) -> tuple[Path, Path]:
        (root / "data").mkdir(parents=True)
        (root / "logs").mkdir()
        config_file = root / "config.json"
        config_file.write_text(
            json.dumps({"device": {"name": "Test tracker"}, "location": {"provider": "json_file"}}),
            encoding="utf-8",
        )
        (root / ".env").write_text("SMTP_PASSWORD=example-secret\nPINGRELAY_API_TOKEN=example-token\n", encoding="utf-8")
        (root / "data" / "dashboard_settings.json").write_text('{"history_enabled":true}\n', encoding="utf-8")
        (root / "data" / "location_history.jsonl.cursor").write_text('{"fingerprint":"abc"}\n', encoding="utf-8")
        (root / "data" / "temporary.tmp").write_text("partial\n", encoding="utf-8")
        (root / "logs" / "ping-relay.log").write_text("diagnostic log\n", encoding="utf-8")
        return root, config_file

    def test_backup_contains_config_env_and_data_but_not_logs_or_temporary_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            result = create_backup(root, config_file=config_file)
            backup_path = Path(result["path"])
            self.assertTrue(verify_backup(backup_path)["valid"])
            self.assertEqual(backup_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual((root / "backups").stat().st_mode & 0o777, 0o700)
            with tarfile.open(backup_path, "r:gz") as archive:
                names = set(archive.getnames())
                self.assertIn("config/config.json", names)
                self.assertIn("config/.env", names)
                self.assertIn("data/dashboard_settings.json", names)
                self.assertIn("data/location_history.jsonl.cursor", names)
                self.assertNotIn("data/temporary.tmp", names)
                self.assertNotIn("logs/ping-relay.log", names)
                self.assertNotIn(".env", names)

    def test_verify_rejects_a_member_changed_without_updating_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            original = Path(create_backup(root, config_file=config_file)["path"])
            tampered = root / "tampered.tar.gz"
            with tarfile.open(original, "r:gz") as source, tarfile.open(tampered, "w:gz") as target:
                for member in source.getmembers():
                    stream = source.extractfile(member)
                    if stream is None:
                        continue
                    data = stream.read()
                    if member.name == "data/dashboard_settings.json":
                        data = b'{"history_enabled":false}\n'
                    info = tarfile.TarInfo(member.name)
                    info.size = len(data)
                    info.mode = 0o600
                    target.addfile(info, io.BytesIO(data))
            with self.assertRaises(BackupError):
                verify_backup(tampered)

    def test_restore_makes_safety_backup_and_preserves_unlisted_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            created = create_backup(root, config_file=config_file)
            archive = Path(created["path"])

            config_file.write_text('{"changed":true}\n', encoding="utf-8")
            (root / ".env").write_text("SMTP_PASSWORD=changed\n", encoding="utf-8")
            (root / "data" / "dashboard_settings.json").write_text('{"history_enabled":false}\n', encoding="utf-8")
            (root / "data" / "newer-extra.json").write_text('{"preserve":true}\n', encoding="utf-8")

            result = restore_backup(archive, root, config_file=config_file)
            restored_config = json.loads(config_file.read_text(encoding="utf-8"))
            self.assertIn("device", restored_config)
            self.assertIn("example-secret", (root / ".env").read_text(encoding="utf-8"))
            self.assertIn('"history_enabled":true', (root / "data" / "dashboard_settings.json").read_text(encoding="utf-8"))
            self.assertTrue((root / "data" / "newer-extra.json").exists())
            self.assertEqual(result["restored_files"], 4)
            self.assertTrue(verify_backup(Path(result["safety_backup"]))["valid"])
            self.assertFalse(result["removed_existing_files"])
            self.assertEqual((root / ".env").stat().st_mode & 0o777, 0o600)

    def test_restore_recovers_from_invalid_config_and_preserves_it_in_safety_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            created = create_backup(root, config_file=config_file)
            source = Path(created["path"])

            broken_config = "{ invalid JSON from failed edit"
            config_file.write_text(broken_config, encoding="utf-8")
            result = restore_backup(source, root, config_file=config_file)

            restored = json.loads(config_file.read_text(encoding="utf-8"))
            self.assertIn("device", restored)
            safety = Path(result["safety_backup"])
            self.assertTrue(verify_backup(safety)["valid"])
            with tarfile.open(safety, "r:gz") as archive:
                preserved = archive.extractfile("config/config.json")
                self.assertIsNotNone(preserved)
                self.assertEqual(preserved.read().decode("utf-8"), broken_config)

    def test_restore_recovers_when_active_config_file_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            created = create_backup(root, config_file=config_file)
            source = Path(created["path"])
            config_file.unlink()

            result = restore_backup(source, root, config_file=config_file)
            self.assertTrue(config_file.is_file())
            self.assertIn("device", json.loads(config_file.read_text(encoding="utf-8")))
            safety = verify_backup(Path(result["safety_backup"]))
            self.assertTrue(safety["valid"])
            self.assertEqual(safety["purpose"], "pre_restore_safety")

    def test_cli_restore_recovers_when_config_cannot_be_loaded(self):
        import io

        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            archive = Path(create_backup(root, config_file=config_file)["path"])
            config_file.write_text("{ broken", encoding="utf-8")
            output = io.StringIO()
            args = Namespace(
                confirm=True,
                config=config_file,
                file=archive,
            )
            with redirect_stdout(output):
                result = _run_backup_restore(args)
            self.assertEqual(result, 0)
            self.assertIn("Pre-restore safety backup:", output.getvalue())
            self.assertIn("device", json.loads(config_file.read_text(encoding="utf-8")))

    def test_rejects_path_traversal_in_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config.json").write_text('{"ok":true}\n', encoding="utf-8")
            manifest = {
                "format_version": 1,
                "app_version": "1.3.0",
                "created_at": "2027-01-01T00:00:00+00:00",
                "files": [
                    {"path": "config/config.json", "size": 12, "sha256": hashlib.sha256(b'{"ok":true}\n').hexdigest()},
                    {"path": "data/../../outside.txt", "size": 1, "sha256": hashlib.sha256(b"x").hexdigest()},
                ],
            }
            archive_path = root / "bad.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                manifest_data = (json.dumps(manifest) + "\n").encode()
                info = tarfile.TarInfo("manifest.json")
                info.size = len(manifest_data)
                archive.addfile(info, io.BytesIO(manifest_data))
                for name, data in (("config/config.json", b'{"ok":true}\n'), ("data/../../outside.txt", b"x")):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
            with self.assertRaises(BackupError):
                verify_backup(archive_path)

    def test_retention_keeps_only_the_newest_requested_number(self):
        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            directory = resolve_backup_directory(root)
            for index in range(3):
                (root / "data" / "dashboard_settings.json").write_text(json.dumps({"index": index}), encoding="utf-8")
                create_backup(root, config_file=config_file, retention_count=None)
            removed = prune_backups(directory, 2)
            self.assertEqual(len(removed), 1)
            remaining = list_backups(directory, verify=True)
            self.assertEqual(len(remaining), 2)
            self.assertTrue(all(item["valid"] for item in remaining))

    def test_backup_list_identifies_safety_snapshots_from_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root, config_file = self._project(Path(temp))
            create_backup(root, config_file=config_file, retention_count=None)
            create_backup(
                root, config_file=config_file, retention_count=None, safety_snapshot=True
            )
            items = list_backups(resolve_backup_directory(root))
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["purpose"], "pre_restore_safety")
            self.assertEqual(items[1]["purpose"], "backup")
            self.assertIsNone(items[0]["valid"])

    def test_rejects_backup_directory_outside_project_or_inside_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(BackupError):
                resolve_backup_directory(root, {"directory": "../outside"})
            with self.assertRaises(BackupError):
                resolve_backup_directory(root, {"directory": "data/backups"})
            with self.assertRaises(BackupError):
                resolve_backup_directory(root, {"directory": "static"})


if __name__ == "__main__":
    unittest.main()
