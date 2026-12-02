from alembic import context
from bookfactory.db import Base, engine
from bookfactory import main  # noqa: F401 — register the complete application schema


def visible(obj, name, type_, reflected, compare_to):
    if name in {"search_vector", "ix_revision_search_vector"} and reflected and compare_to is None:
        return False
    return True


with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, include_object=visible)
    with context.begin_transaction():
        context.run_migrations()
