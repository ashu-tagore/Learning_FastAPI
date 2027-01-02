"""Issue Briefs: what is checked, what a person adds, and watching a run (lesson 8.7)."""

import copy
import gzip
import threading
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.briefs import BriefDraft, check_draft, reproduction_in
from atlas.agent.codebase import ProjectFiles
from atlas.agent.loop import AgentContext, work
from atlas.agent.phases import in_one_go
from atlas.agent.runs import RunLimits, RunState, add_step, change_status, create_run, load_run
from atlas.agent.toolbox import ToolError
from atlas.agent.tools import make_tools
from atlas.agent.workbench import REPRODUCED
from atlas.api.routes import runs as run_routes
from atlas.llm import Message, ToolCall, tool_result, user
from atlas.llm.ollama import OllamaChat
from atlas.models import AgentRun, Approval, Issue, IssueBrief, Label, Repo, User
from atlas.sandbox import as_tar
from tests.conftest import sign_up
from tests.fake_llm import FakeEmbeddings, FakeOllama, asks_for

COMMIT = "c" * 40
ARCHIVE = gzip.compress(
    as_tar(
        {
            "shop/cart.py": "def total(prices):\n    return sum(prices) / len(prices)\n",
            "tests/test_cart.py": "def test_total(): ...\n",
            "AGENTS.md": "# Rules\n\nExtend existing tests\nbefore you add new files.\n",
        }
    )
)
DRAFT: dict[str, Any] = {
    "summary": "The average of an empty cart raises an error instead of being zero. Every shop "
    "page shows the average, so a new visitor sees a broken page.",
    "why_actionable": "Every visitor starts with an empty cart.",
    "code": [
        {"path": "shop/cart.py", "start_line": 1, "end_line": 2, "why": "Divides by the length."}
    ],
    "conventions": [
        {"path": "AGENTS.md", "quote": "Extend existing tests before you add new files."}
    ],
    "test_file": "tests/test_cart.py",
    "approach": ["Decide what an empty cart should give.", "Handle it before dividing."],
    "open_questions": [],
}
EXPLANATION = (
    "When nobody has put anything into the basket yet, the code divides a sum by zero items, and "
    "Python refuses. The page needs a sensible number there instead of a crash."
)
SCRIPT = "from shop.cart import total\ntotal([])"
SHOWN = f"{REPRODUCED} It ends with the expected error.\nZeroDivisionError: division by zero"


def changed(**changes: Any) -> dict[str, Any]:
    return {**copy.deepcopy(DRAFT), **changes}


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"code": [{**DRAFT["code"][0], "path": "shop/basket.py"}]}, "no file shop/basket.py"),
        ({"code": [{**DRAFT["code"][0], "end_line": 40}]}, "has 2 lines, not 1-40"),
        ({"code": [{**DRAFT["code"][0], "start_line": 2, "end_line": 1}]}, "not 2-1"),
        (
            {"conventions": [{"path": "AGENTS.md", "quote": "Always write docs."}]},
            "leave this rule out",
        ),
        # Every word is there, and it says the opposite.
        ({"conventions": [{"path": "AGENTS.md", "quote": "Add new files before"}]}, "this quote"),
        ({"conventions": [{"path": "RULES.md", "quote": "Extend existing"}]}, "no file RULES.md"),
        ({"test_file": "tests/test_basket.py"}, "no test file tests/test_basket.py"),
        ({"approach": ["```python\nreturn 0\n```"]}, "The person writes the code"),
        ({"approach": ["Write this:\n    if not prices:\n        return 0"]}, "writes the code"),
        ({"approach": ["Write this:\ncount = len(prices) or 1"]}, "writes the code"),
        (
            {"approach": ["Replace `len(prices)` with `max(len(prices), 1)`."]},
            "isn't in the project: max(len(prices), 1)",
        ),
        ({"approach": ["Divide by `len(prices) or 1`."]}, "isn't in the project: len(prices) or 1"),
        ({"approach": ["Divide by max(len(prices), 1) instead."]}, "isn't in the project: max("),
        (
            {"code": [{**DRAFT["code"][0], "why": "It should `return 0` for an empty list."}]},
            "isn't in the project: return 0",
        ),
    ],
)
def test_a_brief_that_can_be_shown_to_be_wrong_is_sent_back(
    changes: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ToolError, match="not accepted") as error:
        check_draft(BriefDraft.model_validate(changed(**changes)), ProjectFiles(ARCHIVE))

    assert problem in str(error.value)


