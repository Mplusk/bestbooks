"""PostgreSQL locking; no provider/model calls are made."""
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import text
from bookfactory import revalidation
from test_postgres_integration import postgres  # noqa:F401


def test_busy_configuration_lock_never_waits_or_suppresses_revalidation(postgres):
    with postgres() as owner:
        owner.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': 18695673560544068})
        def candidate():
            with postgres() as db:
                # The locked configuration must be rejected before attempting
                # to read any of the intentionally absent review inputs.
                return revalidation._routing_is_current(db, 'p', None, None, None)
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(candidate).result(timeout=3) is False
