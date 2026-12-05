"""Compare all public base-table rows without exporting their plaintext."""

import hashlib
import re
import subprocess


# The caller already holds the exported snapshot or a read-only restore
# transaction. The server sorts fixed-size hashes, spilling to disk if needed.
# ONLY avoids double counting inherited rows. The header includes empty tables.
SCAN = r"""
SET LOCAL search_path = pg_catalog;
SET LOCAL timezone = 'UTC';
SET LOCAL datestyle = 'ISO, YMD';
SET LOCAL intervalstyle = 'postgres';
SET LOCAL bytea_output = 'hex';
SET LOCAL extra_float_digits = 3;
SET LOCAL row_security = off;
SELECT format('SELECT %L', 'TABLE ' || encode(convert_to(c.relname::text, 'UTF8'), 'hex')),
    format('SELECT encode(sha256(convert_to(row_to_json(t.*)::text, ''UTF8'')), ''hex'') COLLATE "C" AS digest FROM ONLY %I.%I AS t ORDER BY digest',
    n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
ORDER BY c.relname COLLATE "C"
\gexec
SELECT 'END ' || count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p');
"""


def read_tables(line):
    tables = {}
    name = None
    while True:
        value = line()
        if value.startswith(("TABLE ", "END ")):
            if name is not None:
                tables[name] = {"rows": count, "sha256": digest.hexdigest()}
            if value.startswith("END "):
                if value != f"END {len(tables)}":
                    raise ValueError("Incomplete table inventory")
                return tables
            name = bytes.fromhex(value[6:]).decode("utf-8")
            if not name or name in tables:
                raise ValueError("Invalid or duplicate table")
            count, digest = 0, hashlib.sha256()
        elif name is not None and re.fullmatch("[a-f0-9]{64}", value):
            digest.update(bytes.fromhex(value))
            count += 1
        else:
            raise ValueError("Invalid or truncated table digest stream")


def compare_tables(expected, actual):
    if not isinstance(expected, dict) or any(
        not isinstance(item, dict) or type(item.get("rows")) is not int
        for item in expected.values()
    ) or expected != actual:
        raise ValueError("Restored public table inventory, row counts or contents differ")


def restored_tables(container, database):
    command = [
        "docker", "exec", "-i", container, "sh", "-c",
        'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1"',
        "_", database,
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        try:
            process.stdin.write("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + SCAN + "COMMIT;\n")
            process.stdin.close()
            result = read_tables(lambda: process.stdout.readline().rstrip("\n"))
            if process.stdout.read() or process.wait():
                raise RuntimeError("Restored database scan failed")
            return result
        finally:
            if process.poll() is None:
                process.kill()
