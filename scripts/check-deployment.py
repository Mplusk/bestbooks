"""Verify the actual public release without signing in or logging response bodies."""
import hashlib
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

VERIFY_TIMEOUT_SECONDS = 2520


def check(sha, *, timeout=VERIFY_TIMEOUT_SECONDS):
    expected = hashlib.sha256(sha.encode()).hexdigest()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen("https://zapdf.ru/health/ready", timeout=10) as response:
                ready = json.load(response) == {"status": "ok"}
                current = response.headers.get("X-Release") == expected
            if ready and current:
                try:
                    with urlopen("https://zapdf.ru/api/v1/projects", timeout=10):
                        raise RuntimeError("Private project route allowed anonymous access")
                except HTTPError as error:
                    if error.code == 401:
                        print("Current release is ready and projects require sign-in")
                        return
                    raise
            print("Waiting for the expected release", flush=True)
        except HTTPError as error:
            stage = error.headers.get("X-Release-Stage")
            if stage not in {"/phase-" + s for s in ("stop", "backup", "database", "blobs", "retention", "migrate", "start", "check")}:
                stage = "unknown"
            print("HTTP", error.code, "phase", stage, flush=True)
        except (URLError, OSError, ValueError):
            print("Readiness unavailable", flush=True)
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(15, remaining))
    raise SystemExit("Deployment could not be confirmed")


if __name__ == "__main__":
    check(os.environ["GITHUB_SHA"])
