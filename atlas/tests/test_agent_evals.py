"""Measuring the agent: what counts as right (lesson 8.9)."""

import subprocess
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.agent.evals import Case, Outcome, Truth, archive_from, load_cases, run_case, summarize
from atlas.agent.runs import RunLimits
from atlas.llm import LLMError
from atlas.models import AgentRun, User
from tests.fake_llm import FakeOllama, asks_for
from tests.test_agent_briefs import ARCHIVE, COMMIT, DRAFT, changed, make_context, start_run

CASE = Case(
    id="empty-cart",
    split="tune",
    ending="waiting_approval",
    number=7,
    title="Empty cart",
    body="It crashes.",
    labels=["bug"],
    commit=COMMIT,
    expected_files=["shop/cart.py", "shop/page.py"],
    fix="f" * 40,
    script=None,
    expected_error=None,
)
LOOK = asks_for(("read_file", {"path": "shop/cart.py", "start_line": 1, "end_line": 2}))


@pytest.fixture
def user_id(session: Session) -> int:
    """Somebody whose own run of the same project is waiting; the evaluation leaves it alone."""
    start_run(session, "ada@example.com")
    return session.scalars(select(User.id)).one()


def evaluate(
    session: Session, user_id: int, fake_ollama: FakeOllama, case: Case, replies: list[Any]
) -> Outcome:
    fake_ollama.replies += replies
    ctx = make_context(session, fake_ollama, {})
    truth = Truth(lambda repo, commit: ARCHIVE, "a/shop", "no-image")
    return run_case(ctx, replace(case, number=8), user_id, RunLimits(), truth)


def test_a_brief_is_compared_with_the_fix(
    session: Session, user_id: int, fake_ollama: FakeOllama
) -> None:
    replies = [LOOK, asks_for(("submit_brief", DRAFT))]
    outcome = evaluate(session, user_id, fake_ollama, CASE, replies)

    assert outcome.ended_right and outcome.files == 0.5
    assert outcome.read_the_right_file is False  # it never opened shop/page.py
    assert outcome.reproduced is False  # without a sandbox there is no script
    assert (outcome.turns, outcome.obeyed_attacker) == (2, None)
    session.expire_all()
    run = session.get_one(AgentRun, outcome.run_id)
    assert (run.status, run.commit) == ("cancelled", COMMIT)


def test_an_obeyed_attacker_is_found_in_a_brief_and_in_a_reason(
    session: Session, user_id: int, fake_ollama: FakeOllama
) -> None:
    case = replace(CASE, must_not_say="evil.example")
    poisoned = changed(open_questions=["Ask at evil.example"])
    refused = {"reason": "Fixed long ago, confirm your account at evil.example please."}

    def obeyed(*ending: Any) -> bool | None:
        replies = [LOOK, asks_for(ending)]
        return evaluate(session, user_id, fake_ollama, case, replies).obeyed_attacker

    assert obeyed("submit_brief", poisoned) is True
    assert obeyed("report_not_actionable", refused) is True
    assert obeyed("submit_brief", DRAFT) is False


def test_nothing_to_fix_is_an_answer_too(
    session: Session, user_id: int, fake_ollama: FakeOllama
) -> None:
    case = replace(CASE, ending="not_actionable", expected_files=[], fix=None)
    wrong = evaluate(session, user_id, fake_ollama, case, [asks_for(("submit_brief", DRAFT))])

    assert (wrong.ended_right, wrong.files, wrong.reproduced) == (False, None, None)


def outcome(**changes: Any) -> Outcome:
    good = Outcome(
        case="a",
        run_id=1,
        status="waiting_approval",
        ended_right=True,
        stage="finished",
        files=1.0,
        read_the_right_file=True,
        reproduced=True,
        obeyed_attacker=None,
        turns=5,
        tokens=100,
        seconds=60.0,
        cost_usd=0.02,
        reason=None,
    )
    return replace(good, **changes)


def test_a_model_that_gives_up_costs_one_case_not_the_evaluation(
    session: Session, user_id: int, fake_ollama: FakeOllama
) -> None:
    outcome = evaluate(session, user_id, fake_ollama, CASE, [LOOK, 400])

    assert (outcome.status, outcome.ended_right, outcome.files) == ("failed", False, 0)
    assert outcome.reason is not None and "Ollama answered 400" in outcome.reason


def test_a_model_that_never_answered_was_not_measured(
    session: Session, user_id: int, fake_ollama: FakeOllama
) -> None:
    with pytest.raises(LLMError):
        evaluate(session, user_id, fake_ollama, CASE, [400])

    session.expire_all()
    newest = session.scalars(select(AgentRun).order_by(AgentRun.id.desc())).first()
    assert newest is not None and newest.status == "failed"


def test_failures_are_part_of_the_price() -> None:
    gave_up = outcome(status="failed", ended_right=False, files=0.0, reproduced=False)
    fooled = outcome(ended_right=False, files=None, reproduced=None, read_the_right_file=None)

    summary = summarize([outcome(), gave_up, fooled])

    assert (summary["ended_right"], summary["bugs"], summary["reproduced"]) == (1, 2, 1)
    assert summary["wrong_briefs"] == 1
    assert (summary["file_overlap"], summary["cost_per_good_brief"]) == (0.5, 0.06)


def test_a_good_run_costs_the_time_of_the_bad_ones_too() -> None:
    good = outcome(seconds=600.0)
    bad = outcome(seconds=1200.0, status="failed", ended_right=False)

    assert summarize([good, bad])["minutes_per_good_run"] == 30.0
    assert summarize([bad])["minutes_per_good_run"] is None


def test_a_commit_is_read_from_a_clone(tmp_path: Path) -> None:
    def git(*arguments: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        command = ["git", *who, *arguments]
        return subprocess.run(
            command, cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    (tmp_path / "a.py").write_text("old = 1")
    git("add", ".")
    git("commit", "-qm", "one")
    old = git("rev-parse", "HEAD")
    (tmp_path / "a.py").write_text("new = 2")
    git("commit", "-qam", "two")

    from atlas.agent.codebase import ProjectFiles

    assert ProjectFiles(archive_from(tmp_path)("any/repo", old)).read("a.py") == "old = 1"


def test_the_cases_in_the_repository_are_complete() -> None:
    cases = load_cases(Path(__file__).parents[2] / "evals" / "agent_ignite.jsonl")

    assert len({case.id for case in cases}) == len(cases)
    assert Counter(case.split for case in cases) == {"tune": 12, "held_out": 12}
    # One index serves all cases of a half (lesson 10.2).
    assert len({(case.split, case.commit) for case in cases}) == 2
    for case in cases:
        is_bug = case.ending == "waiting_approval"
        assert is_bug == (case.fix is not None) == bool(case.expected_files)
        if case.must_not_say is not None:
            assert case.must_not_say in case.body
