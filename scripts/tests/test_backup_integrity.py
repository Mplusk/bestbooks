import hashlib
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backup_integrity import SCAN, compare_tables, read_tables, restored_tables


class IntegrityTests(unittest.TestCase):
    def test_empty_and_duplicate_rows_count(self):
        row = "01" * 32
        tables = read_tables(iter(["TABLE 61", row, row, "TABLE 62", "END 2"]).__next__)
        self.assertEqual(tables["a"], {"rows": 2, "sha256": hashlib.sha256(bytes.fromhex(row * 2)).hexdigest()})
        self.assertEqual(tables["b"]["rows"], 0)
        for altered in ({}, {"a": tables["a"]}, {**tables, "a": {**tables["a"], "sha256": row}},
                        {**tables, "b": {**tables["b"], "rows": False}}):
            with self.assertRaises(ValueError):
                compare_tables(altered, tables)

    def test_broken_stream(self):
        for stream in ([""], ["TABLE 61", "END 0"], ["TABLE 61", "TABLE 61"], ["TABLE 61", "bad"]):
            with self.assertRaises(ValueError):
                read_tables(iter(stream).__next__)


def postgres_drill(container):
    """CI only. Work exclusively in newly created disposable databases."""
    source, target = "bf_integrity_source", "bf_integrity_target"

    def docker(*args, **kwargs):
        return subprocess.run(["docker", "exec", "-i", container, *args], check=True, **kwargs)

    def sql(db, statement):
        docker("psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "bestbooks", "-d", db, "-c", statement)

    created = []
    try:
        for db in (source, target):
            docker("createdb", "-U", "bestbooks", db)
            created.append(db)
        sql(source, """CREATE TABLE "Empty table"(x int);
            CREATE TABLE evidence(payload json, created timestamptz);
            INSERT INTO evidence VALUES ('{"nested":{"quote":"слово"}}', now());""")
        with subprocess.Popen(["docker", "exec", "-i", container, "psql", "-X", "-qAt",
                               "-v", "ON_ERROR_STOP=1", "-U", "bestbooks", "-d", source],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as session:
            session.stdin.write("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();\n")
            session.stdin.flush()
            snapshot = session.stdout.readline().strip()
            sql(source, "INSERT INTO evidence VALUES (NULL, now())")
            session.stdin.write(SCAN)
            session.stdin.flush()
            expected = read_tables(lambda: session.stdout.readline().rstrip("\n"))
            dump = docker("pg_dump", "-U", "bestbooks", "-d", source, "-Fc",
                          "--snapshot", snapshot, stdout=subprocess.PIPE).stdout
            session.stdin.close()
            if session.wait():
                raise RuntimeError("Snapshot scan failed")
        docker("pg_restore", "--exit-on-error", "-U", "bestbooks", "-d", target, input=dump)
        compare_tables(expected, restored_tables(container, target))
        if expected["evidence"]["rows"] != 1:
            raise AssertionError("Concurrent insert leaked into snapshot")
        for mutation in ("UPDATE evidence SET payload = '{}'", "DELETE FROM evidence",
                         'DROP TABLE "Empty table"'):
            before = restored_tables(container, target)
            sql(target, mutation)
            with unittest.TestCase().assertRaises(ValueError):
                compare_tables(before, restored_tables(container, target))
    finally:
        for db in created:
            docker("dropdb", "-U", "bestbooks", db)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--postgres-ci":
        postgres_drill(sys.argv[2])
    else:
        unittest.main()
