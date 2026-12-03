#!/usr/bin/env python3
"""Prune only complete verified automatic snapshots, preserving recovery buckets."""

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys

NAME = re.compile(r"^auto-(\d{8}T\d{6}Z)-[A-Za-z0-9]+$")
HASH = re.compile(r"^([a-f0-9]{64})\s+\*?([A-Za-z0-9.\-]+)$")
REQUIRED = {"database.pgdump.age", "blobs.tar.gz.age", "manifest.json.age"}
ALLOWED = REQUIRED | {"SHA256SUMS", "app-version"}


def verified(directory):
    """Reject symlinks, extras, partial manifests and corrupt ciphertext."""
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return False
        entries = {item.name: item for item in directory.iterdir()}
        if set(entries) != ALLOWED:
            return False
        if any(not stat.S_ISREG(item.lstat().st_mode) for item in entries.values()):
            return False
        hashes = {}
        for line in entries["SHA256SUMS"].read_text(encoding="ascii").splitlines():
            match = HASH.fullmatch(line)
            if not match or match[2] not in REQUIRED or match[2] in hashes:
                return False
            hashes[match[2]] = match[1]
        if set(hashes) != REQUIRED:
            return False
        for name, expected in hashes.items():
            with entries[name].open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    return False
        return True
    except (OSError, UnicodeError, ValueError):
        return False


def rotate(root, active, now=None):
    root = Path(root)
    if not root.is_absolute() or not stat.S_ISDIR(root.lstat().st_mode) or root.resolve() != root:
        raise ValueError("Unsafe backup root")
    if not NAME.fullmatch(active):
        raise ValueError("Invalid active backup name")
    active_path = root / active
    if active_path.resolve().parent != root or not verified(active_path):
        raise ValueError("Active backup failed integrity verification")
    now = now or datetime.now(timezone.utc)
    snapshots = []
    for path in root.iterdir():
        match = NAME.fullmatch(path.name)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            if stamp > now + timedelta(minutes=5) or not stat.S_ISDIR(path.lstat().st_mode):
                continue
        except (OSError, ValueError):
            continue
        # Preserve every incomplete or unrecognised snapshot without considering it
        # a retention bucket representative.
        if not verified(path):
            continue
        snapshots.append((stamp, path))
    snapshots.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    keep = {active}
    if snapshots:
        keep.add(snapshots[0][1].name)
    buckets = [set(), set(), set(), set()]
    limits = [48, 7, 4, 6]
    for stamp, path in snapshots:
        week = (stamp - timedelta(days=stamp.weekday())).strftime("%Y%m%d")
        keys = (
            stamp.strftime("%Y%m%d%H") + str(stamp.minute // 30),
            stamp.strftime("%Y%m%d"),
            week,
            stamp.strftime("%Y%m"),
        )
        for seen, limit, key in zip(buckets, limits, keys):
            if key not in seen and len(seen) < limit:
                seen.add(key)
                keep.add(path.name)
    removed = 0
    for _, path in snapshots:
        if path.name in keep:
            continue
        # Check the final absolute target again immediately before removal.
        if path.resolve().parent != root or not verified(path):
            continue
        shutil.rmtree(path)
        removed += 1
    return removed


if __name__ == "__main__":
    print("Verified automatic backups removed:", rotate(sys.argv[1], sys.argv[2]))
