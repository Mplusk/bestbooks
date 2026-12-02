"""Cross-process permits for connected provider work, independent of Redis delivery."""

import threading
from contextlib import contextmanager
from sqlalchemy import text
from .db import engine
from .adapters import ProviderError

_local = threading.BoundedSemaphore(2)


@contextmanager
def permit(maximum=2):
    if engine.dialect.name != "postgresql":
        if not _local.acquire(blocking=False):
            raise ProviderError("local_capacity")
        try:
            yield
        finally:
            _local.release()
        return
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        slot = next(
            (
                i
                for i in range(maximum)
                if conn.scalar(text("SELECT pg_try_advisory_lock(1928146031,:slot)"), {"slot": i})
            ),
            None,
        )
        if slot is None:
            raise ProviderError("local_capacity")
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(1928146031,:slot)"), {"slot": slot})
