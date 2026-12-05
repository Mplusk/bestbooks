#!/usr/bin/env python3
"""Capture PostgreSQL and referenced immutable blobs under one exported snapshot.

No blob garbage collector may run while this command copies its manifest. The
application currently never deletes an object, so snapshot references stay valid.
"""

import csv
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile

from backup_integrity import SCAN, read_tables

container, volume, identity, stage_arg = sys.argv[1:]
if not re.fullmatch(r"[a-f0-9]{12,64}", container) or not re.fullmatch(
    r"[a-z0-9][a-z0-9_-]*_blobs", volume
):
    sys.exit("Unsafe container or volume name")
stage = Path(stage_arg)
recipient = subprocess.check_output(["age-keygen", "-y", identity], text=True).strip()
mount = Path(
    subprocess.check_output(
        ["docker", "volume", "inspect", "--format", "{{.Mountpoint}}", volume], text=True
    ).strip()
)
if not mount.is_absolute() or not mount.is_dir():
    sys.exit("Blob volume is unavailable")


def encrypt_pipe(command, destination):
    with destination.open("wb") as out:
        producer = subprocess.Popen(command, stdout=subprocess.PIPE)
        try:
            age = subprocess.Popen(["age", "-r", recipient], stdin=producer.stdout, stdout=out)
            producer.stdout.close()
            age_code = age.wait()
            producer_code = producer.wait()
            if age_code or producer_code:
                raise RuntimeError("Snapshot or encryption failed")
        finally:
            if producer.poll() is None:
                producer.kill()
                producer.wait()


psql = subprocess.Popen(
    [
        "docker",
        "exec",
        "-i",
        container,
        "sh",
        "-c",
        'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
    ],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    bufsize=1,
)


def send(command):
    psql.stdin.write(command + "\n")
    psql.stdin.flush()


def line():
    result = psql.stdout.readline()
    if not result:
        raise RuntimeError("PostgreSQL snapshot session ended unexpectedly")
    return result.rstrip("\n")


try:
    send("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();")
    snapshot = line()
    if not re.fullmatch(r"[0-9A-Fa-f-]+", snapshot):
        raise RuntimeError("Unexpected snapshot identifier")
    send(
        "SELECT CASE WHEN to_regclass('public.file_objects') IS NULL THEN 'absent' ELSE 'present' END;"
    )
    existence = line()
    if existence not in ("absent", "present"):
        raise RuntimeError("Unexpected blob table status")
    entries = []
    if existence == "present":
        send(
            "COPY (SELECT DISTINCT sha256, size FROM public.file_objects ORDER BY sha256, size) TO STDOUT WITH (FORMAT CSV);"
        )
        send("\\echo BOOKFACTORY_END_OF_MANIFEST")
        while True:
            row = line()
            if row == "BOOKFACTORY_END_OF_MANIFEST":
                break
            fields = next(csv.reader([row], strict=True))
            if (
                len(fields) != 2
                or not re.fullmatch(r"[a-f0-9]{64}", fields[0])
                or not fields[1].isdigit()
            ):
                raise RuntimeError("Invalid blob manifest row")
            entries.append({"sha256": fields[0], "size": int(fields[1])})
    if len({item["sha256"] for item in entries}) != len(entries):
        raise RuntimeError("Conflicting sizes for blob hash")
    send(SCAN)
    tables = read_tables(line)
    encrypt_pipe(
        [
            "docker",
            "exec",
            container,
            "sh",
            "-c",
            'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --snapshot "$1"',
            "_",
            snapshot,
        ],
        stage / "database.pgdump.age",
    )
    send("COMMIT;")
    psql.stdin.close()
    if psql.wait(timeout=30):
        raise RuntimeError("PostgreSQL snapshot transaction failed")
finally:
    if psql.poll() is None:
        psql.terminate()
        psql.wait()

manifest = {"version": 3, "mode": "postgres_exported_snapshot_immutable_blobs",
            "objects": entries, "public_tables": tables}
with (stage / "manifest.json.age").open("wb") as out:
    subprocess.run(
        ["age", "-r", recipient],
        input=json.dumps(manifest, separators=(",", ":")).encode(),
        stdout=out,
        check=True,
    )


class CheckedReader:
    def __init__(self, stream):
        self.stream, self.digest, self.size = stream, hashlib.sha256(), 0

    def read(self, size):
        data = self.stream.read(size)
        self.digest.update(data)
        self.size += len(data)
        return data


with (stage / "blobs.tar.gz.age").open("wb") as out:
    age = subprocess.Popen(["age", "-r", recipient], stdin=subprocess.PIPE, stdout=out)
    try:
        with tarfile.open(fileobj=age.stdin, mode="w|gz") as archive:
            if entries:
                rootfd = os.open(mount / "objects", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    for entry in entries:
                        name, expected = entry["sha256"], entry["size"]
                        dirfd = os.open(
                            name[:2], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=rootfd
                        )
                        try:
                            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dirfd)
                            with os.fdopen(fd, "rb") as raw:
                                info = os.fstat(raw.fileno())
                                if not stat.S_ISREG(info.st_mode) or info.st_size != expected:
                                    raise RuntimeError("Referenced blob missing or incorrect size")
                                reader = CheckedReader(raw)
                                member = tarfile.TarInfo("objects/" + name[:2] + "/" + name)
                                member.mode, member.size, member.mtime = 0o600, expected, 0
                                archive.addfile(member, reader)
                                if reader.size != expected or reader.digest.hexdigest() != name:
                                    raise RuntimeError("Referenced blob checksum mismatch")
                        finally:
                            os.close(dirfd)
                finally:
                    os.close(rootfd)
        age.stdin.close()
        if age.wait():
            raise RuntimeError("Blob archive encryption failed")
    finally:
        if age.poll() is None:
            age.kill()
            age.wait()
print("Snapshot captured and referenced immutable blobs verified:", len(entries))
