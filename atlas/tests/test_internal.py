"""What Atlas tells its other services, and only them (lesson 9.5)."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from atlas.agent.runs import RunLimits, change_status, claim_run, create_run
from atlas.api.deps import get_settings
from atlas.config import ApiSettings
from atlas.models import OutboxEvent, User
from atlas.personal_data import delete_account
from tests.conftest import sign_up
from tests.test_agent_runs import add_issue

pytestmark = pytest.mark.anyio

TOKEN = "a-token-only-courier-knows-0123456789"
COURIER = {"Authorization": f"Bearer {TOKEN}"}
CONTRACT = Path(__file__).parents[2] / "courier" / "contract"


@pytest.fixture(autouse=True)
def with_a_token(api_app: FastAPI, api_settings: ApiSettings) -> None:
    settings = api_settings.model_copy(update={"courier_token": SecretStr(TOKEN)})
    api_app.dependency_overrides[get_settings] = lambda: settings


@pytest.fixture
async def run_id(async_session: AsyncSession) -> int:
    """A run whose brief waits for a person who wants to hear about it."""

    def add(session: Session) -> int:
        user_id, issue = add_issue(session)
        session.get_one(User, user_id).email_when_ready = True
        run = create_run(session, user_id, issue, RunLimits())
        session.flush()
        claim_run(session, run.id)
        assert change_status(session, run.id, "waiting_approval")
        return run.id

    return await async_session.run_sync(add)


async def ask(client: httpx.AsyncClient, run_id: int) -> httpx.Response:
    return await client.get(f"/internal/runs/{run_id}/recipient", headers=COURIER)


async def test_courier_learns_whom_to_write_to(client: httpx.AsyncClient, run_id: int) -> None:
    response = await ask(client, run_id)

    assert response.status_code == 200
    answer = response.json()
    assert (answer["run_id"], answer["status"]) == (run_id, "waiting_approval")
    assert "@" in answer["email"]


async def test_the_answer_and_the_event_look_as_promised(
    client: httpx.AsyncClient, async_session: AsyncSession, run_id: int
) -> None:
    """The same two files feed courier's tests. Change them, and you change a promise."""
    promised_answer = json.loads((CONTRACT / "recipient.json").read_text())
    promised_event = json.loads((CONTRACT / "event.json").read_text())

    answer = (await ask(client, run_id)).json()
    event = (await async_session.scalars(select(OutboxEvent))).one()

    def shape(values: dict[str, object]) -> dict[str, type]:
        return {name: type(value) for name, value in values.items()}

    assert shape(answer) == shape(promised_answer)
    assert event.type == promised_event["type"]
    assert shape(event.data) == shape(json.loads(promised_event["data"]))


async def test_who_didnt_ask_for_emails_gets_none(
    client: httpx.AsyncClient, async_session: AsyncSession, run_id: int
) -> None:
    user = (await async_session.scalars(select(User))).one()
    user.email_when_ready = False
    await async_session.flush()

    response = await ask(client, run_id)

    assert (response.status_code, response.json()["email"]) == (200, None)


async def test_the_address_is_only_given_out_while_the_brief_waits(
    client: httpx.AsyncClient, async_session: AsyncSession, run_id: int
) -> None:
    await async_session.run_sync(change_status, run_id, "rejected")

    answer = (await ask(client, run_id)).json()

    assert (answer["status"], answer["email"]) == ("rejected", None)


async def test_a_run_that_is_gone_has_its_own_code(
    client: httpx.AsyncClient, async_session: AsyncSession, run_id: int
) -> None:
    """Courier forgets the run then. A wrong address answers 404 too, with another code."""
    user = (await async_session.scalars(select(User))).one()
    await async_session.run_sync(delete_account, user.id)

    response = await ask(client, run_id)
    wrong_address = await client.get("/intern/runs/1/recipient", headers=COURIER)

    assert (response.status_code, response.json()["error"]["code"]) == (404, "run_not_found")
    assert wrong_address.status_code == 404
    assert wrong_address.json()["error"]["code"] != "run_not_found"


async def test_nobody_else_may_ask(client: httpx.AsyncClient, run_id: int) -> None:
    ada = await sign_up(client, "ada@example.com")
    url = f"/internal/runs/{run_id}/recipient"
    for headers in ({}, ada, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}):
        assert (await client.get(url, headers=headers)).status_code == 401


async def test_without_a_token_nobody_may(
    client: httpx.AsyncClient, api_app: FastAPI, api_settings: ApiSettings, run_id: int
) -> None:
    api_app.dependency_overrides[get_settings] = lambda: api_settings

    # Not 404: courier would take that for "the run is gone" and forget it.
    assert (await ask(client, run_id)).status_code == 401


async def test_emails_are_off_until_a_person_turns_them_on(client: httpx.AsyncClient) -> None:
    ada = await sign_up(client, "ada@example.com")
    assert (await client.get("/users/me", headers=ada)).json()["email_when_ready"] is False

    changed = await client.patch("/users/me", json={"email_when_ready": True}, headers=ada)

    assert changed.json()["email_when_ready"] is True
