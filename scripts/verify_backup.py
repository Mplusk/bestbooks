#!/usr/bin/env python3
"""Verify an encrypted blob archive and its restored PostgreSQL references."""

import csv
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile

from backup_integrity import compare_tables, restored_tables

snapshot, identity, container, database = sys.argv[1:]
snapshot = Path(snapshot)
if not re.fullmatch(r"[a-f0-9]{12,64}", container) or not re.fullmatch(
    r"bf_drill_[0-9]{14}", database
):
    sys.exit("Unsafe restore target")
encrypted_manifest = snapshot / "manifest.json.age"
if encrypted_manifest.exists():
    manifest = json.loads(
        subprocess.check_output(["age", "-d", "-i", identity, str(encrypted_manifest)])
    )
    if (
        manifest.get("version") not in (2, 3)
        or manifest.get("mode") != "postgres_exported_snapshot_immutable_blobs"
    ):
        raise ValueError("Unsupported manifest")
    entries = manifest["objects"]
else:
    manifest = json.loads((snapshot / "manifest.json").read_text())
    if manifest != {"blob_count": 0, "mode": "postgres_dump_empty_blobs", "version": 1}:
        raise ValueError("Unsupported legacy manifest")
    entries = []
expected = {}
for entry in entries:
    digest, size = entry["sha256"], entry["size"]
    if (
        not isinstance(digest, str)
        or not re.fullmatch(r"[a-f0-9]{64}", digest)
        or type(size) is not int
        or size < 0
        or digest in expected
    ):
        raise ValueError("Invalid or duplicate manifest entry")
    expected[digest] = size

proc = subprocess.Popen(
    ["age", "-d", "-i", identity, str(snapshot / "blobs.tar.gz.age")], stdout=subprocess.PIPE
)
seen = set()
try:
    with tarfile.open(fileobj=proc.stdout, mode="r|gz") as archive:
        for member in archive:
            if not entries and member.name in (".", "./") and member.isdir():
                continue
            match = re.fullmatch(r"objects/([a-f0-9]{2})/([a-f0-9]{64})", member.name)
            if not match or match[1] != match[2][:2] or not member.isfile():
                raise ValueError("Unexpected archive member")
            digest = match[2]
            if digest not in expected or digest in seen or member.size != expected[digest]:
                raise ValueError("Unexpected blob or size")
            content = archive.extractfile(member)
            hasher = hashlib.sha256()
            for block in iter(lambda: content.read(1024 * 1024), b""):
                hasher.update(block)
            if hasher.hexdigest() != digest:
                raise ValueError("Restored blob checksum mismatch")
            seen.add(digest)
    # Consume the remainder so age authenticates the complete ciphertext.
    while proc.stdout.read(1024 * 1024):
        pass
    if proc.wait() or seen != set(expected):
        raise ValueError("Incomplete or invalid blob archive")
finally:
    if proc.poll() is None:
        proc.kill()
        proc.wait()


def query(sql):
    return subprocess.check_output(
        [
            "docker",
            "exec",
            container,
            "sh",
            "-c",
            'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -c "$2"',
            "_",
            database,
            sql,
        ],
        text=True,
    )


exists = query(
    "SELECT CASE WHEN to_regclass('public.file_objects') IS NULL THEN 'absent' ELSE 'present' END"
).strip()
if exists == "present":
    rows = csv.reader(
        io.StringIO(
            query(
                "COPY (SELECT DISTINCT sha256, size FROM public.file_objects ORDER BY sha256, size) TO STDOUT WITH (FORMAT CSV)"
            )
        )
    )
    restored = {}
    for row in rows:
        if len(row) != 2 or row[0] in restored or not row[1].isdigit():
            raise ValueError("Invalid restored file reference")
        restored[row[0]] = int(row[1])
    if restored != expected:
        raise ValueError("Restored database references do not match manifest")
elif exists != "absent" or expected:
    raise ValueError("Blob reference table is absent")
if manifest["version"] == 3:
    compare_tables(manifest.get("public_tables"), restored_tables(container, database))
    print("Verified restored public table contents and blobs", file=sys.stderr)
    print("true")
else:
    print("Legacy snapshot lacks per-table checksums. Only blob checks ran here.", file=sys.stderr)
    print("false")
