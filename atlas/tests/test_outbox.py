"""An event exists exactly when the change it tells about does (lesson 9.3)."""

import json
import threading
from collections.abc import Iterator
from datetime import timedelta
from typing import cast

import pytest
import redis
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.runs import RunLimits, change_status, create_run
from atlas.events import Entry
from atlas.models import AgentRun, OutboxEvent
from atlas.outbox import STREAM, add_event, publish_waiting, run_relay
from atlas.personal_data import apply_retention
from atlas.queue import RedisQueue, as_text
from tests.test_agent_runs import add_issue


@pytest.fixture
def client(queue: RedisQueue) -> Iterator[redis.Redis]:
    queue.client.delete(STREAM)
    yield queue.client
    queue.client.delete(STREAM)


@pytest.fixture
def factory(engine: Engine) -> Iterator[sessionmaker[Session]]:
    """Sessions that really commit: here it matters what other connections can see."""
    make = sessionmaker(engine)
    yield make
    with make() as session, session.begin():
        session.execute(delete(OutboxEvent))


def published(client: redis.Redis) -> list[dict[str, str]]:
    entries = cast(list[Entry], client.xrange(STREAM))
    return [
        {as_text(name): as_text(value) for name, value in fields.items()} for _, fields in entries
    ]


def numbers(client: redis.Redis) -> list[int]:
    return [json.loads(event["data"])["n"] for event in published(client)]


def add_numbers(factory: sessionmaker[Session], *values: int) -> None:
    with factory() as session, session.begin():
        for value in values:
            add_event(session, "test", {"n": value})


# ---------- The change and its event ----------


def start_run(session: Session) -> int:
    user_id, issue = add_issue(session)
    run = create_run(session, user_id, issue, RunLimits())
    session.flush()
    return run.id


def test_a_change_of_status_leaves_an_event(session: Session) -> None:
    run_id = start_run(session)

    assert change_status(session, run_id, "cancelled")

    event = session.scalars(select(OutboxEvent)).one()
    assert event.type == "run.status_changed"
    assert event.data == {"run_id": run_id, "status": "cancelled"}
    assert event.published_at is None


def test_a_refused_change_leaves_none(session: Session) -> None:
    run_id = start_run(session)

    assert not change_status(session, run_id, "done")

    assert session.scalar(select(func.count()).select_from(OutboxEvent)) == 0


def test_a_change_that_is_undone_takes_its_event_with_it(session: Session) -> None:
    run_id = start_run(session)

    with session.begin_nested() as transaction:
        change_status(session, run_id, "cancelled")
        transaction.rollback()

    assert session.get_one(AgentRun, run_id).status == "queued"
    assert session.scalar(select(func.count()).select_from(OutboxEvent)) == 0


# ---------- The relay ----------


def test_events_are_published_once_and_in_order(
    factory: sessionmaker[Session], client: redis.Redis
) -> None:
    add_numbers(factory, 1, 2, 3)

    assert publish_waiting(factory, client) == 3
    assert publish_waiting(factory, client) == 0

    assert numbers(client) == [1, 2, 3]
    assert len({event["id"] for event in published(client)}) == 3
    assert {event["type"] for event in published(client)} == {"test"}


def test_an_event_committed_late_is_not_missed(
    engine: Engine, factory: sessionmaker[Session], client: redis.Redis
) -> None:
    """Numbers are given out when a row is written, not when it is committed."""
    with Session(engine) as slow:
        add_event(slow, "test", {"n": 1})
        slow.flush()
        add_numbers(factory, 2)
        assert publish_waiting(factory, client) == 1

        slow.commit()

    assert publish_waiting(factory, client) == 1
    assert numbers(client) == [2, 1]


def test_without_redis_events_wait(factory: sessionmaker[Session], client: redis.Redis) -> None:
    add_numbers(factory, 1)
    nobody_there = redis.Redis(port=1, socket_connect_timeout=1)

    with pytest.raises(redis.ConnectionError):
        publish_waiting(factory, nobody_there)

    assert publish_waiting(factory, client) == 1
    assert numbers(client) == [1]


class CrashesAfterSending:
    def __init__(self, client: redis.Redis) -> None:
        self.client = client

    def xadd(self, *args: object, **options: object) -> None:
        self.client.xadd(*args, **options)  # type: ignore[arg-type]
        raise ConnectionResetError("the relay dies here")


def test_a_relay_that_dies_after_sending_sends_the_same_event_again(
    factory: sessionmaker[Session], client: redis.Redis
) -> None:
    add_numbers(factory, 1)

    with pytest.raises(ConnectionResetError):
        publish_waiting(factory, CrashesAfterSending(client))  # type: ignore[arg-type]
    publish_waiting(factory, client)

    first, second = published(client)
    assert first == second, "a consumer recognises the copy by its id"


def test_two_relays_neither_repeat_nor_reorder(
    factory: sessionmaker[Session], client: redis.Redis
) -> None:
    add_numbers(factory, *range(300))
    stop = threading.Event()
    relays = [
        threading.Thread(target=run_relay, args=[factory, client, stop], kwargs={"wait": 0.01})
        for _ in range(2)
    ]
    for relay in relays:
        relay.start()
    try:
        for _ in range(500):
            if client.xlen(STREAM) >= 300:
                break
            stop.wait(0.01)
    finally:
        stop.set()
        for relay in relays:
            relay.join(timeout=10)

    assert numbers(client) == list(range(300))


# ---------- Afterwards ----------


def test_published_events_are_deleted_after_a_week_waiting_ones_never(
    factory: sessionmaker[Session], client: redis.Redis
) -> None:
    add_numbers(factory, 1)
    publish_waiting(factory, client)
    add_numbers(factory, 2)
    with factory() as session, session.begin():
        now = session.scalar(select(func.now()))
        session.execute(text("UPDATE outbox SET created_at = now() - interval '30 days'"))
    assert now is not None

    assert apply_retention(factory, now=now + timedelta(days=6))["published events"] == 0
    assert apply_retention(factory, now=now + timedelta(days=8))["published events"] == 1

    with factory() as session:
        assert session.scalars(select(OutboxEvent)).one().data == {"n": 2}
