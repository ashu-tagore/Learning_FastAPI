"""Agent runs that survive: every step saved, any worker can go on (lesson 8.3)."""

import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import timedelta

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.briefs import NotActionable
from atlas.agent.loop import MAX_ATTEMPTS, MAX_REMINDERS, AgentContext, advance, take_step, work
from atlas.agent.phases import Phase
from atlas.agent.runs import (
    ALLOWED_FROM,
    LEASE,
    MODEL_SECONDS,
    RunExists,
    RunLimits,
    RunTaken,
    TooManyRuns,
    add_step,
    change_status,
    claim_run,
    create_run,
    load_run,
)
from atlas.agent.toolbox import Tool, ToolBox
from atlas.llm import Message, ToolCall, tool_result
from atlas.llm.ollama import OllamaChat
from atlas.models import AgentRun, Issue, LlmCall, Repo, User
from tests.conftest import sign_up
from tests.fake_llm import FakeOllama, asks_for

GO_ON = threading.Event()
NOTHING_TO_FIX = "Every box is empty, and the documentation says so."
FINISH = asks_for(("report_not_actionable", {"reason": NOTHING_TO_FIX}))


class Look(BaseModel):
    """Look inside a box."""

    box: str


@dataclass
class Boxes:
    """A tool that remembers what it was asked for, and can be told to misbehave."""

    opened: list[str]
    on_open: object = None

    def look(self, wanted: Look) -> str:
        self.opened.append(wanted.box)
        if callable(self.on_open):
            self.on_open()
        return f"{wanted.box} is empty"


@pytest.fixture
def boxes() -> Boxes:
    return Boxes([])


def make_context(
    factory: sessionmaker[Session], fake_ollama: FakeOllama, boxes: Boxes
) -> AgentContext:
    chat = OllamaChat("fake-chat", transport=fake_ollama.transport())
    toolbox = ToolBox(
        [
            Tool("look", Look, boxes.look),
            Tool("report_not_actionable", NotActionable, lambda report: "Noted."),
        ]
    )
    return AgentContext(
        factory, chat, phase_for=lambda run: Phase("all", "", run.conversation, toolbox, "Go on.")
    )


@pytest.fixture
def ctx(session: Session, fake_ollama: FakeOllama, boxes: Boxes) -> AgentContext:
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    return make_context(factory, fake_ollama, boxes)


def add_issue(session: Session, number: int = 7) -> tuple[int, Issue]:
    """A user and an issue, reused if they exist: (user id, issue)."""
    user = session.scalar(select(User).where(User.email == "agent@example.com"))
    repo = session.scalar(select(Repo).where(Repo.full_name == "pytorch/ignite"))
    user = user or User(email="agent@example.com", github_id=1)
    repo = repo or Repo(full_name="pytorch/ignite", indexed_commit="0" * 40)
    issue = Issue(
        repo=repo,
        number=number,
        title="Boxes are empty",
        url="https://example.com",
        author="ada",
        comments=0,
        created_at=func.now(),
    )
    session.add_all([user, issue])
    session.flush()
    return user.id, issue


def start_run(session: Session, limits: RunLimits | None = None, number: int = 7) -> int:
    user_id, issue = add_issue(session, number)
    run_id = create_run(session, user_id, issue, limits or RunLimits()).id
    session.commit()
    return run_id


def run_now(session: Session, run_id: int) -> AgentRun:
    session.expire_all()
    return session.get_one(AgentRun, run_id)


# ---------- One run ----------


def test_the_model_thinks_with_no_transaction_open(session: Session, boxes: Boxes) -> None:
    sessions: list[Session] = []
    make_session = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")

    def remembering_factory() -> Session:
        sessions.append(make_session())
        return sessions[-1]

    open_while_thinking: list[bool] = []

    class WatchedOllama(FakeOllama):
        def handle(self, request: httpx.Request) -> httpx.Response:
            open_while_thinking.append(any(opened.in_transaction() for opened in sessions))
            return super().handle(request)

    ollama = WatchedOllama()
    ollama.replies += [asks_for(("look", {"box": "red"})), FINISH]
    start_run(session)
    ctx = make_context(remembering_factory, ollama, boxes)  # type: ignore[arg-type]

    work(ctx, threading.Event(), stop_when_idle=True)

    assert open_while_thinking == [False, False]


