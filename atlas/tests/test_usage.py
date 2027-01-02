"""What model calls cost a person, and the daily limit on it (lesson 8.3)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import anthropic
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.loop import advance
from atlas.agent.runs import change_status, claim_run
from atlas.api.deps import get_chat
from atlas.fit import score_user_issues
from atlas.llm.claude import ClaudeChat
from atlas.llm.ollama import OllamaChat
from atlas.llm.usage import CostUnknown, DailyLimitReached, check_spending, start_of_today
from atlas.models import LlmCall, User
from tests.conftest import sign_up
from tests.fake_llm import FakeOllama, asks_for
from tests.test_agent_runs import GO_ON, Boxes, add_issue, boxes, make_context, run_now, start_run  # noqa: F401
from tests.test_ask import ON_TOPIC, ask, indexed  # noqa: F401

LIMIT = Decimal("1.00")


def claude(model: str = "claude-opus-5-5") -> ClaudeChat:
    """Claude without a key and without a bill: no request may leave in these tests."""
    return ClaudeChat(model=model, client=anthropic.Anthropic(api_key="unused", max_retries=0))


def a_call(user_id: int | None, cost: str | None, **other: Any) -> LlmCall:
    values = {
        "provider": "anthropic",
        "model": "claude-opus-5-5",
        "purpose": "answer",
        "input_tokens": 1000,
        "output_tokens": 100,
        "latency_ms": 1.0,
        "stop_reason": "end",
    }
    price = None if cost is None else Decimal(cost)
    return LlmCall(user_id=user_id, cost_usd=price, **{**values, **other})


@pytest.fixture
def ada(session: Session) -> int:
    user = User(email="ada@example.com", password_hash="x")
    session.add(user)
    session.flush()
    return user.id


# ---------- The rule ----------


def test_the_call_after_the_limit_is_refused(session: Session, ada: int) -> None:
    session.add(a_call(ada, "0.999999"))
    session.flush()
    check_spending(session, claude(), ada, LIMIT)

    session.add(a_call(ada, "0.000001"))
    session.flush()
    with pytest.raises(DailyLimitReached, match="midnight UTC"):
        check_spending(session, claude(), ada, LIMIT)
    check_spending(session, claude(), ada, None)
    # A free model goes on answering.
    check_spending(session, OllamaChat("qwen3:1.7b"), ada, LIMIT)


def test_yesterday_and_other_people_dont_count(session: Session, ada: int) -> None:
    just_before_today = start_of_today() - timedelta(seconds=1)
    session.add_all([a_call(ada, "5", created_at=just_before_today), a_call(None, "5")])
    session.flush()

    check_spending(session, claude(), ada, LIMIT)


def test_with_a_limit_an_unknown_price_is_refused(session: Session, ada: int) -> None:
    with pytest.raises(CostUnknown, match="claude-of-tomorrow"):
        check_spending(session, claude("claude-of-tomorrow"), ada, LIMIT)
    check_spending(session, claude("claude-of-tomorrow"), ada, None)

    # The model has a price today, but something more expensive may have run before it.
    session.add_all([a_call(ada, None), a_call(ada, "0.01")])
    session.flush()
    with pytest.raises(CostUnknown):
        check_spending(session, claude(), ada, LIMIT)


# ---------- Questions ----------


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "body"),
    [("/ask", {"question": ON_TOPIC}), ("/explain", {"path": "ignite/metrics.py"})],
)
async def test_whoever_spent_todays_money_gets_no_answer(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    async_session: AsyncSession,
    indexed: None,  # noqa: F811
    path: str,
    body: dict[str, str],
) -> None:
    api_app.state.settings.daily_limit_usd = LIMIT
    api_app.dependency_overrides[get_chat] = claude
    ada = await sign_up(client, "ada@example.com")
    user = (await async_session.scalars(select(User))).one()
    async_session.add(a_call(user.id, "1.00"))
    await async_session.flush()

    response = await client.post(path, json=body, headers=ada)

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "daily_limit_reached"
    assert 0 < int(response.headers["Retry-After"]) <= 24 * 60 * 60


@pytest.mark.anyio
async def test_a_model_without_a_price_answers_503(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    indexed: None,  # noqa: F811
) -> None:
    api_app.state.settings.daily_limit_usd = LIMIT
    api_app.dependency_overrides[get_chat] = lambda: claude("claude-of-tomorrow")
    ada = await sign_up(client, "ada@example.com")

    response = await client.post("/ask", json={"question": ON_TOPIC}, headers=ada)

    assert (response.status_code, response.json()["error"]["code"]) == (503, "cost_unknown")


# ---------- Agent runs ----------


def test_a_run_pauses_at_the_limit_and_goes_on_the_next_day(
    session: Session,
    fake_ollama: FakeOllama,
    boxes: Boxes,  # noqa: F811
) -> None:
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    ctx = replace(make_context(factory, fake_ollama, boxes), daily_limit_usd=LIMIT)
    # Ollama's replies, sold as Claude's.
    ctx.chat.provider, ctx.chat.model = "anthropic", "claude-opus-5-5"
    run_id = start_run(session)
    user_id = session.scalar(select(User.id).where(User.email == "agent@example.com"))
    call = a_call(user_id, "1.00")
    session.add(call)
    session.flush()

    claim_run(session)
    advance(ctx, run_id, GO_ON)

    run = run_now(session, run_id)
    assert run.status == "paused"
    assert run.reason is not None and "$1.00 is used up" in run.reason
    assert fake_ollama.requests == []

    call.created_at = datetime.now(UTC) - timedelta(days=1)
    session.flush()
    fake_ollama.replies.append(
        asks_for(
            ("report_not_actionable", {"reason": "This is how the documentation describes it."})
        )
    )
    change_status(session, run_id, "queued")
    claim_run(session)
    advance(ctx, run_id, GO_ON)
    assert run_now(session, run_id).status == "not_actionable"


def test_scoring_in_the_background_stops_at_the_limit(
    session: Session, fake_ollama: FakeOllama
) -> None:
    user_id, _ = add_issue(session)
    learner = session.get_one(User, user_id)
    learner.skills_profile = "Python"
    session.add(a_call(user_id, "1.00"))
    session.flush()

    summary = score_user_issues(session, claude(), learner, "pytorch/ignite", daily_limit_usd=LIMIT)

    assert (summary.scored, summary.remaining, summary.limit_reached) == (0, 1, True)


# ---------- The usage page ----------


@pytest.mark.anyio
async def test_usage_is_mine_per_day_and_feature(
    client: httpx.AsyncClient, async_session: AsyncSession
) -> None:
    ada = await sign_up(client, "ada@example.com")
    bob = await sign_up(client, "bob@example.com")
    user_id = await async_session.scalar(select(User.id).where(User.email == "ada@example.com"))
    assert user_id is not None
    today = start_of_today()
    async_session.add_all(
        [
            a_call(user_id, "0.10"),
            a_call(user_id, "0.20"),
            a_call(user_id, None, purpose="agent"),
            a_call(user_id, "0.50", created_at=today - timedelta(seconds=1)),
            a_call(user_id, "9", created_at=today - timedelta(days=1, seconds=1)),
        ]
    )
    await async_session.flush()

    usage = (await client.get("/usage?days=2", headers=ada)).json()

    yesterday = (today - timedelta(days=1)).date().isoformat()
    shown = [(r["day"], r["purpose"], r["calls"], r["cost_usd"]) for r in usage["days"]]
    assert shown == [
        (today.date().isoformat(), "agent", 1, None),
        (today.date().isoformat(), "answer", 2, "0.300000"),
        (yesterday, "answer", 1, "0.500000"),
    ]
    assert usage["days"][1]["input_tokens"] == 2000
    # One unknown price makes the sum unknown, not smaller.
    assert usage["cost_today_usd"] is None
    assert usage["daily_limit_usd"] is None
    assert (await client.get("/usage", headers=bob)).json()["days"] == []
    assert (await client.get("/usage")).status_code == 401


@pytest.mark.anyio
async def test_an_answer_is_booked_on_whoever_asked(
    client: httpx.AsyncClient,
    fake_ollama: FakeOllama,
    indexed: None,  # noqa: F811
) -> None:
    ada = await sign_up(client, "ada@example.com")
    fake_ollama.replies += ["It returns 1.0 [1].", "It measures [1]."]
    await ask(client, ada, ON_TOPIC)
    await client.post("/explain", json={"path": "ignite/metrics.py"}, headers=ada)

    usage = (await client.get("/usage", headers=ada)).json()

    assert [(row["purpose"], row["calls"]) for row in usage["days"]] == [
        ("answer", 1),
        ("explain", 1),
    ]
    assert Decimal(usage["cost_today_usd"]) == 0  # a local model
