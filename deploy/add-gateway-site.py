#!/usr/bin/env python3
"""Install the bestbooks route in the shared Caddy gateway without restarting it."""

import fcntl
import os
from pathlib import Path
import subprocess
import sys
import time

base = Path("/root/services/gamelife-vpn")
config = base / "gateway/Caddyfile"
begin = "# bestbooks-zapdf-begin"
end = "# bestbooks-zapdf-end"
block = """# bestbooks-zapdf-begin
zapdf.ru {
    encode zstd gzip
    reverse_proxy 172.20.0.1:18837
}
www.zapdf.ru {
    redir https://zapdf.ru{uri} 308
}
# bestbooks-zapdf-end
"""


def caddy(*args, data=None):
    subprocess.run(
        ["docker", "exec", "-i", "gamelife-gateway-proxy-1", "caddy", *args],
        input=data,
        check=True,
        stdout=subprocess.DEVNULL,
    )


with (base / "deploy.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    original = config.read_bytes()
    current = original.decode("utf-8")
    if begin in current or end in current:
        if current.count(begin) != 1 or current.count(end) != 1:
            sys.exit("Ambiguous bestbooks section; no change made")
        start = current.index(begin)
        finish = current.index(end, start) + len(end)
        candidate = current[:start] + block.rstrip("\n") + current[finish:]
    else:
        if "zapdf.ru" in current:
            sys.exit("Existing zapdf.ru configuration requires manual review")
        candidate = current.rstrip() + "\n\n" + block
    data = candidate.encode("utf-8")
    if data == original:
        print("Gateway already configured")
        sys.exit(0)
    caddy("validate", "--config", "/dev/stdin", "--adapter", "caddyfile", data=data)
    backup = config.with_name("Caddyfile.before-bestbooks-" + str(time.time_ns()))
    fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(original)
        stream.flush()
        os.fsync(stream.fileno())

    def write_in_place(content):
        with config.open("wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

    try:
        write_in_place(data)
        caddy("reload", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile")
    except Exception:
        write_in_place(original)
        caddy("reload", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile")
        raise
    print("Gateway route configured; rollback copy:", backup.name)
