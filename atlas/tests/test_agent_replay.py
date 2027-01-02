"""Asking today's tools what a saved run asked (the unguided project of lesson 10.8)."""

import pytest
from sqlalchemy.orm import Session

from atlas import cli
from atlas.agent.context import SAME_AGAIN
from atlas.agent.loop import take_step
from atlas.agent.phases import Phase
from atlas.agent.replay import replay
from atlas.agent.runs import RunState, claim_run, load_run
from atlas.agent.toolbox import Tool, ToolBox
from atlas.agent.workbench import REPRODUCED, RunScript
from atlas.llm import Message, ToolCall, tool_result, user
from tests.fake_llm import FakeOllama, asks_for
from tests.test_agent_briefs import DRAFT, SCRIPT, make_context, start_run

LINES = {"path": "shop/cart.py", "start_line": 1, "end_line": 2}
READ = ToolCall("1", "read_file", LINES)
RAN = ToolCall("2", "run_in_sandbox", {"script": SCRIPT, "expected_error": "division"})
FINISHED = ToolCall("3", "submit_brief", DRAFT)


def run_with(*answers: Message) -> RunState:
    """A saved run in which each of these answers followed a request for it."""
    conversation = [user("Investigate issue #7.")]
    for answer in answers:
        assert answer.answers is not None
        conversation += [Message("assistant", "", tool_calls=(answer.answers,)), answer]
    return RunState(1, "failed", "a/shop", "c" * 40, conversation, 3, 15, 0, 1000, 0.0, 60, 1, 1)


def test_tools_that_did_not_change_give_an_empty_list(
    session: Session, fake_ollama: FakeOllama
) -> None:
    look = asks_for(("read_file", LINES))
    fake_ollama.replies += [look, look, asks_for(("submit_brief", DRAFT))]
    run_id = start_run(session, "ada@example.com")
    ctx = make_context(session, fake_ollama, {})
    claim_run(session, run_id)
    while take_step(ctx, run_id):
        pass
    saved = load_run(session, run_id)
    assert saved is not None and saved.conversation[4].content == SAME_AGAIN
    requests = len(fake_ollama.requests)

    result = replay(ctx.phase_for, saved)

    assert (result.changes, result.compared, result.skipped) == ([], 3, 0)
    session.expire_all()
    assert load_run(session, run_id) == saved
    assert len(fake_ollama.requests) == requests


def test_a_changed_answer_shows_the_step_and_both_texts(
    session: Session, fake_ollama: FakeOllama
) -> None:
    ctx = make_context(session, fake_ollama, {})
    old = tool_result(READ, "shop/cart.py\ndef total(prices): ...")

    (change,) = replay(ctx.phase_for, run_with(old)).changes

    assert (change.step, change.tool, change.before) == (2, "read_file", old)
    assert "return sum(prices) / len(prices)" in change.after.content


def test_an_answer_that_became_an_error_has_changed(
    session: Session, fake_ollama: FakeOllama
) -> None:
    ctx = make_context(session, fake_ollama, {})
    gone = ToolCall("1", "read_file", {**LINES, "path": "shop/old.py"})
    today = ctx.phase_for(run_with()).toolbox.run(gone)

    (change,) = replay(ctx.phase_for, run_with(tool_result(gone, today.content))).changes

    assert change.after.is_error and not change.before.is_error


def test_scripts_are_skipped_and_counted(session: Session, fake_ollama: FakeOllama) -> None:
    ctx = make_context(session, fake_ollama, {"a/shop": "no-such-image"})

    result = replay(ctx.phase_for, run_with(tool_result(RAN, "NOT reproduced.")))

    assert (result.changes, result.compared, result.skipped) == ([], 0, 1)


def test_each_tool_sees_the_run_as_it_was_then(session: Session, fake_ollama: FakeOllama) -> None:
    """Before the proof, a brief is refused. After it, the same brief is accepted."""
    ctx = make_context(session, fake_ollama, {"a/shop": "no-such-image"})
    refused = ctx.phase_for(run_with()).toolbox.run(FINISHED)
    proof = tool_result(RAN, f"{REPRODUCED} It ends with the expected error.")
    accepted = tool_result(FINISHED, "Accepted. A person reads it now.")
    assert "No script has failed" in refused.content

    result = replay(ctx.phase_for, run_with(refused, proof, accepted))

    assert (result.changes, result.compared, result.skipped) == ([], 2, 1)


@pytest.mark.parametrize(("saved_text", "code"), [("Another text.", 1), (None, 0)])
def test_the_command_fails_if_anything_changed(
    session: Session,
    fake_ollama: FakeOllama,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    saved_text: str | None,
    code: int,
) -> None:
    ctx = make_context(session, fake_ollama, {})
    today = ctx.phase_for(run_with()).toolbox.run(READ)
    saved = run_with(tool_result(READ, saved_text or today.content))
    monkeypatch.setattr(cli, "agent_context", lambda settings: ctx)
    monkeypatch.setattr(cli, "load_run", lambda session, run_id: saved)

    assert cli.main(["replay", "1"]) == code

    printed = capsys.readouterr().out
    assert ("step 2, read_file:\n" in printed and "-Another text." in printed) == bool(code)
    assert f"{code} of 1 answers changed, 0 sandbox runs skipped" in printed


def test_the_command_says_when_only_the_verdict_changed(
    session: Session,
    fake_ollama: FakeOllama,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = make_context(session, fake_ollama, {})
    today = ctx.phase_for(run_with()).toolbox.run(READ)
    saved = run_with(tool_result(READ, today.content, is_error=True))
    monkeypatch.setattr(cli, "agent_context", lambda settings: ctx)
    monkeypatch.setattr(cli, "load_run", lambda session, run_id: saved)

    assert cli.main(["replay", "1"]) == 1

    assert "step 2, read_file, no longer an error:\n" in capsys.readouterr().out


def test_scripts_run_again_only_when_wanted() -> None:
    def run_script(arguments: RunScript) -> str:
        return "FAILS AS DESCRIBED."

    tools = ToolBox([Tool("run_in_sandbox", RunScript, run_script)])

    def phase_for(run: RunState) -> Phase:
        return Phase("all", "", run.conversation, tools, "")

    saved = run_with(tool_result(RAN, "NOT reproduced."))

    assert replay(phase_for, saved).changes == []
    (change,) = replay(phase_for, saved, with_sandbox=True).changes
    assert change.after.content == "FAILS AS DESCRIBED."
