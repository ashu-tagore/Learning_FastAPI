"""Which reads go to the replica, and what happens without one (lesson 7.5)."""

import logging
from collections.abc import Iterator
from contextlib import asynccontextmanager

import pytest
from fastapi import Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from psycopg.errors import SerializationFailure, UndefinedTable
from sqlalchemy import text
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