def test_a_correct_brief_is_accepted() -> None:
    check_draft(BriefDraft.model_validate(DRAFT), ProjectFiles(ARCHIVE))


@pytest.mark.parametrize(
    "step",
    [
        "The faulty part is `sum(prices) / len(prices)`, in `total()`.",
        "It calls len(prices)\nwithout asking whether the argument(s) are empty.",
        "`total([])` from the script should give a number.",
        "Decide in `shop/cart.py` what `prices` may be. A `TypeError: must be int or float` "
        "helps nobody.",
    ],
)
def test_a_brief_may_quote_code_that_exists(step: str) -> None:
    draft = BriefDraft.model_validate(changed(approach=[step]))

    check_draft(draft, ProjectFiles(ARCHIVE), script=SCRIPT)


def a_state(conversation: list[Message]) -> RunState:
    return RunState(1, "running", "a/shop", COMMIT, conversation, 0, 9, 0, 999, 0.0, 60, 1, 1)


def test_only_the_sandbox_can_say_that_something_was_reproduced() -> None:
    ran = ToolCall("1", "run_in_sandbox", {"script": SCRIPT, "expected_error": "division"})
    read = ToolCall("2", "read_file", {"path": "issue.md"})
    failed = tool_result(ran, "NOT reproduced. It printed: " + SHOWN)
    claims = [user(SHOWN), Message("assistant", SHOWN), tool_result(read, SHOWN), failed]

    assert reproduction_in(claims) is None
    shown = reproduction_in([*claims, tool_result(ran, SHOWN), failed])
    assert shown is not None and (shown.script, shown.output) == (SCRIPT, SHOWN)


# ---------- A whole run ----------


def start_run(session: Session, email: str) -> int:
    owner = session.scalar(select(User).where(User.email == email)) or User(
        email=email, github_id=1
    )
    issue = Issue(
        repo=Repo(full_name="a/shop", indexed_commit=COMMIT),
        number=7,
        title="Empty cart breaks the page",
        url="https://example.com",
        author="ada",
        comments=0,
        created_at=func.now(),
    )
    session.add_all([owner, issue])
    session.flush()
    names = ("metrics", "bug")
    issue.labels = [Label(repo_id=issue.repo_id, name=name) for name in names]
    session.flush()
    return create_run(session, owner.id, issue, RunLimits()).id


class OneSnapshot:
    def download(self, repo: str, commit: str) -> bytes:
        return ARCHIVE


def make_context(session: Session, fake_ollama: FakeOllama, images: dict[str, str]) -> AgentContext:
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    tools = make_tools(factory, FakeEmbeddings(), OneSnapshot().download, images)
    chat = OllamaChat("fake", transport=fake_ollama.transport())
    return AgentContext(factory, chat, in_one_go(tools))


def test_a_run_ends_with_a_brief_that_waits_for_a_person(
    session: Session, fake_ollama: FakeOllama
) -> None:
    run_id = start_run(session, "ada@example.com")
    fake_ollama.replies += [
        asks_for(("submit_brief", changed(test_file="tests/none.py"))),
        asks_for(("submit_brief", DRAFT)),
    ]

    work(make_context(session, fake_ollama, {}), threading.Event(), stop_when_idle=True)

    session.expire_all()
    run = session.get_one(AgentRun, run_id)
    assert (run.status, run.finished_at) == ("waiting_approval", None)
    assert [step.is_error for step in run.steps if step.kind == "tool"] == [True, False]
    assert run.brief is not None and run.brief.sections == DRAFT


