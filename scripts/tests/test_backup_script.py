"""Exercise backup.sh orchestration on Linux with synthetic subprocesses.

Docker, PostgreSQL and age are test doubles: this validates control flow and
integrity gates, not actual database dumps, age authentication or encryption.
All paths and data are created within a fresh temporary directory.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "backup.sh"

DOCKER = r'''
import os, pathlib, sys
args = sys.argv[1:]
if args and args[0] == "ps":
    print("a" * 12)
elif args[:2] == ["volume", "inspect"]:
    print(os.environ["TEST_VOLUME"])
elif args and args[0] == "exec" and "pg_restore" in args:
    sys.exit(0 if sys.stdin.buffer.read() == b"SYNTHETIC-DUMP" else 2)
elif args and args[0] == "exec" and any("pg_dump" in a for a in args):
    sys.stdout.buffer.write(b"SYNTHETIC-DUMP")
elif args and args[0] == "exec" and any("psql" in a for a in args):
    for line in sys.stdin:
        if "pg_export_snapshot()" in line:
            print("A1-B2", flush=True)
        elif "to_regclass('public.file_objects')" in line:
            print("present", flush=True)
        elif line.startswith("COPY (SELECT DISTINCT sha256"):
            print(os.environ["TEST_DIGEST"] + "," + os.environ["TEST_SIZE"], flush=True)
        elif line.startswith("\\echo BOOKFACTORY_END_OF_MANIFEST"):
            print("BOOKFACTORY_END_OF_MANIFEST", flush=True)
        elif line.startswith("SELECT 'END ' || count(*)"):
            print("TABLE 66696c655f6f626a65637473", flush=True)
            print("01" * 32, flush=True)
            print("END 1", flush=True)
else:
    print("Unexpected fake docker invocation: " + repr(args), file=sys.stderr)
    sys.exit(2)
'''

AGE = r'''
import os, pathlib, sys
args = sys.argv[1:]
if args and args[0] == "-d":
    src = pathlib.Path(args[-1])
    data = src.read_bytes()
    if src.name == "manifest.json.age" and os.environ.get("TEST_CORRUPT_MANIFEST") == "1":
        data = b'{"version":999,"mode":"wrong","objects":[],"public_tables":{}}'
    sys.stdout.buffer.write(data)
elif args and args[0] == "-r":
    sys.stdout.buffer.write(sys.stdin.buffer.read())
else:
    sys.exit(2)
'''


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "Requires Linux and bash")
class BackupScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bookfactory-backup-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.volume = self.root / "volume"
        self.volume.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.backups = self.root / "backups"
        self.backups.mkdir()
        shared = self.root / "shared"
        shared.mkdir()
        (shared / "backup-age.key").write_text("SYNTHETIC-KEY", encoding="utf-8")
        blob = b"synthetic snapshot payload"
        digest = hashlib.sha256(blob).hexdigest()
        obj = self.volume / "objects" / digest[:2]
        obj.mkdir(parents=True)
        (obj / digest).write_bytes(blob)
        for name, body in (("docker", DOCKER), ("age", AGE),
                           ("age-keygen", 'print("synthetic-recipient")\n')):
            path = self.bin / name
            path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
            path.chmod(0o755)
        self.env = {**os.environ, "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                    "BOOKFACTORY_ROOT": str(self.root), "BOOKFACTORY_BACKUP_DIR": str(self.backups),
                    "BOOKFACTORY_STATE_DIR": str(self.state), "COMPOSE_PROJECT_NAME": "bftest",
                    "TEST_VOLUME": str(self.volume), "TEST_DIGEST": digest, "TEST_SIZE": str(len(blob))}

    def run_backup(self):
        return subprocess.run(["bash", str(SCRIPT)], env=self.env, capture_output=True, text=True, timeout=30)

    def status(self):
        return json.loads((self.state / "backup-status.json").read_text(encoding="utf-8"))

    def promoted(self):
        return list(self.backups.glob("auto-*"))

    def test_valid_snapshot_promotes_and_records_metadata(self):
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.promoted()), 1)
        status = self.status()
        self.assertEqual((status["local_status"], status["metadata_status"], status["retention_status"]),
                         ("completed", "completed", "completed"))
        metadata = json.loads((self.state / "backup-success.json").read_text(encoding="utf-8"))
        self.assertGreater(metadata["size_bytes"], 0)
        snapshot = self.promoted()[0]
        self.assertEqual(set(p.name for p in snapshot.iterdir()),
                         {"database.pgdump.age", "blobs.tar.gz.age", "manifest.json.age", "SHA256SUMS", "app-version"})
        for line in (snapshot / "SHA256SUMS").read_text(encoding="ascii").splitlines():
            expected, name = line.split()
            self.assertEqual(hashlib.sha256((snapshot / name).read_bytes()).hexdigest(), expected)

    def test_bad_manifest_fails_before_promotion_or_retention(self):
        sentinel = self.backups / "existing-user-data"
        sentinel.write_text("untouched", encoding="utf-8")
        self.env["TEST_CORRUPT_MANIFEST"] = "1"
        result = self.run_backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.promoted(), [])
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "untouched")
        self.assertEqual(self.status()["local_status"], "failed")
        self.assertEqual(self.status()["retention_status"], "not_run")
        self.assertFalse((self.state / "backup-success.json").exists())
        self.assertTrue(list(self.backups.glob(".auto.*")), "failed staging data should remain")

    def test_metadata_write_failure_preserves_verified_backup_and_marks_failure(self):
        # A directory at the exact metadata destination forces os.replace to fail
        # even when CI runs as root, while other state writes still succeed.
        (self.state / "backup-success.json").mkdir()
        result = self.run_backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.promoted()), 1)
        self.assertEqual((self.status()["local_status"], self.status()["metadata_status"],
                          self.status()["retention_status"]), ("completed", "failed", "completed"))
        self.assertIn("dashboard metadata could not be recorded", result.stderr)
        self.assertTrue((self.state / "backup-success.json").is_dir())


if __name__ == "__main__":
    unittest.main()
