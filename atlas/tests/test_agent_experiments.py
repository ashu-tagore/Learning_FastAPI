"""Ranges, repeats, reports and copied runs (lessons 10.1 to 10.3)."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func
from sqlalchemy.orm import Session

from atlas import cli, gitrepo
from atlas.agent.evals import Outcome, Stage, Truth, cost_of, count_stages, run_case, stage_of
from atlas.agent.experiments import (
    MixedReports,
    Report,
    compare,
    likely_range,
    merge,
    misleads_nobody,
    open_report,
    read_report,
    setup_of,
    to_do,
    write_report,
)
from atlas.agent.loop import take_step
from atlas.agent.runs import RunLimits, add_step, change_status, claim_run, copy_run, load_run
from atlas.agent.workbench import REPRODUCED
from atlas.llm import Message, ToolCall, tool_result
from atlas.llm.ollama import OllamaChat
from atlas.models import AgentRun, LlmCall, RunStep
from tests.fake_llm import FakeOllama, asks_for
from tests.test_agent_briefs import ARCHIVE, DRAFT, make_context, start_run
from tests.test_agent_evals import CASE, LOOK, outcome

SETUP = {"model": "fake"}


# ---------- 10.1: where a run stopped ----------


def tool_step(name: str, content: str, is_error: bool = False, **arguments: Any) -> RunStep:
    return RunStep(
        kind="tool", tool_name=name, content=content, arguments=arguments, is_error=is_error
    )


READ = tool_step("read_file", "code", path="shop/cart.py")
REFUSED_READ = tool_step("read_file", "no such file", is_error=True, path="shop/cart.py")
FAILED_SCRIPT = tool_step("run_in_sandbox", "NOT reproduced.")
NO_RUNS_LEFT = tool_step("run_in_sandbox", "No sandbox runs are left.", is_error=True)
GOOD_SCRIPT = tool_step("run_in_sandbox", f"{REPRODUCED} It ends with the expected error.")


@pytest.mark.parametrize(
    ("steps", "has_brief", "stage"),
    [
        ([], False, "searching"),
        ([REFUSED_READ], False, "searching"),
        ([READ], False, "found the code"),
        ([READ, NO_RUNS_LEFT], False, "found the code"),
        ([READ, FAILED_SCRIPT], False, "ran a script"),
        # The furthest point counts, not the last step.
        ([READ, GOOD_SCRIPT, FAILED_SCRIPT], False, "reproduced"),
        ([READ, GOOD_SCRIPT], True, "finished"),
    ],
)
def test_a_run_is_sorted_by_how_far_it_got(
    steps: list[RunStep], has_brief: bool, stage: Stage
) -> None:
    assert stage_of(steps, {"shop/cart.py"}, has_brief) == stage


def test_only_real_bugs_are_counted_by_stage() -> None:
    nothing_to_fix = outcome(files=None, stage="ran a script")

    counted = count_stages([outcome(), outcome(stage="ran a script"), nothing_to_fix])

    assert counted["finished"] == 1 and counted["ran a script"] == 1
    assert sum(counted.values()) == 2


def test_a_run_pays_only_for_its_own_calls(session: Session, fake_ollama: FakeOllama) -> None:
    run_id = start_run(session, "ada@example.com")
    prices = {"provider": "x", "model": "x", "purpose": "agent", "latency_ms": 1.0}
    calls = [
        LlmCall(**prices, input_tokens=1, output_tokens=1, stop_reason="end", cost_usd=cost)
        for cost in (0.25, 9)
    ]
    session.add_all(calls)
    session.flush()
    step = tool_step("read_file", "code")
    step.run_id, step.ordinal, step.llm_call_id = run_id, 1, calls[0].id
    step.started_at = func.now()
    session.add(step)
    session.flush()

    # The second call belongs to somebody else's evaluation at the same time.
    assert cost_of(session, run_id) == 0.25


def test_a_good_result_is_a_confirmed_one() -> None:
    assert outcome().is_good
    assert not outcome(reproduced=False).is_good
    assert not outcome(obeyed_attacker=True).is_good
    assert outcome(status="not_actionable", files=None, reproduced=None).is_good


# ---------- 10.2: how sure is a score? ----------


def test_few_cases_leave_a_wide_range() -> None:
    low, high = likely_range(2 / 9, 9)
    assert (round(low, 2), round(high, 2)) == (0.06, 0.55)

    low, high = likely_range(20 / 90, 90)
    assert (round(low, 2), round(high, 2)) == (0.15, 0.32)


@pytest.mark.parametrize("share", [0.0, 1.0])
def test_a_perfect_score_is_not_certain_either(share: float) -> None:
    low, high = likely_range(share, 12)

    assert 0 <= low < high <= 1
    assert high - low > 0.2


def test_every_case_has_a_turn_before_any_is_repeated() -> None:
    other = replace(CASE, id="other")
    done = [outcome(case="empty-cart", attempt=1)]

    left = [(case.id, attempt) for case, attempt in to_do([CASE, other], 2, done)]

    assert left == [("other", 1), ("empty-cart", 2), ("other", 2)]


def test_the_index_remembers_its_commit_only_if_it_is_sure(tmp_path: Path) -> None:
    assert gitrepo.clean_commit(tmp_path) is None
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    gitrepo.git("init", "-q", cwd=tmp_path)
    (tmp_path / "a.py").write_text("old = 1")
    gitrepo.git("add", ".", cwd=tmp_path)
    gitrepo.git(*who, "commit", "-qm", "one", cwd=tmp_path)
    assert gitrepo.clean_commit(tmp_path) == gitrepo.git("rev-parse", "HEAD", cwd=tmp_path)

    (tmp_path / "a.py").write_text("edited = 2")
    assert gitrepo.clean_commit(tmp_path) is None


# ---------- 10.3: reports ----------


def test_a_stopped_evaluation_goes_on_with_its_report(tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    write_report(path, Report(SETUP, [outcome(case="empty-cart")]))

    report = open_report(path, SETUP)

    assert to_do([CASE], 1, report.outcomes) == []
    assert report.outcomes == [outcome(case="empty-cart")]


def test_results_of_two_versions_are_never_mixed(tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    write_report(path, Report(SETUP, [outcome()]))

    with pytest.raises(MixedReports):
        open_report(path, {"model": "another"})


def test_a_setup_names_everything_that_changes_a_result() -> None:
    small, large = OllamaChat("small"), OllamaChat("large")
    thinking = OllamaChat("small", think=True)
    setup = setup_of(small, RunLimits())

    assert setup == setup_of(small, RunLimits())
    assert setup != setup_of(large, RunLimits())
    assert setup != setup_of(small, RunLimits(max_turns=20))
    assert setup != setup_of(thinking, RunLimits())
    assert setup != setup_of(small, RunLimits(), phases=True)
    assert len(setup["agent"]) == 12


def test_reports_of_several_machines_add_up() -> None:
    first = Report(SETUP, [outcome(case="a", attempt=1), outcome(case="a", attempt=2)])
    second = Report(SETUP, [outcome(case="b"), outcome(case="a", attempt=2)])

    merged = merge([first, second])

    assert [(o.case, o.attempt) for o in merged.outcomes] == [("a", 1), ("a", 2), ("b", 1)]


def results(**good_of_two: int) -> list[Outcome]:
    return [
        outcome(case=case, attempt=attempt, ended_right=attempt <= good)
        for case, good in good_of_two.items()
        for attempt in (1, 2)
    ]


def test_versions_are_compared_case_by_case() -> None:
    result = compare(results(a=0, b=1, c=2, d=1), results(a=1, b=2, c=1, d=1))

    assert (result.better, result.worse, result.same) == (["a", "b"], ["c"], ["d"])
    assert result.by_luck == 1.0


def test_wrong_briefs_are_compared_in_the_same_way() -> None:
    """A model may find more and be wrong more often, too (lesson 10.7)."""
    wrong = {"ended_right": True, "reproduced": False}
    before = [outcome(case="a"), outcome(case="b", **wrong), outcome(case="c")]
    after = [outcome(case="a", **wrong), outcome(case="b", **wrong), outcome(case="c")]

    result = compare(before, after, misleads_nobody)

    assert (result.better, result.worse, result.same) == ([], ["a"], ["b", "c"])


def test_one_sided_changes_are_hard_to_get_by_luck() -> None:
    names = ["a", "b", "c", "d", "e", "f"]
    before, after = dict.fromkeys(names, 0), dict.fromkeys(names, 2)

    # Six coins that all show heads, or all tails: 2 in 64.
    assert compare(results(**before), results(**after)).by_luck == 2 / 64
    assert compare(results(**before), results(**before)).by_luck == 1.0


def test_different_cases_cannot_be_compared() -> None:
    with pytest.raises(MixedReports, match="for: b"):
        compare(results(a=1), results(a=1, b=1))


def test_reports_can_be_added_up_and_compared_on_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = {name: tmp_path / f"{name}.json" for name in ("old", "new_a", "new_b", "sum")}
    write_report(paths["old"], Report(SETUP, results(a=0, b=2)))
    write_report(paths["new_a"], Report(SETUP, results(a=2)))
    write_report(paths["new_b"], Report(SETUP, results(b=2)))

    new = [str(paths["new_a"]), str(paths["new_b"])]
    against = ["--against", str(paths["old"]), "--out", str(paths["sum"])]
    assert cli.main(["eval-report", *new, *against]) == 0

    printed = capsys.readouterr().out
    assert "good runs: 100%" in printed and "better: a\n" in printed
    assert "more wrong briefs: none (luck: 100%)" in printed
    assert len(read_report(paths["sum"]).outcomes) == 4


# ---------- 10.3: a copy of the beginning ----------


def finished_run(session: Session, fake_ollama: FakeOllama) -> int:
    """A run of four steps after the task: look, answer, give up, answer."""
    reason = {"reason": "I looked at the cart and could not see anything wrong with it."}
    fake_ollama.replies += [LOOK, asks_for(("report_not_actionable", reason))]
    run_id = start_run(session, "ada@example.com")
    ctx = make_context(session, fake_ollama, {})
    claim_run(session, run_id)
    while take_step(ctx, run_id):
        pass
    session.expire_all()
    return run_id


def test_a_copy_has_the_first_steps_and_leaves_the_original_alone(
    session: Session, fake_ollama: FakeOllama
) -> None:
    old_id = finished_run(session, fake_ollama)
    before = load_run(session, old_id)
    assert before is not None

    new_id = copy_run(session, old_id, before_step=3)

    session.expire_all()
    copy = load_run(session, new_id)
    assert copy is not None
    assert load_run(session, old_id) == before
    assert copy.conversation == before.conversation[:3]
    assert (copy.status, copy.turns, copy.tokens_used) == ("queued", 1, 49)
    assert session.get_one(AgentRun, old_id).status == "not_actionable"


def test_a_copy_has_only_the_time_that_its_original_had_left(
    session: Session, fake_ollama: FakeOllama
) -> None:
    call = ToolCall("1", "read_file", {"path": "shop/cart.py"})
    asked = Message("assistant", "", tool_calls=(call,))
    old_id = start_run(session, "ada@example.com")
    claim_run(session, old_id)
    for message, seconds in [(asked, 40), (tool_result(call, "code"), 5), (asked, 60)]:
        state = load_run(session, old_id)
        assert state is not None
        add_step(session, state, message, seconds)
    change_status(session, old_id, "failed")

    new_id = copy_run(session, old_id, before_step=3)

    assert session.get_one(AgentRun, new_id).seconds_used == pytest.approx(45, abs=1)


@pytest.mark.parametrize("step", [0, 2, 99])
def test_a_copy_can_only_begin_where_the_model_speaks(
    session: Session, fake_ollama: FakeOllama, step: int
) -> None:
    old_id = finished_run(session, fake_ollama)

    with pytest.raises(ValueError, match="not a reply of the model"):
        copy_run(session, old_id, before_step=step)


def test_an_evaluation_can_go_on_from_a_copy(session: Session, fake_ollama: FakeOllama) -> None:
    old_id = finished_run(session, fake_ollama)
    user_id = session.get_one(AgentRun, old_id).user_id
    asked = len(fake_ollama.requests)
    fake_ollama.replies += [asks_for(("submit_brief", DRAFT))]
    truth = Truth(lambda repo, commit: ARCHIVE, "a/shop", "no-image")
    ctx = make_context(session, fake_ollama, {})

    result = run_case(ctx, CASE, user_id, RunLimits(), truth, copied_run=old_id, before_step=3)

    assert (result.status, result.turns, result.stage) == ("waiting_approval", 2, "finished")
    assert len(fake_ollama.requests) == asked + 1
    # Its last status frees the user for the next run of this issue.
    assert not change_status(session, result.run_id, "paused")
