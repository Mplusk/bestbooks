"""Helpers for exercising historical migrations in disposable test schemas."""

import re

from sqlalchemy import inspect


def drop_empty_semantic_carry_journal(connection, schema):
    """Remove a newer empty FK dependent before testing an older migration.

    The fixture's metadata represents the latest schema. These migration
    tests deliberately reconstruct an earlier schema and must never drop
    application data or an object in a different PostgreSQL schema.
    """
    if connection.dialect.name == 'postgresql':
        assert isinstance(schema, str) and re.fullmatch(r'bf_(?:test|domain)_[0-9a-f]{32}', schema)
    else:
        assert connection.dialect.name == 'sqlite' and schema is None
    if not inspect(connection).has_table('semantic_auto_carry_attempts', schema=schema):
        return
    qualified = ('%s.' % connection.dialect.identifier_preparer.quote_schema(schema)) if schema else ''
    table = qualified + connection.dialect.identifier_preparer.quote('semantic_auto_carry_attempts')
    assert connection.exec_driver_sql(f'SELECT COUNT(*) FROM {table}').scalar_one() == 0
    connection.exec_driver_sql(f'DROP TABLE {table}')