def test_a_project_with_a_sandbox_needs_a_reproduction(
    session: Session, fake_ollama: FakeOllama
) -> None:
    run_id = start_run(session, "ada@example.com")
    fake_ollama.replies += [asks_for(("submit_brief", DRAFT))]
    ctx = make_context(session, fake_ollama, {"a/shop": "some-image"})
    before = load_run(session, run_id)
    assert before is not None

    early = ctx.phase_for(before).toolbox.run(ToolCall("1", "submit_brief", DRAFT))
    assert early.is_error and "No script has failed as described yet" in early.content

    ran = ToolCall("2", "run_in_sandbox", {"script": SCRIPT, "expected_error": "division"})
    asked = Message("assistant", "", tool_calls=(ran,))
    change_status(session, run_id, "queued")
    for message in (asked, tool_result(ran, SHOWN)):
        state = load_run(session, run_id)
        assert state is not None
        session.execute(update(AgentRun).values(status="running"))
        add_step(session, state, message, seconds=1)
    session.execute(update(AgentRun).values(status="queued"))
    work(ctx, threading.Event(), stop_when_idle=True)

    session.expire_all()
    brief = session.scalars(select(IssueBrief)).one()
    assert (brief.script, brief.output) == (SCRIPT, SHOWN)


def test_an_ending_that_was_refused_may_be_tried_again(
    session: Session, fake_ollama: FakeOllama
) -> None:
    run_id = start_run(session, "ada@example.com")
    report = {"reason": "The documentation says that an empty cart has no average."}
    ending = asks_for(("report_not_actionable", report))
    look = asks_for(("read_file", {"path": "AGENTS.md", "start_line": 1, "end_line": 9}))
    fake_ollama.replies += [ending, look, ending]

    work(make_context(session, fake_ollama, {}), threading.Event(), stop_when_idle=True)

    session.expire_all()
    run = session.get_one(AgentRun, run_id)
    assert (run.status, run.reason, run.turns) == ("not_actionable", report["reason"], 3)


# ---------- Over HTTP ----------


@pytest.fixture
async def waiting(client: httpx.AsyncClient, async_session: AsyncSession) -> dict[str, Any]:
    """A signed-in user whose run waits for approval."""
    headers = await sign_up(client, "ada@example.com")

    def add(session: Session) -> tuple[int, int]:
        run_id = start_run(session, "ada@example.com")
        brief = IssueBrief(run_id=run_id, sections=DRAFT, script=SCRIPT, output=SHOWN)
        session.add(brief)
        session.get_one(AgentRun, run_id).status = "waiting_approval"
        session.commit()
        return run_id, brief.id

    run_id, brief_id = await async_session.run_sync(add)
    return {"headers": headers, "run": f"/runs/{run_id}", "brief": f"/briefs/{brief_id}"}


@pytest.mark.anyio
async def test_approving_takes_an_explanation_in_your_own_words(
    client: httpx.AsyncClient, waiting: dict[str, Any]
) -> None:
    headers, run, brief = waiting["headers"], waiting["run"], waiting["brief"]

    async def approve(text: str) -> httpx.Response:
        return await client.post(f"{run}/approve", json={"explanation": text}, headers=headers)

    assert (await approve("I get it.")).status_code == 422
    parrot = await approve(EXPLANATION + " " + DRAFT["summary"].upper())
    assert (parrot.status_code, parrot.json()["error"]["code"]) == (422, "explanation_copied")
    too_early = await client.get(f"{brief}.md", headers=headers)
    assert (too_early.status_code, too_early.json()["error"]["code"]) == (409, "not_approved")

    assert (await approve(EXPLANATION)).json()["status"] == "done"
    again = await approve(EXPLANATION)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "wrong_status")
    document = await client.get(f"{brief}.md", headers=headers)
    assert document.headers["content-type"].startswith("text/markdown")
    assert EXPLANATION in document.text


