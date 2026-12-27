"""Which reads go to the replica, and what happens without one (lesson 7.5)."""

import asyncio
import logging
import os
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager

import pytest
from fastapi import Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from psycopg.errors import SerializationFailure, UndefinedTable
from sqlalchemy import make_url, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import BaseRoute

from atlas.api.app import create_app
from atlas.api.deps import get_replica_session
from atlas.config import ApiSettings
from atlas.timeouts import is_worth_retrying


async def name_seen_by_replica_reads(settings: ApiSettings) -> str:
    """Start the API and ask the session its replica reads get what the connection is called.

    Tests have one database, so the "replica" is that database under another name: enough
    to see which of the two addresses a session used.
    """
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        open_session = asynccontextmanager(get_replica_session)
        async with open_session(Request({"type": "http", "app": app})) as session:
            assert isinstance(session, AsyncSession)
            assert not session.in_transaction()
            return str(await session.scalar(text("SHOW application_name")))


@pytest.mark.anyio
async def test_replica_reads_use_the_replica(api_settings: ApiSettings, engine: Engine) -> None:
    replica = f"{api_settings.database_url}?application_name=replica"
    settings = api_settings.model_copy(update={"replica_database_url": replica})

    assert await name_seen_by_replica_reads(settings) == "replica"


@pytest.mark.parametrize("unset", [None, ""])
@pytest.mark.anyio
async def test_without_a_replica_they_use_the_main_database(
    api_settings: ApiSettings, engine: Engine, unset: str | None
) -> None:
    main = f"{api_settings.database_url}?application_name=main"
    settings = api_settings.model_copy(update={"database_url": main, "replica_database_url": unset})

    assert await name_seen_by_replica_reads(settings) == "main"


@pytest.mark.anyio
async def test_an_unreachable_replica_is_skipped_and_logged(
    api_settings: ApiSettings, engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    main = f"{api_settings.database_url}?application_name=main"
    gone = "postgresql+psycopg://atlas:unused@localhost:1/atlas"
    settings = api_settings.model_copy(update={"database_url": main, "replica_database_url": gone})

    with caplog.at_level(logging.WARNING, logger="atlas.api"):
        assert await name_seen_by_replica_reads(settings) == "main"

    assert "replica unreachable" in caplog.text


class Wire:
    """A connection to Postgres that can go silent: open, but nothing comes back.

    That's what a frozen machine looks like, and it is worse than a refused connection.
    """

    def __init__(self) -> None:
        self.silent = asyncio.Event()

    async def connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        url = make_url(os.environ["TEST_DATABASE_URL"])
        from_postgres, to_postgres = await asyncio.open_connection(url.host, url.port or 5432)
        await asyncio.gather(self.pass_on(reader, to_postgres), self.pass_on(from_postgres, writer))

    async def pass_on(self, source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
        while data := await source.read(65536):
            if not self.silent.is_set():
                target.write(data)
        target.close()


@pytest.mark.anyio
async def test_a_replica_that_hangs_is_given_up_quickly_and_then_left_alone(
    api_settings: ApiSettings, engine: Engine
) -> None:
    wire = Wire()
    server = await asyncio.start_server(wire.connect, "127.0.0.1", 0)
    main = make_url(api_settings.database_url)
    port = server.sockets[0].getsockname()[1]
    through_wire = main.set(host="127.0.0.1", port=port, query={"application_name": "replica"})
    settings = api_settings.model_copy(
        update={
            "database_url": f"{api_settings.database_url}?application_name=main",
            "replica_database_url": through_wire.render_as_string(hide_password=False),
        }
    )
    app = create_app(settings)

    async def used_database() -> str:
        open_session = asynccontextmanager(get_replica_session)
        async with open_session(Request({"type": "http", "app": app})) as session:
            return str(await session.scalar(text("SHOW application_name")))

    async with app.router.lifespan_context(app):
        assert await used_database() == "replica"
        wire.silent.set()

        started = time.monotonic()
        assert await used_database() == "main"
        assert time.monotonic() - started < 3

        # Not even asked again for a while, although it would answer now.
        wire.silent.clear()
        assert await used_database() == "main"
        app.state.replica_paused_until = 0.0
        assert await used_database() == "replica"
    server.close()


@pytest.mark.anyio
async def test_a_busy_replica_is_waited_for(api_settings: ApiSettings, engine: Engine) -> None:
    """Its load is not passed on to the main database, which has the writes to do."""
    replica = f"{api_settings.database_url}?application_name=replica"
    app = create_app(api_settings.model_copy(update={"replica_database_url": replica}))

    async with app.router.lifespan_context(app):
        open_session = asynccontextmanager(get_replica_session)
        request = Request({"type": "http", "app": app})

        async def slow_read(seconds: float) -> str:
            async with open_session(request) as session:
                await session.execute(text("SELECT pg_sleep(:seconds)"), {"seconds": seconds})
                return str(await session.scalar(text("SHOW application_name")))

        # Three rounds for the pool's 15 connections: the last ones wait for 1.4 seconds.
        used = await asyncio.gather(*(slow_read(0.7) for _ in range(45)))

    assert set(used) == {"replica"}


def uses_replica(dependant: Dependant) -> bool:
    if dependant.call is get_replica_session:
        return True
    return any(uses_replica(inner) for inner in dependant.dependencies)


def api_routes(routes: list[BaseRoute]) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        # FastAPI keeps each included router whole, behind this attribute.
        elif included := getattr(route, "original_router", None):
            yield from api_routes(included.routes)


def test_only_routes_that_may_be_late_read_from_the_replica(api_settings: ApiSettings) -> None:
    """A list to change on purpose: a route added here shows users data that can be late."""
    app = create_app(api_settings)

    late = {route.path for route in api_routes(app.routes) if uses_replica(route.dependant)}

    assert late == {"/issues", "/search"}


def test_a_query_cancelled_by_replication_is_worth_retrying() -> None:
    cancelled = OperationalError("SELECT 1", {}, SerializationFailure())
    broken = OperationalError("SELECT 1", {}, UndefinedTable())

    assert is_worth_retrying(cancelled)
    assert not is_worth_retrying(broken)