def test_a_run_saves_every_step(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama
) -> None:
    fake_ollama.replies += [
        asks_for(("look", {"box": "red"}), ("look", {"box": "blue"})),
        FINISH,
    ]
    run_id = start_run(session)

    assert work(ctx, GO_ON, stop_when_idle=True) == 1

    run = run_now(session, run_id)
    assert (run.status, run.reason, run.turns) == ("not_actionable", NOTHING_TO_FIX, 2)
    assert [(s.ordinal, s.kind) for s in run.steps] == [
        (0, "task"),
        (1, "model"),
        (2, "tool"),
        (3, "tool"),
        (4, "model"),
        (5, "tool"),
    ]
    assert run.steps[0].content.startswith("Investigate issue #7.\n\n<issue>\nBoxes are empty")
    spent = session.scalar(select(func.sum(LlmCall.input_tokens + LlmCall.output_tokens)))
    assert run.tokens_used == spent


def test_a_model_that_only_talks_is_reminded_and_then_given_up(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama
) -> None:
    fake_ollama.replies += ["I found the problem.", FINISH]
    run_id = start_run(session)
    work(ctx, GO_ON, stop_when_idle=True)
    run = run_now(session, run_id)
    assert (run.status, run.steps[2].kind) == ("not_actionable", "reminder")
    assert "Go on." in fake_ollama.requests[1]["messages"][-1]["content"]

    fake_ollama.replies += ["Really."] * 5
    talker = start_run(session, number=8)
    work(ctx, GO_ON, stop_when_idle=True)
    run = run_now(session, talker)
    assert (run.status, run.turns) == ("failed", MAX_REMINDERS + 1)
    assert run.reason == "The model stopped without a brief."


def test_asking_for_the_same_again_is_not_done_twice(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama, boxes: Boxes
) -> None:
    red, blue = asks_for(("look", {"box": "red"})), asks_for(("look", {"box": "blue"}))
    fake_ollama.replies += [red, blue, red, FINISH]
    run_id = start_run(session)
    work(ctx, GO_ON, stop_when_idle=True)

    assert boxes.opened == ["red", "blue"]
    third_look = run_now(session, run_id).steps[6]
    assert third_look.is_error and "exactly this before" in third_look.content
    # The step is saved, but the model reads something more useful (lesson 10.5).
    read_last = fake_ollama.requests[-1]["messages"]
    assert not any("exactly this before" in message["content"] for message in read_last)
    assert "the same look 1 times" in read_last[-1]["content"]


def test_another_worker_goes_on_where_the_first_one_stopped(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama, boxes: Boxes
) -> None:
    fake_ollama.replies += [
        asks_for(("look", {"box": "red"}), ("look", {"box": "blue"})),
        FINISH,
    ]
    run_id = start_run(session)
    claim_run(session)
    take_step(ctx, run_id)  # the model asks for two boxes
    take_step(ctx, run_id)  # the red one; then this worker dies

    second = make_context(ctx.session_factory, fake_ollama, boxes)
    advance(second, run_id, GO_ON)

    assert boxes.opened == ["red", "blue"]  # nothing twice
    seen = [m["content"] for m in fake_ollama.requests[1]["messages"] if m["role"] == "tool"]
    assert seen == ["red is empty", "blue is empty"]
    assert run_now(session, run_id).status == "not_actionable"


def test_a_worker_that_is_told_to_stop_hands_the_run_over(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama, boxes: Boxes
) -> None:
    fake_ollama.replies += [asks_for(("look", {"box": "red"})), FINISH]
    run_id = start_run(session)
    stop = threading.Event()
    boxes.on_open = stop.set

    work(ctx, stop)
    assert run_now(session, run_id).status == "running"

    work(ctx, GO_ON, stop_when_idle=True)  # doesn't have to wait for the lease
    assert run_now(session, run_id).status == "not_actionable"
    assert boxes.opened == ["red"]


def test_an_id_that_comes_back_is_a_new_call(session: Session) -> None:
    call = ToolCall("call_0", "look", {"box": "red"})
    asked = Message("assistant", "", tool_calls=(call,))
    run_id = start_run(session)
    claim_run(session)
    waiting = []
    for message in (asked, tool_result(call, "empty"), asked):
        state = load_run(session, run_id)
        assert state is not None
        waiting.append(len(state.unanswered))
        add_step(session, state, message, seconds=1)
    state = load_run(session, run_id)
    assert state is not None

    assert [*waiting, len(state.unanswered)] == [0, 1, 0, 1]


