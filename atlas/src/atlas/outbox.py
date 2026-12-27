"""Events about Atlas's own changes, which can't get lost (lesson 9.3).

    add_event(session, ...)      in the transaction that makes the change
    atlas relay                  copies committed events to a Redis stream

The event is a row in the same database as the change, so both are committed or neither is.
The relay publishes at least once: if it dies between sending and marking, it sends the event
again, with the same id. Events of one run arrive in the order they happened.

An entry in the stream has three fields: `id`, `type` and `data` (JSON).
"""

import json
import logging
import threading
from typing import Any

import redis
from sqlalchemy import Float, Select, cast, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from atlas.models import OutboxEvent

logger = logging.getLogger("atlas.outbox")

STREAM = "atlas:events:runs"
KEPT_IN_STREAM = 10_000
BATCH_SIZE = 100
POLL_SECONDS = 1.0


def add_event(session: Session, type_: str, data: dict[str, Any]) -> None:
    """Note an event in the caller's transaction. Nothing is sent here."""
    session.add(OutboxEvent(type=type_, data=data))


def publish_waiting(session_factory: sessionmaker[Session], client: redis.Redis) -> int:
    """Send the events that wait, oldest first; return how many were sent."""
    with session_factory() as session, session.begin():
        # Asks for the mark, not for "id greater than the last one": ids are given out when a
        # row is written, so a slow transaction can commit a smaller id later.
        # No SKIP LOCKED either: a second relay has to wait, or it would overtake this one.
        waiting = session.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.published_at.is_(None))
            .order_by(OutboxEvent.id)
            .limit(BATCH_SIZE)
            .with_for_update()
        ).all()
        for event in waiting:
            client.xadd(
                STREAM,
                {"id": str(event.key), "type": event.type, "data": json.dumps(event.data)},
                maxlen=KEPT_IN_STREAM,
                approximate=True,
            )
            event.published_at = func.now()
    return len(waiting)


def run_relay(
    session_factory: sessionmaker[Session],
    client: redis.Redis,
    stop: threading.Event,
    wait: float = POLL_SECONDS,
) -> None:
    while not stop.is_set():
        try:
            sent = publish_waiting(session_factory, client)
        except (redis.RedisError, OperationalError):
            # Nothing is lost: the events are still unmarked.
            logger.exception("couldn't publish events")
            sent = 0
        if sent:
            logger.info("events published", extra={"count": sent})
        if sent < BATCH_SIZE:
            stop.wait(wait)


def oldest_unpublished_seconds() -> Select[float | None]:
    """How long the oldest waiting event has waited; nothing at all if none does."""
    age = func.extract("epoch", func.now() - func.min(OutboxEvent.created_at))
    return select(cast(age, Float)).where(OutboxEvent.published_at.is_(None))
