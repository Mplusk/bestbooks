#!/usr/bin/env python3
"""Run within the API container to verify its database role is least-privileged."""

import os
from sqlalchemy import create_engine, text

if any(name in os.environ for name in ("POSTGRES_PASSWORD", "MIGRATION_DATABASE_URL")):
    raise SystemExit("Administrative database credentials leaked into runtime")
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as conn:
    role = conn.execute(
        text("""SELECT current_user, rolsuper, rolcreatedb, rolcreaterole,
      rolbypassrls, has_schema_privilege(current_user,:schema,:create),
      has_table_privilege(current_user,:migrations,:update)
      FROM pg_roles WHERE rolname=current_user"""),
        dict(schema="public", create="CREATE", migrations="alembic_version", update="UPDATE"),
    ).one()
    if role[0] != "bestbooks_runtime" or any(role[1:]):
        raise SystemExit("Runtime database role has excessive privileges")
    conn.execute(text("SELECT count(*) FROM literature_projects")).scalar_one()
    if not conn.execute(
        text("SELECT has_table_privilege(current_user, :table_name, :permission)"),
        dict(table_name="literature_projects", permission="INSERT"),
    ).scalar_one():
        raise SystemExit("Runtime role cannot write application tables")
print("Runtime database permissions verified")
