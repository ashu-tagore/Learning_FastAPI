"""Slow and broken dependencies (lesson 7.9): the trouble stays where it started."""

import re
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from atlas import github_oauth
from atlas.api.deps import get_embedder, get_replica_session
from atlas.api.guard import Guard
from atlas.llm import ChatRequest, LLMError, user
from atlas.llm.ollama import OllamaChat, OllamaEmbeddings
from tests.conftest import FakeClock, browser
from tests.fake_llm import FakeEmbeddings
from tests.test_api_github import start_sign_in

pytestmark = pytest.mark.anyio

ATLAS = Path(__file__).parent.parent


class FrozenEmbeddings(FakeEmbeddings):
    """A model server that accepts every request and answers none, until released."""

    def __init__(self) -> None:
        super().__init__()
        self.released = threading.Event()

    def embed(self, texts: list[str], purpose: str) -> list[list[float]]:
        # The limit only matters if a test fails: threads can't be killed.
        self.released.wait(timeout=10)
        raise LLMError("cannot reach Ollama: timed out")


@pytest.fixture
def frozen(api_app: FastAPI, engine: Engine) -> Iterator[FrozenEmbeddings]:
    embedder = FrozenEmbeddings()
    api_app.dependency_overrides[get_embedder] = lambda: embedder

    async def own_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(create_async_engine(engine.url, poolclass=NullPool)) as session:
            yield session

    # The searches run at the same time, which the test's one shared session can't.
    api_app.dependency_overrides[get_replica_session] = own_session
    yield embedder
    embedder.released.set()


def broken() -> str:
    raise LLMError("cannot reach Ollama")


def working() -> str:
    return "answer"


async def fail_times(guard: Guard, times: int) -> None:
    for _ in range(times):
        with pytest.raises(LLMError, match="cannot reach"):
            await guard.run(broken)


# ---------- Isolation ----------


async def test_a_frozen_model_server_does_not_stop_logins(
    client: httpx.AsyncClient, frozen: FrozenEmbeddings
) -> None:
    account = {"email": "ada@example.com", "password": "a-long-password"}
    await client.post("/auth/register", json=account)
    form = {"username": account["email"], "password": account["password"]}

    async with anyio.create_task_group() as searches:
        # More than the 40 threads the application shares.
        for number in range(45):
            searches.start_soon(search, client, f"engine {number}")
        await anyio.sleep(0.2)

        with anyio.fail_after(3):
            response = await client.post("/auth/login", data=form)
        frozen.released.set()

    assert response.status_code == 200


async def search(client: httpx.AsyncClient, words: str) -> None:
    response = await client.get("/search", params={"q": words})
    assert response.headers["X-Search-Mode"] == "keyword"


async def test_a_full_guard_refuses_after_a_short_wait() -> None:
    guard = Guard("test", max_calls=1, max_wait=0.05)
    release = threading.Event()

    async with anyio.create_task_group() as calls:
        calls.start_soon(guard.run, release.wait, 10)
        await anyio.sleep(0.05)
        with pytest.raises(LLMError, match="test is busy"):
            await guard.run(working)
        release.set()

    assert await guard.run(working) == "answer"


# ---------- Circuit breaker ----------


async def test_after_repeated_failures_the_dependency_is_left_alone(clock: FakeClock) -> None:
    guard = Guard("test", max_failures=3, pause_seconds=30, clock=clock)
    await fail_times(guard, 3)

    with pytest.raises(LLMError, match="paused"):
        await guard.run(working)

    clock.advance(31)
    assert await guard.run(working) == "answer"
    assert await guard.run(working) == "answer"


async def test_one_failed_trial_starts_the_pause_again(clock: FakeClock) -> None:
    guard = Guard("test", max_failures=3, pause_seconds=30, clock=clock)
    await fail_times(guard, 3)

    clock.advance(31)
    await fail_times(guard, 1)

    with pytest.raises(LLMError, match="paused"):
        await guard.run(working)


async def test_only_one_caller_tries_a_paused_dependency(clock: FakeClock) -> None:
    guard = Guard("test", max_failures=3, pause_seconds=30, clock=clock)
    await fail_times(guard, 3)
    clock.advance(31)
    release = threading.Event()

    async with anyio.create_task_group() as calls:
        calls.start_soon(guard.run, release.wait, 10)
        await anyio.sleep(0.05)
        with pytest.raises(LLMError, match="paused"):
            await guard.run(working)
        release.set()


