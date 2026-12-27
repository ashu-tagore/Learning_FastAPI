"""What courier has to do, and what it has done: one table in a database of its own.

An event is stored here before it is acknowledged, so from then on it can't get lost. Its id
is the key, so a copy changes nothing. No row says who the person is.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

import psycopg

TABLE = """
CREATE TABLE IF NOT EXISTS inbox (
    event_id        text PRIMARY KEY,
    run_id          bigint NOT NULL,
    attempts        integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    received_at     timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    outcome         text
);
CREATE INDEX IF NOT EXISTS inbox_to_do ON inbox (next_attempt_at) WHERE finished_at IS NULL;
"""

LONGEST_WAIT = timedelta(hours=1)
# A brief that waited this long has been found without an email.
GIVE_UP_AFTER = timedelta(days=1)
# Longer than Atlas can repeat an event: it keeps them for a week.
KEEP = timedelta(days=30)


@dataclass(frozen=True)
class Task:
    event_id: str
    run_id: int
    attempts: int


class Inbox:
    def __init__(self, database_url: str, first_wait: timedelta) -> None:
        self.database_url = database_url
        self.first_wait = first_wait
        with self._transaction() as db:
            # Two couriers that start together would both create the table, and one of them
            # would fail: IF NOT EXISTS doesn't see what isn't committed yet.
            db.execute("SELECT pg_advisory_xact_lock(hashtext('courier inbox'))")
            db.execute(TABLE)

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection]:
        """A new connection each time: a few a minute, and nothing to repair after a restart
        of the database."""
        with psycopg.connect(self.database_url, connect_timeout=5) as db:
            yield db

    def add(self, event_id: str, run_id: int) -> None:
        with self._transaction() as db:
            db.execute(
                "INSERT INTO inbox (event_id, run_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                [event_id, run_id],
            )

    def take(self) -> Task | None:
        """The next task that is due.

        Taking it already plans the next attempt. If this process dies, or fails, there's
        nothing left to do: the task is due again by itself.
        """
        with self._transaction() as db:
            row = db.execute(
                """
                UPDATE inbox
                SET attempts = attempts + 1,
                    next_attempt_at = now() + least(%s * power(2, attempts), %s)
                WHERE event_id = (
                    SELECT event_id FROM inbox
                    WHERE finished_at IS NULL AND next_attempt_at <= now()
                    ORDER BY next_attempt_at
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING event_id, run_id, attempts
                """,
                [self.first_wait, LONGEST_WAIT],
            ).fetchone()
        return Task(*row) if row else None

    def finish(self, task: Task, outcome: str) -> None:
        with self._transaction() as db:
            db.execute(
                "UPDATE inbox SET finished_at = now(), outcome = %s WHERE event_id = %s",
                [outcome, task.event_id],
            )

    def clean_up(self) -> None:
        with self._transaction() as db:
            db.execute(
                "UPDATE inbox SET finished_at = now(), outcome = 'gave up'"
                " WHERE finished_at IS NULL AND received_at < now() - %s",
                [GIVE_UP_AFTER],
            )
            db.execute("DELETE FROM inbox WHERE finished_at < now() - %s", [KEEP])
