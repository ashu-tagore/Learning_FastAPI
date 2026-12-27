"""Work that requests no longer do (lesson 7.12).

These tests count work instead of timing it. A time depends on what else the machine is
doing, so a test of it fails at random; the number of queries or model calls doesn't.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.deps import get_embedder
from atlas.llm import LLMError
from atlas.models import Issue, Label, Repo
from tests.fake_llm import FakeEmbeddings
from tests.test_api_resources import index_sample


class WatchedEmbeddings(FakeEmbeddings):
    """Counts its calls, notes whether a transaction was open, and can be switched off."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__()
        self.session = session
        self.transaction_was_open: list[bool] = []
        self.is_down = False

    def embed(self, texts: list[str], purpose: str) -> list[list[float]]:
        self.transaction_was_open.append(self.session.in_transaction())
        if self.is_down:
            raise LLMError("cannot reach Ollama")
        return super().embed(texts, purpose)


@pytest.fixture
def embedder(api_app: FastAPI, async_session: AsyncSession) -> WatchedEmbeddings:
    embedder = WatchedEmbeddings(async_session)
    api_app.dependency_overrides[get_embedder] = lambda: embedder
    return embedder


@pytest.mark.anyio
async def test_a_cached_search_does_not_ask_the_model(
    client: httpx.AsyncClient,
    async_session: AsyncSession,
    sample_repo: Path,
    embedder: WatchedEmbeddings,
) -> None:
    await index_sample(async_session, sample_repo)

    first = await client.get("/search", params={"q": "accuracy"})
    second = await client.get("/search", params={"q": "accuracy"})

    assert [first.headers["X-Cache"], second.headers["X-Cache"]] == ["miss", "hit"]
    assert second.headers["X-Search-Mode"] == "hybrid"
    assert second.json() == first.json()
    assert len(embedder.transaction_was_open) == 1


@pytest.mark.anyio
async def test_no_database_connection_is_held_while_the_model_works(
    client: httpx.AsyncClient,
    async_session: AsyncSession,
    sample_repo: Path,
    embedder: WatchedEmbeddings,
) -> None:
    await index_sample(async_session, sample_repo)

    await client.get("/search", params={"q": "accuracy"})

    assert embedder.transaction_was_open == [False]


@pytest.mark.anyio
async def test_a_keyword_fallback_is_forgotten_when_the_model_is_back(
    client: httpx.AsyncClient,
    async_session: AsyncSession,
    sample_repo: Path,
    embedder: WatchedEmbeddings,
) -> None:
    await index_sample(async_session, sample_repo)

    embedder.is_down = True
    during_outage = await client.get("/search", params={"q": "accuracy"})
    embedder.is_down = False
    afterwards = await client.get("/search", params={"q": "accuracy"})

    modes = [r.headers["X-Search-Mode"] for r in (during_outage, afterwards)]
    assert modes == ["keyword", "hybrid"]
    assert afterwards.headers["X-Cache"] == "miss"


@pytest.fixture
def statements(engine: Engine) -> Iterator[list[str]]:
    """Every SELECT sent to the database while the test runs."""
    seen: list[str] = []

    def note(connection: object, cursor: object, statement: str, *rest: object) -> None:
        if statement.startswith("SELECT"):
            seen.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    yield seen
    event.remove(Engine, "before_cursor_execute", note)


@pytest.mark.anyio
async def test_the_issue_list_takes_two_queries_however_long_it_is(
    client: httpx.AsyncClient, async_session: AsyncSession, statements: list[str]
) -> None:
    repo = Repo(full_name="pytorch/ignite")
    async_session.add(repo)
    await async_session.flush()
    label = Label(repo_id=repo.id, name="bug")
    async_session.add(label)
    for number in range(1, 21):
        async_session.add(
            Issue(
                repo_id=repo.id,
                number=number,
                title="Title",
                url="https://github.com/pytorch/ignite/issues/1",
                author="somebody",
                comments=0,
                created_at=datetime(2026, 11, 1, tzinfo=UTC),
                labels=[label],
            )
        )
    await async_session.commit()
    async_session.expunge_all()
    statements.clear()

    items = (await client.get("/issues")).json()["items"]

    assert len(items) == 20
    assert items[0]["repo"] == "pytorch/ignite"
    assert len(statements) == 2, "the issues with their repository, then their labels"