async def test_a_success_forgets_earlier_failures() -> None:
    guard = Guard("test", max_failures=3)
    for _ in range(3):
        await fail_times(guard, 2)
        assert await guard.run(working) == "answer"


async def test_a_reader_who_leaves_gives_the_slot_back() -> None:
    guard = Guard("test", max_calls=1, max_wait=0.05)

    answer = guard.stream(iter(["one", "two"]))
    assert await anext(answer) == "one"
    await answer.aclose()

    assert [item async for item in guard.stream(iter(["one", "two"]))] == ["one", "two"]


# ---------- Timeouts and retries ----------


class Recorder(httpx.BaseTransport):
    """Fails every request the same way, and remembers what each one was allowed to take."""

    def __init__(self, error: httpx.TransportError) -> None:
        self.error = error
        self.timeouts: list[dict[str, float]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.timeouts.append(request.extensions["timeout"])
        raise self.error


def test_a_search_waits_seconds_for_its_embedding_and_a_batch_minutes() -> None:
    server = Recorder(httpx.ReadTimeout("timed out"))
    embeddings = OllamaEmbeddings(transport=server)

    for purpose in ("query", "document"):
        with pytest.raises(LLMError, match="timed out"):
            embeddings.embed(["early stopping"], purpose)

    query, document = server.timeouts
    assert query["read"] == 5
    assert document["read"] == 300
    assert document["connect"] == 5


@pytest.mark.parametrize(
    ("error", "attempts"), [(httpx.ReadTimeout("slow"), 1), (httpx.ConnectError("refused"), 3)]
)
def test_a_timeout_is_not_retried_but_a_refused_connection_is(
    error: httpx.TransportError, attempts: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("atlas.llm.ollama.time.sleep", lambda seconds: None)
    server = Recorder(error)

    with pytest.raises(LLMError):
        OllamaChat("qwen3:1.7b", transport=server).complete(ChatRequest(messages=[user("hello")]))

    assert len(server.timeouts) == attempts


class DrippingGitHub(httpx.AsyncBaseTransport):
    """Sends a byte every 50 ms: never silent for long, and never finished."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=self.drip())

    async def drip(self) -> AsyncIterator[bytes]:
        for _ in range(60):
            await anyio.sleep(0.05)
            yield b" "


class UnreachableGitHub(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")


@pytest.mark.parametrize("transport", [DrippingGitHub(), UnreachableGitHub()])
async def test_sign_in_gives_up_on_a_sick_github(
    transport: httpx.AsyncBaseTransport, api_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github_oauth, "SIGN_IN_SECONDS", 0.3)
    api_app.state.github_transport = transport
    async with browser(api_app) as client:
        _, state = await start_sign_in(client)
        started = time.perf_counter()
        response = await client.get("/auth/github/callback", params={"code": "c", "state": state})

    assert time.perf_counter() - started < 2
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "github_sign_in_failed"


# ---------- Shutdown ----------


def test_docker_waits_longer_than_the_api_does() -> None:
    """If Docker's patience ends first, it kills the answers that Uvicorn is waiting for."""
    uvicorn_seconds = number_in("Dockerfile", r'"--timeout-graceful-shutdown", "(\d+)"')
    docker_seconds = number_in(
        "compose.yml", r"\n  api:\n(?:    .*\n)*?    stop_grace_period: (\d+)s"
    )

    assert uvicorn_seconds < docker_seconds


# ---------- Crashes ----------


def test_everything_atlas_needs_comes_back_after_a_crash() -> None:
    """Without a restart policy, a crash is the end: nobody is there to start it again."""
    compose = (ATLAS / "compose.yml").read_text(encoding="utf-8")
    services = dict(re.findall(r"(?m)^  ([a-z-]+):\n((?:(?:    .*)?\n)+)", compose))
    needed = {name for name, body in services.items() if '["app"' in body} | {"db", "redis"}
    needed.remove("migrate")  # it ends, and a failed migration needs a person

    fragile = {name for name in needed if "<<: *after-a-crash" not in services[name]}

    assert {"api", "worker", "scheduler", "notifier", "pgbouncer", "db-replica"} <= needed
    assert fragile == set()


def number_in(file: str, pattern: str) -> int:
    match = re.search(pattern, (ATLAS / file).read_text(encoding="utf-8"))
    assert match is not None, f"{pattern} not found in {file}"
    return int(match[1])
