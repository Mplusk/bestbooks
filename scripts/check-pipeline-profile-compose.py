#!/usr/bin/env python3
"""Verify live deployment defaults and the precedence of operator overrides."""
import json
from pathlib import Path
import re
import sys
from uuid import UUID


NEXT_CYCLE_PROJECT = "BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID"


def valid_value(key, value):
    if key != NEXT_CYCLE_PROJECT:
        return value == "true"
    if not value:
        return True
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def profile(path):
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        if key in values or not re.fullmatch(r"BOOKFACTORY_[A-Z_]+", key) or not valid_value(key, value):
            raise ValueError(f"Invalid production pipeline flag: {key}")
        values[key] = value
    if values.get("BOOKFACTORY_BLOCK_GOOGLE_API") != "true" or "BOOKFACTORY_SCENE_RESUME_ENABLED" not in values:
        raise ValueError("Production pipeline profile is incomplete")
    return values


if __name__ == "__main__":
    expected = profile(Path(__file__).resolve().parents[1] / "deploy" / "pipeline.env")
    if sys.argv[1:] == ["--resume-disabled"]:
        expected["BOOKFACTORY_SCENE_RESUME_ENABLED"] = "false"
    elif sys.argv[1:]:
        raise SystemExit("Expected no arguments or --resume-disabled")
    config = json.load(sys.stdin)
    for service in ("api", "worker", "scheduler"):
        actual = config["services"][service]["environment"]
        mismatches = [key for key, value in expected.items() if actual.get(key) != value]
        if mismatches:
            raise SystemExit(f"Incorrect pipeline profile in {service}: {', '.join(mismatches)}")
