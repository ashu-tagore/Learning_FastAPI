"""How long Atlas's connections may wait and run in Postgres (lesson 7.4).

lock_timeout ends a statement that has waited this long for a lock; statement_timeout ends
one that has taken this long altogether, waiting included. Postgres's default for both is
"forever", so one stuck session can hold up everything queued behind it.

Each constant is passed to create_engine as connect_args, so every connection starts with
its limits already set.
"""

from psycopg.errors import LockNotAvailable, QueryCanceled
from sqlalchemy.exc import OperationalError

# A person is waiting: better a quick "try again" than a page that hangs.
API_LIMITS = {"options": "-c lock_timeout=3s -c statement_timeout=10s"}
# Nobody is waiting, and re-indexing a large repository takes a while.
WORKER_LIMITS = {"options": "-c lock_timeout=10s -c statement_timeout=5min"}
# A waiting migration blocks every query that arrives after it, so it must give up sooner
# than the API does: requests queued behind it are then late, not refused. No statement
# limit, because building an index on a large table can rightly take many minutes.
MIGRATION_LIMITS = {"options": "-c lock_timeout=2s"}


def hit_lock_timeout(error: OperationalError) -> bool:
    return isinstance(error.orig, LockNotAvailable)


def hit_time_limit(error: OperationalError) -> bool:
    """Did Postgres stop the statement because of one of the limits above?"""
    return isinstance(error.orig, LockNotAvailable | QueryCanceled)
