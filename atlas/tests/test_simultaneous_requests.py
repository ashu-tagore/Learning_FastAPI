"""Requests that arrive at the same moment, each with a database connection of its own.

The other API tests share one connection and roll it back, so two requests never race there.
Here everything is really committed, and deleted again at the end.
"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.orm import Session

from atlas.api.app import create_app
from atlas.api.deps import get_queue
from atlas.config import ApiSettings
from atlas.models import Issue, IssueNote, RefreshToken, Repo, User
from tests.conftest import RecordingQueue, browser, sign_up

pytestmark = pytest.mark.anyio

EMAIL = "simultaneous@example.com"
REPO = "simultaneous/requests"


@pytest.fixture
async def racing_client(
    engine: Engine, api_settings: ApiSettings
) -> AsyncIterator[httpx.AsyncClient]:
    # Nothing listens there: limits fail open, and the jobs go to a recorder.
    app = create_app(api_settings.model_copy(update={"redis_url": "redis://127.0.0.1:1/0"}))
    app.dependency_overrides[get_queue] = RecordingQueue
    try:
        async with app.router.lifespan_context(app), browser(app) as client:
            yield client
    finally:
        with Session(engine) as session, session.begin():
            session.execute(delete(User).where(User.email == EMAIL))
            session.execute(delete(Repo).where(Repo.full_name == REPO))


async def test_a_refresh_token_works_once_even_for_simultaneous_requests(
    racing_client: httpx.AsyncClient, engine: Engine
) -> None:
    await sign_up(racing_client, EMAIL)
    login = await racing_client.post(
        "/auth/login", data={"username": EMAIL, "password": "a-long-password"}
    )
    body = {"refresh_token": login.json()["refresh_token"]}

    responses = await asyncio.gather(
        *(racing_client.post("/auth/refresh", json=body) for _ in range(4))
    )

    assert Counter(r.status_code for r in responses) == {200: 1, 401: 3}
    # The token came back after its use, so everybody is signed out, the winner too.
    with Session(engine) as session:
        still_valid = (
            select(func.count())
            .select_from(RefreshToken)
            .join(User, User.id == RefreshToken.user_id)
            .where(User.email == EMAIL, RefreshToken.revoked_at.is_(None))
        )
        assert session.scalar(still_valid) == 0


async def test_simultaneous_retries_with_one_key_create_one_note(
    racing_client: httpx.AsyncClient, engine: Engine
) -> None:
    headers = {**await sign_up(racing_client, EMAIL), "Idempotency-Key": "note-1"}
    with Session(engine) as session, session.begin():
        repo = Repo(full_name=REPO)
        session.add(repo)
        session.flush()
        issue = Issue(
            repo_id=repo.id,
            number=1,
            title="A race",
            url="https://example.com/1",
            author="ada",
            comments=0,
            created_at=func.now(),
        )
        session.add(issue)
        session.flush()
        path = f"/issues/{issue.id}/notes"

    responses = await asyncio.gather(
        *(racing_client.post(path, json={"body": "once"}, headers=headers) for _ in range(4))
    )

    assert [r.status_code for r in responses] == [201] * 4
    assert len({r.json()["id"] for r in responses}) == 1
    with Session(engine) as session:
        notes = select(func.count()).select_from(IssueNote).join(User).where(User.email == EMAIL)
        assert session.scalar(notes) == 1


async def test_a_repository_added_twice_at_once_is_a_conflict(
    racing_client: httpx.AsyncClient, engine: Engine
) -> None:
    headers = await sign_up(racing_client, EMAIL)
    with Session(engine) as session, session.begin():
        session.execute(update(User).where(User.email == EMAIL).values(role="admin"))

    responses = await asyncio.gather(
        *(racing_client.post("/repos", json={"full_name": REPO}, headers=headers) for _ in range(4))
    )

    assert Counter(r.status_code for r in responses) == {201: 1, 409: 3}