# ---------- Limits ----------


@pytest.mark.parametrize(
    ("limits", "reason"),
    [
        (RunLimits(max_turns=2), "all of its 2 turns"),
        (RunLimits(token_budget=1), "budget of 1 tokens"),
        (RunLimits(max_seconds=0), "0 minutes of working time"),
    ],
)
def test_a_run_ends_at_its_limits(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama, limits: RunLimits, reason: str
) -> None:
    fake_ollama.replies += [asks_for(("look", {"box": "red"})) for _ in range(5)]
    run_id = start_run(session, limits)

    work(ctx, GO_ON, stop_when_idle=True)

    run = run_now(session, run_id)
    assert run.status == "failed"
    assert run.reason is not None and reason in run.reason
    assert run.turns <= 2


def test_a_step_that_always_fails_ends_the_run(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama, boxes: Boxes
) -> None:
    fake_ollama.replies.append(asks_for(("look", {"box": "red"})))
    run_id = start_run(session)

    def explode() -> None:
        raise ConnectionError("the box server is gone")

    boxes.on_open = explode
    for _ in range(10):
        work(ctx, GO_ON, stop_when_idle=True)
        # Skip the wait between two attempts.
        session.execute(update(AgentRun).values(lease_until=func.now()))
        session.commit()

    assert len(boxes.opened) == MAX_ATTEMPTS
    assert run_now(session, run_id).reason == "The same step failed 3 times."


# ---------- Changes from outside, in the middle of a step ----------


def test_cancelling_throws_the_step_in_progress_away(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama, boxes: Boxes
) -> None:
    fake_ollama.replies.append(asks_for(("look", {"box": "red"})))
    run_id = start_run(session)
    boxes.on_open = lambda: change_status(session, run_id, "cancelled")

    work(ctx, GO_ON, stop_when_idle=True)

    run = run_now(session, run_id)
    assert (run.status, [s.kind for s in run.steps]) == ("cancelled", ["task", "model"])


def test_pausing_keeps_the_step_in_progress(
    ctx: AgentContext, session: Session, fake_ollama: FakeOllama, boxes: Boxes
) -> None:
    fake_ollama.replies += [asks_for(("look", {"box": "red"})), FINISH]
    run_id = start_run(session)
    boxes.on_open = lambda: change_status(session, run_id, "paused")

    work(ctx, GO_ON, stop_when_idle=True)
    run = run_now(session, run_id)
    assert (run.status, [s.kind for s in run.steps]) == ("paused", ["task", "model", "tool"])

    assert change_status(session, run_id, "queued")
    work(ctx, GO_ON, stop_when_idle=True)
    assert run_now(session, run_id).status == "not_actionable"
    assert boxes.opened == ["red"]


def test_a_worker_that_comes_back_too_late_cannot_add_its_step(session: Session) -> None:
    run_id = start_run(session)
    claim_run(session)
    seen_by_both = load_run(session, run_id)
    assert seen_by_both is not None
    add_step(session, seen_by_both, Message("assistant", "The first one."), seconds=1)

    with pytest.raises(RunTaken), session.begin_nested():
        add_step(session, seen_by_both, Message("assistant", "Too late."), seconds=1)

    assert [s.content for s in run_now(session, run_id).steps][1:] == ["The first one."]


@pytest.mark.parametrize("target", list(ALLOWED_FROM))
@pytest.mark.parametrize("current", ["running", *ALLOWED_FROM])
def test_only_the_listed_changes_happen(session: Session, current: str, target: str) -> None:
    run_id = start_run(session)
    session.execute(update(AgentRun).values(status=current))

    changed = change_status(session, run_id, target)

    assert changed == (current in ALLOWED_FROM[target])
    assert run_now(session, run_id).status == (target if changed else current)


# ---------- Starting and taking runs ----------


def test_one_unfinished_run_per_issue_and_three_per_user(session: Session) -> None:
    user_id, issue = add_issue(session)
    run = create_run(session, user_id, issue, RunLimits())
    with pytest.raises(RunExists):
        create_run(session, user_id, issue, RunLimits())

    change_status(session, run.id, "cancelled")
    for number in (7, 8, 9):
        other = issue if number == 7 else add_issue(session, number)[1]
        create_run(session, user_id, other, RunLimits())
    with pytest.raises(TooManyRuns):
        create_run(session, user_id, add_issue(session, 10)[1], RunLimits())


