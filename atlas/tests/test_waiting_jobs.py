"""Background work that has stopped is noticed by the jobs that pile up (lesson 7.15)."""

import asyncio
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import get_session_factory
from atlas.models import Job, OutboxEvent, Repo

pytestmark = pytest.mark.anyio


def minutes_ago(minutes: float) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes)


async def add_job(session: AsyncSession, job: Job) -> None:
    repo = Repo(full_name="pytorch/ignite")
    session.add(repo)
    await session.flush()
    job.kind = "sync_issues"
    job.repo_id = repo.id
    session.add(job)
    await session.commit()


async def metric(client: httpx.AsyncClient, name: str) -> float:
    response = await client.get("/metrics")
    assert response.status_code == 200
    [line] = [line for line in response.text.splitlines() if line.startswith(f"{name} ")]
    return float(line.split()[1])


async def oldest_waiting_job(client: httpx.AsyncClient) -> float:
    return await metric(client, "atlas_oldest_waiting_job_seconds")


async def test_with_nothing_to_do_nothing_waits(client: httpx.AsyncClient) -> None:
    assert await oldest_waiting_job(client) == 0


async def test_a_job_nobody_takes_grows_old(
    client: httpx.AsyncClient, async_session: AsyncSession
) -> None:
    await add_job(async_session, Job(status="queued", created_at=minutes_ago(30)))

    assert await oldest_waiting_job(client) == pytest.approx(30 * 60, abs=5)


async def test_a_retry_that_isnt_due_yet_doesnt_wait(
    client: httpx.AsyncClient, async_session: AsyncSession
) -> None:
    retry = Job(status="queued", created_at=minutes_ago(30), due_at=minutes_ago(-10))
    await add_job(async_session, retry)

    assert await oldest_waiting_job(client) == 0


async def test_a_job_whose_worker_died_waits_once_its_lease_is_over(
    client: httpx.AsyncClient, async_session: AsyncSession
) -> None:
    abandoned = Job(status="running", created_at=minutes_ago(26), started_at=minutes_ago(25))
    await add_job(async_session, abandoned)

    assert await oldest_waiting_job(client) == pytest.approx(15 * 60, abs=5)


async def test_a_finished_job_doesnt_wait(
    client: httpx.AsyncClient, async_session: AsyncSession
) -> None:
    await add_job(async_session, Job(status="succeeded", created_at=minutes_ago(300)))

    assert await oldest_waiting_job(client) == 0


async def test_an_event_nobody_publishes_grows_old_too(
    client: httpx.AsyncClient, async_session: AsyncSession
) -> None:
    """Its relay has no address to ask either (lesson 9.3)."""
    async_session.add(OutboxEvent(type="test", data={}, created_at=minutes_ago(10)))
    async_session.add(
        OutboxEvent(type="test", data={}, created_at=minutes_ago(90), published_at=minutes_ago(89))
    )
    await async_session.commit()

    age = await metric(client, "atlas_oldest_waiting_event_seconds")
    assert age == pytest.approx(10 * 60, abs=5)


class FrozenSession:
    """A database that never answers, and isn't quick to notice that nobody waits any more."""

    async def scalar(self, statement: object) -> float:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(10)
        return 0.0


class BrokenSession:
    async def scalar(self, statement: object) -> float:
        raise OperationalError("SELECT", {}, ConnectionError("refused"))


@pytest.mark.parametrize("database", [FrozenSession, BrokenSession])
async def test_without_a_database_the_other_metrics_still_answer(
    client: httpx.AsyncClient, api_app: FastAPI, database: type
) -> None:
    @asynccontextmanager
    async def open_session() -> AsyncIterator[object]:
        yield database()

    api_app.dependency_overrides[get_session_factory] = lambda: open_session

    async with asyncio.timeout(4):  # Prometheus asks every five seconds
        assert math.isnan(await oldest_waiting_job(client))
