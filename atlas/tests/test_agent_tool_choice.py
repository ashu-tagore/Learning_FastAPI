"""Which tools a run gets, and how many sandbox runs are left (lesson 8.6)."""

import gzip
from typing import Any, cast

from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.runs import RunState
from atlas.agent.tools import MAX_SANDBOX_RUNS, make_tools
from atlas.llm import Message, ToolCall, tool_result, user
from atlas.sandbox import as_tar
from tests.fake_llm import FakeEmbeddings


class OneSnapshot:
    def __init__(self) -> None:
        self.asked_for: list[tuple[str, str]] = []

    def download(self, repo: str, commit: str) -> bytes:
        self.asked_for.append((repo, commit))
        return gzip.compress(as_tar({"README.md": "A project"}))


def a_run(conversation: list[Message], repo: str = "pytorch/ignite") -> RunState:
    return RunState(1, "running", repo, "c" * 40, conversation, 0, 15, 0, 1000, 0.0, 60, 1, 1)


def test_a_repository_without_an_image_gets_no_sandbox() -> None:
    snapshots = OneSnapshot()
    tools_for = make_tools(
        cast("sessionmaker[Session]", None),
        FakeEmbeddings(),
        snapshots.download,
        {"pytorch/ignite": "some-image"},
    )

    with_image = tools_for(a_run([user("Issue")]))
    without = tools_for(a_run([user("Issue")], repo="psf/requests"))

    assert list(with_image.tools) == [
        "search_codebase",
        "read_file",
        "find_tests",
        "run_in_sandbox",
        "run_tests",
        "found_code",
        "submit_brief",
        "report_not_actionable",
    ]
    assert not {"run_in_sandbox", "run_tests"} & set(without.tools)


def test_the_runs_already_made_are_counted_and_the_code_is_the_runs_own() -> None:
    snapshots = OneSnapshot()
    tools_for = make_tools(
        cast("sessionmaker[Session]", None),
        FakeEmbeddings(),
        snapshots.download,
        {"pytorch/ignite": "some-image"},
    )
    test = ToolCall("1", "run_tests", {"path": "tests/a.py"})
    look = ToolCall("2", "read_file", {"path": "README.md", "start_line": 1, "end_line": 1})
    conversation = [user("Issue"), tool_result(look, "...")]
    conversation += [tool_result(test, "1 passed")] * MAX_SANDBOX_RUNS

    toolbox = tools_for(a_run(conversation))

    refused = toolbox.run(test)
    assert refused.is_error and "No sandbox runs are left" in refused.content
    assert "A project" in toolbox.run(look).content
    assert snapshots.asked_for == [("pytorch/ignite", "c" * 40)]


def test_a_repeated_request_uses_up_no_sandbox_run() -> None:
    tools_for = make_tools(
        cast("sessionmaker[Session]", None),
        FakeEmbeddings(),
        OneSnapshot().download,
        {"pytorch/ignite": "some-image"},
    )
    test = ToolCall("1", "run_tests", {"path": "tests/a.py"})
    conversation = [user("Issue"), tool_result(test, "1 passed")]
    conversation += [tool_result(test, "You did exactly this before.", is_error=True)] * 9

    run_tests = tools_for(a_run(conversation)).tools["run_tests"].run

    workbench = cast(Any, run_tests).__self__
    assert workbench.runs_left == MAX_SANDBOX_RUNS - 1