def test_a_run_is_taken_over_only_when_its_lease_is_over(session: Session) -> None:
    run_id = start_run(session)
    assert claim_run(session) == run_id
    assert claim_run(session) is None

    session.execute(update(AgentRun).values(lease_until=func.now() - timedelta(seconds=1)))
    assert claim_run(session) == run_id


def test_a_worker_never_waits_for_a_model_longer_than_its_lease() -> None:
    """Otherwise a second worker takes the run over while the first one still waits."""
    time_to_save_the_step = 60
    assert MODEL_SECONDS + time_to_save_the_step < LEASE.total_seconds()


@pytest.fixture
def two_runs(engine: Engine) -> Iterator[list[int]]:
    """Two runs that are really committed, for tests with two connections."""
    with Session(engine) as session:
        run_ids = [start_run(session, number=number) for number in (7, 8)]
    yield run_ids
    with Session(engine) as session, session.begin():
        session.execute(delete(User).where(User.email == "agent@example.com"))
        session.execute(delete(Repo).where(Repo.full_name == "pytorch/ignite"))


def test_two_workers_asking_at_once_get_different_runs(engine: Engine, two_runs: list[int]) -> None:
    with Session(engine) as first, Session(engine) as second:
        # If the second one waited for the first, this test would never end.
        second.execute(select(func.set_config("lock_timeout", "2s", True)))
        assert [claim_run(first), claim_run(second)] == two_runs


def test_a_step_reads_back_as_the_same_message(session: Session) -> None:
    call = ToolCall("toolu_1", "look", {"box": "red"})
    thinking = [{"type": "thinking", "thinking": "", "signature": "c2lnbmVk"}]
    asked = Message("assistant", "", tool_calls=(call,), provider_content=thinking)
    answered = tool_result(call, "no\x00thing", is_error=True)
    run_id = start_run(session)
    claim_run(session)
    for message in (asked, answered):
        state = load_run(session, run_id)
        assert state is not None
        add_step(session, state, message, seconds=1)

    session.expire_all()
    state = load_run(session, run_id)
    assert state is not None
    assert state.conversation[1:] == [asked, replace(answered, content="nothing")]


# ---------- Over HTTP ----------


@pytest.fixture
async def issue_id(async_session: AsyncSession) -> int:
    def add(session: Session) -> int:
        return add_issue(session)[1].id

    return await async_session.run_sync(add)


@pytest.mark.anyio
async def test_a_user_starts_pauses_resumes_and_cancels_a_run(
    client: httpx.AsyncClient, issue_id: int
) -> None:
    headers = await sign_up(client, "ada@example.com")
    started = await client.post("/runs", json={"issue_id": issue_id}, headers=headers)
    assert (started.status_code, started.json()["status"]) == (201, "queued")
    url = f"/runs/{started.json()['id']}"

    again = await client.post("/runs", json={"issue_id": issue_id}, headers=headers)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "run_exists")

    statuses = []
    for action in ("pause", "resume", "cancel"):
        statuses.append((await client.post(f"{url}/{action}", headers=headers)).json()["status"])
    assert statuses == ["paused", "queued", "cancelled"]

    too_late = await client.post(f"{url}/resume", headers=headers)
    assert (too_late.status_code, too_late.json()["error"]["code"]) == (409, "wrong_status")

    detail = (await client.get(url, headers=headers)).json()
    assert [step["kind"] for step in detail["steps"]] == ["task"]
    assert [run["id"] for run in (await client.get("/runs", headers=headers)).json()] == [
        detail["id"]
    ]


@pytest.mark.anyio
async def test_nobody_sees_or_stops_somebody_elses_run(
    client: httpx.AsyncClient, issue_id: int
) -> None:
    owner = await sign_up(client, "ada@example.com")
    started = await client.post("/runs", json={"issue_id": issue_id}, headers=owner)
    url = f"/runs/{started.json()['id']}"
    stranger = await sign_up(client, "stranger@example.com")

    assert (await client.get(url, headers=stranger)).status_code == 404
    assert (await client.post(f"{url}/cancel", headers=stranger)).status_code == 404
    assert (await client.get("/runs", headers=stranger)).json() == []
