#!/usr/bin/env python3
"""Atomically record the latest verified local backup without exposing its path."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

from backup_retention import verified


class MetadataWriteError(Exception):
    """The backup was verified, but recording its status failed."""


def record(snapshot, state, now=None):
    snapshot, state = Path(snapshot), Path(state)
    if not verified(snapshot):
        raise ValueError("Cannot record an unverified snapshot")
    size = sum(path.stat().st_size for path in snapshot.iterdir())
    payload = {
        "timestamp": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "size_bytes": size,
    }
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state, prefix=".backup-success.", delete=False) as stream:
            temp = Path(stream.name)
            json.dump(payload, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o644)
        os.replace(temp, state / "backup-success.json")
    except OSError as exc:
        raise MetadataWriteError("Could not record backup metadata") from exc
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


if __name__ == "__main__":
    import sys
    try:
        record(sys.argv[1], sys.argv[2])
    except MetadataWriteError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(3)
