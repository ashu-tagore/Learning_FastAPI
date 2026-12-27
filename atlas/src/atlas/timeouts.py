"""How long Atlas's connections may wait and run in Postgres (lesson 7.4).

lock_timeout ends a statement that has waited this long for a lock; statement_timeout ends
one that has taken this long altogether, waiting included. Postgres's default for both is
"forever", so one stuck session can hold up everything queued behind it.

Each constant is passed to create_engine as connect_args, so every connection starts with
its limits already set.
"""

import asyncio

from psycopg.errors import LockNotAvailable, QueryCanceled, SerializationFailure
from sqlalchemy.exc import OperationalError

# A person is waiting: better a quick "try again" than a page that hangs.
API_LIMITS = {"options": "-c lock_timeout=3s -c statement_timeout=10s"}
# connect_timeout is in seconds, for a replica that is gone without refusing connections:
# the main database is there to answer instead (lesson 7.5).
REPLICA_LIMITS = {**API_LIMITS, "connect_timeout": "2"}
# Nobody is waiting, and re-indexing a large repository takes a while.
WORKER_LIMITS = {"options": "-c lock_timeout=10s -c statement_timeout=5min"}
# A waiting migration blocks every query that arrives after it, so it must give up sooner
# than the API does: requests queued behind it are then late, not refused. No statement
# limit, because building an index on a large table can rightly take many minutes.
MIGRATION_LIMITS = {"options": "-c lock_timeout=2s"}


# asyncio itself keeps no hold on a task, so one that nobody waits for could vanish half done.
_stopping: set[asyncio.Task[None]] = set()


def stop_without_waiting(task: asyncio.Task[None]) -> None:
    """Cancel work on a database that has gone silent, without waiting for the end of it.

    The limits above are kept by Postgres, so a frozen one doesn't keep them. And cancelling
    takes ten seconds then: psycopg first asks the server, politely, to stop the query.
    """
    task.cancel()
    _stopping.add(task)
    task.add_done_callback(_stopping.discard)


def hit_lock_timeout(error: OperationalError) -> bool:
    return isinstance(error.orig, LockNotAvailable)


def is_worth_retrying(error: OperationalError) -> bool:
    """Did Postgres stop a statement that would probably work if tried again?

    One of the limits above, or SerializationFailure: on a replica, a query that stood in
    the way of applying the main database's changes for too long (lesson 7.5).
    """
    return isinstance(error.orig, LockNotAvailable | QueryCanceled | SerializationFailure)
