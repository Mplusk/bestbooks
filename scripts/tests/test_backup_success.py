import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import record_backup_success
from test_backup_retention import snapshot


class BackupSuccessTest(unittest.TestCase):
    def test_only_verified_success_replaces_previous_record(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / "state"
            state.mkdir()
            now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
            first = snapshot(root, now)
            record_backup_success.record(first, state, now)
            saved = json.loads((state / "backup-success.json").read_text())
            self.assertEqual(saved, {
                "timestamp": "2026-12-06T12:00:00Z",
                "size_bytes": sum(path.stat().st_size for path in first.iterdir()),
            })
            (first / "database.pgdump.age").write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                record_backup_success.record(first, state, now)
            self.assertEqual(json.loads((state / "backup-success.json").read_text()), saved)

    def test_metadata_io_failure_preserves_previous_success(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / "state"
            state.mkdir()
            now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
            first = snapshot(root, now)
            record_backup_success.record(first, state, now)
            old = (state / "backup-success.json").read_bytes()
            with patch.object(record_backup_success.os, "replace", side_effect=OSError("synthetic write failure")):
                with self.assertRaises(record_backup_success.MetadataWriteError):
                    record_backup_success.record(first, state, now)
            self.assertEqual((state / "backup-success.json").read_bytes(), old)
            self.assertEqual(list(state.glob('.backup-success.*')), [])

    def test_command_distinguishes_metadata_and_integrity_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
            item = snapshot(root, now)
            command = [sys.executable, str(Path(record_backup_success.__file__)), str(item), str(root / "missing")]
            result = subprocess.run(command, capture_output=True, check=False)
            self.assertEqual(result.returncode, 3)
            (item / "database.pgdump.age").write_bytes(b"corrupt")
            result = subprocess.run(command, capture_output=True, check=False)
            self.assertNotIn(result.returncode, (0, 3))


if __name__ == "__main__":
    unittest.main()
