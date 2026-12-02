from alembic import context
from bookfactory.db import Base, engine
from bookfactory import main  # noqa: F401 — register the complete application schema

with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()

