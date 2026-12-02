#!/usr/bin/env python3
"""Exercise migrator privileges in a transaction which is always rolled back."""

import os
from sqlalchemy import create_engine, text

if any(name in os.environ for name in ("POSTGRES_PASSWORD", "APP_SECRET", "SMTP_PASSWORD")):
    raise SystemExit("Unnecessary secret leaked into migration container")
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as conn:
    tx = conn.begin()
    try:
        role = conn.execute(
            text("""SELECT current_user, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls
          FROM pg_roles WHERE rolname=current_user""")
        ).one()
        if role[0] != "bestbooks_migrator" or any(role[1:]):
            raise SystemExit("Migration role has excessive privileges")
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        conn.execute(text("CREATE TABLE public._bookfactory_grant_probe (id integer primary key)"))
        granted = conn.execute(
            text("SELECT has_table_privilege(:role, :table_name, :permission)"),
            dict(
                role="bestbooks_runtime",
                table_name="public._bookfactory_grant_probe",
                permission="INSERT",
            ),
        ).scalar_one()
        if not granted:
            raise SystemExit("Default privileges do not grant writes to runtime")
    finally:
        tx.rollback()
print("Migration role and future table grants verified")
