import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

spec = importlib.util.spec_from_file_location("verify_snapshot_manifest", Path(__file__).resolve().parents[1] / "verify_snapshot_manifest.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SnapshotManifestTests(unittest.TestCase):
    def test_valid_and_tampered_inventories(self):
        manifest = {"version": 3, "mode": "postgres_exported_snapshot_immutable_blobs", "objects": [{"sha256": "a" * 64, "size": 2}], "public_tables": {"scenes": {"rows": 1, "sha256": "b" * 64}}}
        module.verify_manifest(manifest)
        cases = []
        for field, value in (("version", 2), ("objects", None), ("public_tables", None)):
            sample = copy.deepcopy(manifest)
            sample[field] = value
            cases.append(sample)
        sample = copy.deepcopy(manifest)
        sample["objects"].append(sample["objects"][0])
        cases.append(sample)
        sample = copy.deepcopy(manifest)
        sample["public_tables"]["scenes"]["rows"] = True
        cases.append(sample)
        sample = copy.deepcopy(manifest)
        sample["public_tables"]["scenes"]["sha256"] = "broken"
        cases.append(sample)
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                module.verify_manifest(case)

    def test_stream_entrypoint_rejects_truncation_and_invalid_input(self):
        # This is the shape emitted by backup_snapshot.py, including the empty
        # inventory that a freshly provisioned installation can produce.
        sample = {
            "version": 3,
            "mode": "postgres_exported_snapshot_immutable_blobs",
            "objects": [],
            "public_tables": {"scenes": {"rows": 0, "sha256": "a" * 64}},
        }
        encoded = json.dumps(sample).encode()
        for data, expected in ((encoded, 0), (encoded[:-1], 1), (encoded + b"x", 1), (b"", 1)):
            with self.subTest(data=data):
                result = subprocess.run(
                    [sys.executable, str(Path(spec.origin))],
                    input=data,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                self.assertEqual(result.returncode == 0, expected == 0)


if __name__ == "__main__":
    unittest.main()
