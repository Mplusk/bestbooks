#!/usr/bin/env python3
"""Validate a fresh snapshot manifest read from an authenticated age stream."""

import json
import re
import sys


def verify_manifest(manifest):
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("version")) is not int
        or manifest.get("version") != 3
        or manifest.get("mode") != "postgres_exported_snapshot_immutable_blobs"
    ):
        raise ValueError("Unsupported snapshot manifest")
    objects = manifest.get("objects")
    tables = manifest.get("public_tables")
    if not isinstance(objects, list) or not isinstance(tables, dict):
        raise ValueError("Missing manifest inventory")
    seen = set()
    for item in objects:
        if not isinstance(item, dict):
            raise ValueError("Invalid object")
        digest, size = item.get("sha256"), item.get("size")
        if (
            not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or type(size) is not int
            or size < 0
            or digest in seen
        ):
            raise ValueError("Invalid or duplicate object")
        seen.add(digest)
    for name, info in tables.items():
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(info, dict)
            or type(info.get("rows")) is not int
            or info["rows"] < 0
            or not isinstance(info.get("sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", info["sha256"])
        ):
            raise ValueError("Invalid table inventory")


if __name__ == "__main__":
    verify_manifest(json.load(sys.stdin))
