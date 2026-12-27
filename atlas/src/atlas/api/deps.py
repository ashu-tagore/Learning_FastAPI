"""Dependencies: things a route asks for by declaring a parameter, and FastAPI provides.

    async def read_me(user: CurrentUser) -> ...

FastAPI sees CurrentUser, runs get_current_user (which itself needs a session and the
settings), and passes the result in. Tests replace any of these with app.dependency_overrides.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import State

from atlas.api.errors import ApiError
from atlas.api.guard import Guard
from atlas.config import ApiSettings
from atlas.llm import ChatProvider, EmbeddingProvider
from atlas.models import User
from atlas.queue import JobQueue
from atlas.security import InvalidToken, decode_access_token
from atlas.snapshots import SnapshotStore
from atlas.timeouts import stop_without_waiting

logger = logging.getLogger("atlas.api")

# How long the replica may stay silent while somebody waits for it. One that hangs would
# otherwise hold every list and search for ever: found in the game day of lesson 7.15.
REPLICA_SILENCE = 1.0
# Then it is left alone for a while, or every request would wait that second again.
REPLICA_PAUSE = 30.0

# tokenUrl tells the interactive docs where to send the login form.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def get_settings(request: Request) -> ApiSettings:
    settings: ApiSettings = request.app.state.settings
    return settings


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One database session per request, always closed, even if the route raises."""
    async with request.app.state.session_factory() as session:
        yield session


async def get_replica_session(request: Request) -> AsyncIterator[AsyncSession]:
    """A session for reads that may be slightly late, on the replica (lesson 7.5).

    Only for data the user asking didn't just change: a write reaches the replica a moment
    after it is committed. If the replica doesn't answer, the main database does.
    """
    state = request.app.state
    session_factory = state.session_factory
    if state.replica_session_factory is not None and time.monotonic() >= state.replica_paused_until:
        if await replica_answers(state):
            session_factory = state.replica_session_factory
        else:
            logger.warning("replica unreachable; reading from the main database")
            state.replica_paused_until = time.monotonic() + REPLICA_PAUSE
    async with session_factory() as session:
        yield session


async def replica_answers(state: State) -> bool:
    async def connect() -> None:
        # Only a check, on a connection that goes straight back to the pool: a route may do
        # slow work before its first query (lesson 7.4).
        async with state.replica_session_factory() as session:
            await session.connection()
        state.replica_answered_at = time.monotonic()

    check = asyncio.create_task(connect())
    while not check.done():
        waiting_since = time.monotonic()
        await asyncio.wait({check}, timeout=REPLICA_SILENCE)
        # Under load, a request may wait long for a free connection. As long as others get
        # their answers, the replica is busy, not gone, and its load is not for the main one.
        others_got_answers = state.replica_answered_at >= waiting_since
        if not check.done() and not others_got_answers:
            stop_without_waiting(check)
            return False
    try:
        await check
    except OperationalError:
        return False
    return True


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    return factory


def get_queue(request: Request) -> JobQueue:
    queue: JobQueue = request.app.state.queue
    return queue


def get_embedder(request: Request) -> EmbeddingProvider:
    embedder: EmbeddingProvider = request.app.state.embedder
    return embedder


def get_chat(request: Request) -> ChatProvider:
    chat: ChatProvider = request.app.state.chat
    return chat


def get_embedding_guard(request: Request) -> Guard:
    guard: Guard = request.app.state.embedding_guard
    return guard


def get_chat_guard(request: Request) -> Guard:
    guard: Guard = request.app.state.chat_guard
    return guard


def get_snapshots(request: Request) -> SnapshotStore:
    snapshots: SnapshotStore = request.app.state.snapshots
    return snapshots


SettingsDep = Annotated[ApiSettings, Depends(get_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
SessionFactoryDep = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
ReplicaSessionDep = Annotated[AsyncSession, Depends(get_replica_session)]
QueueDep = Annotated[JobQueue, Depends(get_queue)]
SnapshotsDep = Annotated[SnapshotStore, Depends(get_snapshots)]
EmbedderDep = Annotated[EmbeddingProvider, Depends(get_embedder)]
EmbeddingGuardDep = Annotated[Guard, Depends(get_embedding_guard)]
ChatGuardDep = Annotated[Guard, Depends(get_chat_guard)]
ChatDep = Annotated[ChatProvider, Depends(get_chat)]


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    session: SessionDep,
    settings: SettingsDep,
) -> User:
    # One answer for every failure: callers learn nothing about why a token was rejected.
    not_authenticated = ApiError(
        status.HTTP_401_UNAUTHORIZED,
        "unauthorized",
        "Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        user_id = decode_access_token(token, settings.secret_key.get_secret_value())
    except InvalidToken:
        raise not_authenticated from None

    user = await session.get(User, user_id)
    if user is None:
        raise not_authenticated
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def require_admin(user: CurrentUser) -> User:
    is_admin = user.role == "admin"
    if not is_admin:
        raise ApiError(status.HTTP_403_FORBIDDEN, "admins_only", "Administrators only")
    return user


AdminUser = Annotated[User, Depends(require_admin)]