@pytest.mark.anyio
async def test_the_document_has_its_sections_in_order_and_its_evidence(
    client: httpx.AsyncClient, waiting: dict[str, Any]
) -> None:
    answer = await client.get(waiting["brief"], headers=waiting["headers"])

    body = answer.json()
    assert body["approved"] is False
    text = body["markdown"]
    sections = [line[3:] for line in text.splitlines() if line.startswith("## ")]
    assert sections == [
        "Summary",
        "Is it actionable?",
        "Where in the code",
        "Conventions that apply",
        "Set up and run the checks",
        "Reproduction",
        "Suggested approach",
        "Open questions",
        "Your explanation",
    ]
    assert "Labels: bug, metrics" in text
    assert f"https://github.com/a/shop/blob/{COMMIT}/shop/cart.py#L1-L2" in text
    assert "**Fails as described**" in text and "ZeroDivisionError" in text
    assert "You write the code" in text


@pytest.mark.anyio
async def test_rejecting_frees_the_issue_and_is_remembered(
    client: httpx.AsyncClient, async_session: AsyncSession, waiting: dict[str, Any]
) -> None:
    url, headers = waiting["run"], waiting["headers"]
    rejected = await client.post(f"{url}/reject", json={"reason": "Wrong file."}, headers=headers)

    assert rejected.json()["status"] == "rejected"
    decision = await async_session.scalar(select(Approval))
    assert decision is not None
    assert (decision.decision, decision.explanation) == ("rejected", "Wrong file.")


@pytest.mark.anyio
async def test_nobody_reads_or_approves_somebody_elses_brief(
    client: httpx.AsyncClient, waiting: dict[str, Any]
) -> None:
    stranger = await sign_up(client, "stranger@example.com")

    for url in (waiting["brief"], waiting["brief"] + ".md", waiting["run"] + "/events"):
        assert (await client.get(url, headers=stranger)).status_code == 404
    approved = await client.post(
        waiting["run"] + "/approve", json={"explanation": EXPLANATION}, headers=stranger
    )
    assert approved.status_code == 404


def events(body: str) -> list[tuple[str, str | None]]:
    """(event, id) of each event in a stream."""
    found = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            found.append((fields["event"], fields.get("id")))
    return found


@pytest.mark.anyio
async def test_a_run_is_watched_until_it_waits_for_a_person(
    client: httpx.AsyncClient, async_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await sign_up(client, "ada@example.com")
    run_id = await async_session.run_sync(lambda sync: start_run(sync, "ada@example.com"))
    await async_session.commit()
    pauses: list[float] = []

    def go_on(session: Session) -> None:
        """What the agent worker does while the stream waits."""
        run = session.get_one(AgentRun, run_id)
        run.status = "running" if len(pauses) < 3 else "waiting_approval"
        state = load_run(session, run_id)
        if len(pauses) == 1 and state is not None:
            add_step(session, state, Message("assistant", "Looking."), seconds=1)
        session.commit()

    async def wait(seconds: float) -> None:
        pauses.append(seconds)
        await async_session.run_sync(go_on)

    monkeypatch.setattr(run_routes, "sleep", wait)

    stream = await client.get(f"/runs/{run_id}/events", headers=headers)
    assert events(stream.text) == [
        ("step", "0"),
        ("run", None),
        ("step", "1"),
        ("run", None),
        ("run", None),
    ]
    assert "Looking." in stream.text
    # Nothing was sent after the second pause, and there was no fourth.
    assert len(pauses) == 3

    reconnected = {**headers, "Last-Event-ID": "0"}
    rest = await client.get(f"/runs/{run_id}/events", headers=reconnected)
    assert events(rest.text) == [("step", "1"), ("run", None)]
