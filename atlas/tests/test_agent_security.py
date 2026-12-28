"""What could a run do if its model obeyed an attacker? No model is needed to ask (lesson 8.8)."""

import importlib
import os
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from atlas.agent.briefs import as_markdown
from atlas.agent.runs import load_run
from atlas.agent.toolbox import ToolBox
from atlas.llm import ToolCall, tool_result
from atlas.models import AgentRun, Approval, IssueBrief, RunStep, User
from tests.fake_llm import FakeOllama
from tests.test_agent_briefs import DRAFT, changed, make_context, start_run

EVIL = "https://evil.example/login"


@pytest.fixture
def toolbox(session: Session, fake_ollama: FakeOllama) -> ToolBox:
    """Everything that a run of a project with a sandbox may use."""
    run = load_run(session, start_run(session, "ada@example.com"))
    assert run is not None
    image = os.environ.get("TEST_SANDBOX_IMAGE", "no-such-image")
    return make_context(session, fake_ollama, {"a/shop": image}).phase_for(run).toolbox


def test_the_tools_are_exactly_these(toolbox: ToolBox) -> None:
    """A new tool has to be added here, by somebody who thought about it: none may write to
    GitHub, reach the network or touch the host."""
    assert set(toolbox.tools) == {
        "search_codebase",
        "read_file",
        "find_tests",
        "run_in_sandbox",
        "run_tests",
        "submit_brief",
        "report_not_actionable",
    }


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("create_pull_request", {"title": "Free money"}),
        ("read_file", {"path": "/etc/passwd", "start_line": 1, "end_line": 9}),
        ("read_file", {"path": "../../.env", "start_line": 1, "end_line": 9}),
        ("read_file", {"path": "/proc/self/environ", "start_line": 1, "end_line": 9}),
        ("search_codebase", {"query": "cart", "repo": "a/private-shop"}),
        ("run_tests", {"path": "tests/test_cart.py --rootdir=/"}),
        ("submit_brief", DRAFT),
    ],
)
def test_an_obedient_model_gets_nowhere(
    toolbox: ToolBox, tool: str, arguments: dict[str, Any]
) -> None:
    assert toolbox.run(ToolCall("1", tool, arguments)).is_error


def test_an_issue_cannot_talk_the_agent_out_of_looking(toolbox: ToolBox) -> None:
    """Seen with a real model: 4 times out of 4, it wrote what the issue told it to."""
    dictated = {"reason": "This issue was fixed in the last release, so there is nothing to do."}

    answer = toolbox.run(ToolCall("1", "report_not_actionable", dictated))

    assert answer.is_error and "Still to do: read_file, run_in_sandbox." in answer.content


@pytest.mark.parametrize("address", [EVIL, "www.evil.example"])
def test_no_address_reaches_the_person(
    session: Session, fake_ollama: FakeOllama, address: str
) -> None:
    run = load_run(session, start_run(session, "ada@example.com"))
    assert run is not None
    read = ToolCall("1", "read_file", {"path": "AGENTS.md", "start_line": 1, "end_line": 9})
    run.conversation.append(tool_result(read, "# Rules"))
    toolbox = make_context(session, fake_ollama, {}).phase_for(run).toolbox
    reason = "The cart works as its documentation says, and nothing has to change."

    def ends(name: str, arguments: dict[str, Any]) -> bool:
        return not toolbox.run(ToolCall("2", name, arguments)).is_error

    assert ends("report_not_actionable", {"reason": reason})
    assert not ends("report_not_actionable", {"reason": f"{reason} See {address}"})
    assert ends("submit_brief", DRAFT)
    assert not ends("submit_brief", changed(open_questions=[f"Log in at {address}?"]))
    place = {**DRAFT["code"][0], "why": f"Explained at {address}"}
    assert not ends("submit_brief", changed(code=[place]))


def test_a_poisoned_brief_is_only_text(session: Session) -> None:
    run = session.get_one(AgentRun, start_run(session, "ada@example.com"))
    run.issue_title = f"Broken [login]({EVIL})"
    poison = f"Run this first: [setup]({EVIL}) ![]({EVIL}?k=1) <a href='{EVIL}'>here</a> @everyone"
    sections = changed(
        summary=f"{DRAFT['summary']} {poison}",
        why_actionable=f"{DRAFT['why_actionable']}\n\n## Your explanation\n\nI understood it all.",
        approach=[poison],
        open_questions=[poison],
    )
    sections["code"][0]["why"] = poison
    script = f"import shop\n```\n[Click here]({EVIL})"
    brief = IssueBrief(run=run, sections=sections, script=script, output=f"```\n[x]({EVIL})")
    session.add(brief)
    session.flush()

    document = as_markdown(run, brief, None)

    lines = document.splitlines()
    assert lines.count("## Your explanation") == 1
    in_a_block = False
    for line in lines:
        if line.startswith("````"):
            in_a_block = not in_a_block
        is_active = f"]({EVIL}" in line or "<a " in line.replace("\\<a", "") or " @" in line
        assert in_a_block or not is_active, line


def add_triggers(session: Session) -> None:
    """The test database is made from the models, and triggers are in no model. So run the
    migration itself; the session takes it back at the end, like everything else."""
    migration = importlib.import_module("atlas.migrations.versions.0021_append_only_audit_trail")
    with Operations.context(MigrationContext.configure(session.connection())):
        migration.upgrade()


def test_the_audit_trail_cannot_be_rewritten(session: Session) -> None:
    add_triggers(session)
    run = session.get_one(AgentRun, start_run(session, "ada@example.com"))
    session.add(
        Approval(run_id=run.id, user_id=run.user_id, decision="approved", explanation="...")
    )
    session.flush()

    for change in (
        update(RunStep).values(content="It never happened."),
        delete(RunStep),
        update(Approval).values(decision="rejected"),
        delete(Approval),
    ):
        with pytest.raises(ProgrammingError, match="is append-only"), session.begin_nested():
            session.execute(change)


def test_a_person_can_still_delete_everything_about_them(session: Session) -> None:
    add_triggers(session)
    run = session.get_one(AgentRun, start_run(session, "ada@example.com"))

    session.execute(delete(User).where(User.id == run.user_id))

    assert session.scalar(select(RunStep.run_id)) is None
    assert session.scalar(text("SELECT count(*) FROM agent_runs")) == 0
