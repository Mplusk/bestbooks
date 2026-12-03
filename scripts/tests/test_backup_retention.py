import hashlib
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

module_path = Path(__file__).resolve().parents[1] / "backup_retention.py"
spec = importlib.util.spec_from_file_location("backup_retention", module_path)
retention = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retention)


def snapshot(root, stamp, suffix="test"):
    path = root / ("auto-" + stamp.strftime("%Y%m%dT%H%M%SZ") + "-" + suffix)
    path.mkdir()
    rows = []
    for name in sorted(retention.REQUIRED):
        data = (name + " synthetic").encode()
        (path / name).write_bytes(data)
        rows.append(hashlib.sha256(data).hexdigest() + "  " + name)
    (path / "SHA256SUMS").write_text("\n".join(rows) + "\n")
    (path / "app-version").write_text("fixture\n")
    return path


class RetentionTest(unittest.TestCase):
    def test_only_complete_valid_owned_snapshots_are_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "backups"
            root.mkdir()
            now = datetime(2026, 12, 3, tzinfo=timezone.utc)
            paths = [snapshot(root, now - timedelta(days=i)) for i in range(200)]
            active = paths[3]
            corrupt = snapshot(root, now - timedelta(days=800), "bad")
            (corrupt / "database.pgdump.age").write_bytes(b"corrupt")
            incomplete = root / "auto-20200101T000000Z-partial"
            incomplete.mkdir()
            unknown = root / "manual-backup"
            unknown.mkdir()
            legacy = root / "auto-20200101T000000Z"
            legacy.mkdir()
            future = snapshot(root, now + timedelta(days=1), "future")
            outside = Path(temp).resolve() / "outside"
            outside.mkdir()
            (outside / "sentinel").write_text("keep")
            link = root / "auto-20190101T000000Z-link"
            link.symlink_to(outside, target_is_directory=True)
            removed = retention.rotate(root, active.name, now)
            self.assertGreater(removed, 0)
            for path in [
                active,
                paths[0],
                corrupt,
                incomplete,
                unknown,
                legacy,
                future,
                link,
                outside / "sentinel",
            ]:
                self.assertTrue(path.exists(), str(path))
            self.assertTrue(all(path.exists() for path in paths[:48]))
            remaining = list(root.iterdir())
            (active / "database.pgdump.age").write_bytes(b"bad")
            with self.assertRaises(ValueError):
                retention.rotate(root, active.name, now)
            self.assertEqual(set(remaining), set(root.iterdir()))


if __name__ == "__main__":
    unittest.main()
