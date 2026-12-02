#!/usr/bin/env python3
"""Provision dedicated database roles without logging or passing passwords in argv.

Run as the VPS operator while holding the deployment lock. The old application
connections remain unchanged until the next deployment restarts containers.
"""

import argparse
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit, urlunsplit

parser = argparse.ArgumentParser()
parser.add_argument("--env-file", default="/opt/bestbooks/shared/.env")
parser.add_argument("--project", default="bestbooks")
args = parser.parse_args()
if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.project):
    sys.exit("Invalid Compose project name")
path = Path(args.env_file)
info = path.lstat()
if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
    sys.exit("Configuration must be a regular owner-only file")
lines = path.read_text(encoding="utf-8").splitlines()
values = {}
for line in lines:
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
original_url = values.get("DATABASE_URL", "")
parts = urlsplit(original_url)
if (
    parts.scheme != "postgresql+psycopg"
    or parts.hostname != "postgres"
    or not parts.path.strip("/")
):
    sys.exit("Expected PostgreSQL Compose URL in DATABASE_URL")


def password_for(name, key):
    saved = urlsplit(values.get(key, ""))
    if saved.username == name and saved.password and re.fullmatch(r"[a-f0-9]{64}", saved.password):
        return saved.password
    return secrets.token_hex(32)


runtime_password = password_for("bestbooks_runtime", "DATABASE_URL")
migrator_password = password_for("bestbooks_migrator", "MIGRATION_DATABASE_URL")


def new_url(user, password):
    host = parts.hostname + (":" + str(parts.port) if parts.port else "")
    return urlunsplit(
        (parts.scheme, user + ":" + password + "@" + host, parts.path, parts.query, parts.fragment)
    )


query = f"""
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS vector;
DO $roles$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='bestbooks_migrator') THEN
    CREATE ROLE bestbooks_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='bestbooks_runtime') THEN
    CREATE ROLE bestbooks_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
             WHERE r.rolname IN ('bestbooks_migrator','bestbooks_runtime')) THEN
    RAISE EXCEPTION 'Unexpected role membership';
  END IF;
END $roles$;
ALTER ROLE bestbooks_migrator WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{migrator_password}';
ALTER ROLE bestbooks_runtime WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{runtime_password}';
SELECT format('ALTER DATABASE %I OWNER TO bestbooks_migrator', current_database()) \\gexec
ALTER SCHEMA public OWNER TO bestbooks_migrator;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO bestbooks_runtime;
SELECT format('ALTER TABLE %I.%I OWNER TO bestbooks_migrator', n.nspname, c.relname)
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='public' AND c.relkind IN ('r','p') \\gexec
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bestbooks_runtime;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO bestbooks_runtime;
REVOKE INSERT, UPDATE, DELETE ON TABLE public.alembic_version FROM bestbooks_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE bestbooks_migrator IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO bestbooks_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE bestbooks_migrator IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO bestbooks_runtime;
COMMIT;
"""
find = subprocess.run(
    [
        "docker",
        "ps",
        "--filter",
        "label=com.docker.compose.project=" + args.project,
        "--filter",
        "label=com.docker.compose.service=postgres",
        "--format",
        "{{.ID}}",
    ],
    capture_output=True,
    text=True,
    check=True,
)
container = find.stdout.strip()
if not re.fullmatch(r"[a-f0-9]{12,64}", container):
    sys.exit("Expected exactly one running PostgreSQL container")
result = subprocess.run(
    [
        "docker",
        "exec",
        "-i",
        container,
        "sh",
        "-c",
        'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
    ],
    input=query,
    text=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.PIPE,
)
if result.returncode:
    sys.exit("Role provisioning failed; SQL output suppressed because it may contain credentials")
updates = {
    "DATABASE_URL": new_url("bestbooks_runtime", runtime_password),
    "MIGRATION_DATABASE_URL": new_url("bestbooks_migrator", migrator_password),
}
remaining = set(updates)
output = []
for line in lines:
    key = line.split("=", 1)[0] if "=" in line else ""
    if key in updates:
        if key in remaining:
            output.append(key + "=" + updates[key])
            remaining.remove(key)
    else:
        output.append(line)
for key in sorted(remaining):
    output.append(key + "=" + updates[key])
fd, temp = tempfile.mkstemp(prefix=".db-roles-", dir=path.parent)
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\n".join(output) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
finally:
    if os.path.exists(temp):
        os.unlink(temp)
print("Database roles configured; credentials stored in protected configuration")
