"""Limits on waiting, and no transaction open during slow outside work (lesson 7.4)."""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from atlas import cli, gitrepo, storage
from atlas.api.app import create_app
from atlas.api.deps import get_chat, get_embedder, get_session
from atlas.api.limits import RateLimiter, ResponseCache
from atlas.config import ApiSettings
from atlas.embedding import embed_pending
from atlas.jobs import WorkerContext, run_job
from atlas.llm.ollama import OllamaChat
from atlas.models import Repo
from atlas.timeouts import API_LIMITS, MIGRATION_LIMITS, WORKER_LIMITS
from tests.conftest import sign_up
from tests.fake_llm import FakeEmbeddings, FakeOllama
from tests.test_ask import indexed  # noqa: F401
from tests.test_jobs import add_repo, queue_job


@pytest.fixture
def url(engine: Engine) -> str:
    return engine.url.render_as_string(hide_password=False)


@pytest.fixture
def locked_users(engine: Engine) -> Iterator[Connection]:
    """Another session holding the strongest lock on users, like a migration in progress."""
    with engine.connect() as connection:
        connection.execute(text("LOCK TABLE users IN ACCESS EXCLUSIVE MODE"))
        yield connection
        connection.rollback()


@pytest.mark.parametrize(
    ("limits", "lock_timeout", "statement_timeout"),
    [(API_LIMITS, "3s", "10s"), (WORKER_LIMITS, "10s", "5min"), (MIGRATION_LIMITS, "2s", "0")],
)
def test_postgres_accepts_the_limits(
    url: str, limits: dict[str, str], lock_timeout: str, statement_timeout: str
) -> None:
    with create_engine(url, connect_args=limits, poolclass=NullPool).connect() as connection:
        assert connection.scalar(text("SHOW lock_timeout")) == lock_timeout
        assert connection.scalar(text("SHOW statement_timeout")) == statement_timeout


@pytest.mark.anyio
async def test_the_api_connects_with_its_limits(api_settings: ApiSettings, engine: Engine) -> None:
    app = create_app(api_settings)
    async with app.router.lifespan_context(app), app.state.session_factory() as session:
        assert await session.scalar(text("SHOW lock_timeout")) == "3s"


@pytest.mark.parametrize(
    "limit", ["-c lock_timeout=50ms", "-c statement_timeout=50ms"], ids=["lock", "statement"]
)
@pytest.mark.anyio
async def test_a_request_that_waits_too_long_is_told_to_retry(
    api_settings: ApiSettings,
    url: str,
    locked_users: Connection,
    api_redis: tuple[RateLimiter, ResponseCache],
    limit: str,
) -> None:
    app = create_app(api_settings)
    app.state.limiter = api_redis[0]  # logging in is limited (lesson 7.10)
    impatient = create_async_engine(url, connect_args={"options": limit}, poolclass=NullPool)

    async def impatient_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(impatient) as session:
            yield session

    app.dependency_overrides[get_session] = impatient_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login = {"username": "ada@example.com", "password": "a-long-password"}
        response = await client.post("/auth/login", data=login)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_busy"
    assert response.headers["Retry-After"] == "1"
    assert "X-Request-ID" in response.headers


@pytest.mark.anyio
async def test_an_unreachable_database_is_still_an_error_not_a_busy_one(
    api_settings: ApiSettings,
) -> None:
    app = create_app(api_settings)
    # Port 1 refuses connections. Same exception class as a timeout, different cause.
    unreachable = create_async_engine(
        "postgresql+psycopg://atlas:unused@localhost:1/atlas", poolclass=NullPool
    )

    async def broken_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(unreachable) as session:
            yield session

    app.dependency_overrides[get_session] = broken_session
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login = {"username": "ada@example.com", "password": "a-long-password"}
        response = await client.post("/auth/login", data=login)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_server_error"


def busy(attempts_that_fail: int, error: OperationalError) -> tuple[list[str], object]:
    """A stand-in for Alembic's upgrade that can't get its lock the first few times."""
    calls: list[str] = []

    def upgrade(config: object, revision: str) -> None:
        calls.append(revision)
        if len(calls) <= attempts_that_fail:
            raise error

    return calls, upgrade


@pytest.fixture
def lock_error(url: str, locked_users: Connection) -> OperationalError:
    """The real error, from a real wait, so the test can't drift from what Postgres sends."""
    limits = {"options": "-c lock_timeout=10ms"}
    impatient = create_engine(url, connect_args=limits, poolclass=NullPool)
    with impatient.connect() as connection, pytest.raises(OperationalError) as caught:
        connection.execute(text("SELECT count(*) FROM users"))
    return caught.value


def test_a_migration_steps_aside_and_tries_again(
    monkeypatch: pytest.MonkeyPatch, lock_error: OperationalError, url: str
) -> None:
    calls, upgrade = busy(2, lock_error)
    pauses: list[float] = []
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr("atlas.cli.alembic_command.upgrade", upgrade)
    monkeypatch.setattr("atlas.cli.time.sleep", pauses.append)

    assert cli.main(["init-db"]) == 0
    assert len(calls) == 3
    assert pauses == [cli.MIGRATION_PAUSE_SECONDS] * 2


def test_a_migration_that_never_gets_its_lock_fails_clearly(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    lock_error: OperationalError,
    url: str,
) -> None:
    calls, upgrade = busy(1000, lock_error)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr("atlas.cli.alembic_command.upgrade", upgrade)
    monkeypatch.setattr("atlas.cli.time.sleep", lambda seconds: None)

    assert cli.main(["init-db"]) == 1
    assert len(calls) == cli.MIGRATION_ATTEMPTS
    assert "run init-db again" in capsys.readouterr().err


# ---------- No transaction open during slow outside work ----------


def test_git_runs_with_no_transaction_open(
    worker: WorkerContext, upstream: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_sessions: list[int] = []
    sessions: list[Session] = []
    make_session = worker.session_factory

    def remembering_factory() -> Session:
        sessions.append(make_session())
        return sessions[-1]

    real_fetch = gitrepo.clone_or_update

    def watched_fetch(repo_url: str, path: Path) -> str:
        open_sessions.append(sum(session.in_transaction() for session in sessions))
        return real_fetch(repo_url, path)

    worker.session_factory = remembering_factory  # type: ignore[assignment]
    monkeypatch.setattr("atlas.jobs.gitrepo.clone_or_update", watched_fetch)
    repo_id = add_repo(worker)

    assert run_job(worker, queue_job(worker, "sync_repo", repo_id)) == "succeeded"
    assert run_job(worker, queue_job(worker, "snapshot_repo", repo_id)) == "succeeded"
    assert open_sessions == [0, 0]


def test_embedding_runs_with_no_transaction_open(session: Session, sample_repo: Path) -> None:
    storage.index_folder(session, "pytorch/ignite", sample_repo)
    repo_id = session.query(Repo.id).scalar()
    sessions: list[Session] = []
    make_session = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")

    def remembering_factory() -> Session:
        sessions.append(make_session())
        return sessions[-1]

    class WatchedEmbeddings(FakeEmbeddings):
        def embed(self, texts: list[str], purpose: str) -> list[list[float]]:
            assert not any(opened.in_transaction() for opened in sessions)
            return super().embed(texts, purpose)

    summary = embed_pending(remembering_factory, WatchedEmbeddings(), repo_id)  # type: ignore[arg-type]

    assert (summary.embedded, summary.remaining) == (4, 0)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/ask", {"question": "def accuracy return"}),
        ("/explain", {"path": "ignite/engine/engine.py"}),
    ],
)
@pytest.mark.anyio
async def test_an_answer_is_written_with_no_transaction_open(
    client: httpx.AsyncClient,
    api_app: FastAPI,
    async_session: AsyncSession,
    fake_ollama: FakeOllama,
    indexed: None,  # noqa: F811
    path: str,
    body: dict[str, str],
) -> None:
    in_transaction: list[bool] = []

    class WatchedEmbeddings(FakeEmbeddings):
        def embed(self, texts: list[str], purpose: str) -> list[list[float]]:
            in_transaction.append(async_session.in_transaction())
            return super().embed(texts, purpose)

    def watched_model(request: httpx.Request) -> httpx.Response:
        in_transaction.append(async_session.in_transaction())
        return fake_ollama.handle(request)

    api_app.dependency_overrides[get_embedder] = WatchedEmbeddings
    api_app.dependency_overrides[get_chat] = lambda: OllamaChat(
        model="fake-chat", transport=httpx.MockTransport(watched_model)
    )
    fake_ollama.replies.append("It returns 1.0 [1].")
    headers = await sign_up(client, "ada@example.com")

    response = await client.post(path, json=body, headers=headers)

    assert "event: done" in response.text
    assert in_transaction and not any(in_transaction)
