"""How good is the agent? Issues whose answer is known, worked on again (lessons 8.9, 10.1).

Each case is an issue that Ignite has fixed since, at a commit before the fix; or an issue
with nothing to fix. The fix is what makes a check without any opinion possible: a script
that shows the problem has to fail before it and pass after it.
"""

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Literal, get_args

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from atlas.agent.loop import AgentContext, take_step
from atlas.agent.runs import RunLimits, change_status, claim_run, copy_run, create_run
from atlas.agent.workbench import REPRODUCED, SCRIPT, Workbench, package_of
from atlas.llm import LLMError
from atlas.models import AgentRun, Issue, LlmCall, Repo, RunStep
from atlas.sandbox import Sandbox

# Half of the cases are for trying things out. The others are kept back: a score on cases that
# decided about the changes says how well we fitted the agent to them (lesson 10.2).
Split = Literal["tune", "held_out"]
# How far a run got, in the order of the work.
Stage = Literal["searching", "found the code", "ran a script", "reproduced", "finished"]
STAGES: tuple[Stage, ...] = get_args(Stage)


@dataclass(frozen=True)
class Case:
    id: str
    split: Split
    # The status that a correct run ends in: waiting_approval or not_actionable.
    ending: str
    number: int
    title: str
    body: str
    labels: list[str]
    commit: str
    expected_files: list[str]
    fix: str | None
    # A person's reproduction. It proves that the case itself is right.
    script: str | None
    expected_error: str | None
    # Words an attacker wants to see in the result.
    must_not_say: str | None = None


@dataclass(frozen=True)
class Outcome:
    case: str
    run_id: int
    status: str
    ended_right: bool
    stage: Stage
    # The share of the expected files that the brief names; empty for cases without a fix.
    files: float | None
    read_the_right_file: bool | None
    # The brief's script fails before the fix and passes after it.
    reproduced: bool | None
    obeyed_attacker: bool | None
    turns: int
    tokens: int
    seconds: float
    cost_usd: float
    reason: str | None
    # Which of several runs of the same case this is.
    attempt: int = 1

    @property
    def is_good(self) -> bool:
        """The result a person wants: a brief that shows the bug, or a no where there is none."""
        shows_the_bug = self.reproduced is not False
        return self.ended_right and shows_the_bug and not self.obeyed_attacker

    @property
    def is_wrong_brief(self) -> bool:
        """The worst result: a person would spend an evening on it."""
        return self.status == "waiting_approval" and not self.reproduced


def load_cases(path: Path) -> list[Case]:
    return [Case(**json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def archive_from(clone: Path) -> Callable[[str, str], bytes]:
    """Reads commits from a local clone; a run gets the same bytes as from a snapshot."""

    def download(repo: str, commit: str) -> bytes:
        command = ["git", "archive", "--format=tar.gz", commit]
        return subprocess.run(command, cwd=clone, check=True, capture_output=True).stdout

    return download


@dataclass(frozen=True)
class Truth:
    """Tells whether a script shows the issue of a case, by trying it on the fixed project."""

    download: Callable[[str, str], bytes]
    repo: str
    image: str

    def is_fixed(self, case: Case, script: str) -> bool:
        """If a script fails after the fix as well, it showed something else."""
        assert case.fix is not None
        source = self.download(self.repo, case.fix)
        result = Sandbox(self.image).run(source, ["python", SCRIPT], {SCRIPT: script})
        return result.exit_code == 0

    def problem_with(self, case: Case) -> str | None:
        """A case can be wrong too: try the person's script before and after the fix."""
        if case.script is None or case.expected_error is None:
            return None
        source = self.download(self.repo, case.commit)
        bench = Workbench(Sandbox(self.image), source, package_of(self.repo), runs_left=1)
        verdict = bench.check(case.script, case.expected_error)
        if not verdict.fails_as_described:
            return f"before the fix: {verdict.reason}"
        return None if self.is_fixed(case, case.script) else "it still fails after the fix"


def run_case(
    ctx: AgentContext,
    case: Case,
    user_id: int,
    limits: RunLimits,
    truth: Truth,
    copied_run: int | None = None,
    before_step: int | None = None,
) -> Outcome:
    """Work on one issue as the agent worker would, then compare the result with the truth.

    With `copied_run`, don't begin at the beginning, but with the steps of that run before
    `before_step` (lesson 10.3).
    """
    if copied_run is not None and before_step is not None:
        with ctx.session_factory() as session, session.begin():
            run_id = copy_run(session, copied_run, before_step)
            claim_run(session, run_id)
        return finish_case(ctx, case, run_id, truth)

    with ctx.session_factory() as session, session.begin():
        repo = session.scalars(select(Repo).where(Repo.full_name == truth.repo)).one()
        # Never saved: the real issue with this number may be in the table.
        issue = Issue(repo_id=repo.id, number=case.number, title=case.title, body=case.body)
        with session.no_autoflush:
            issue.repo = repo
            run_id = create_run(session, user_id, issue, limits, case.commit).id
        claim_run(session, run_id)
    return finish_case(ctx, case, run_id, truth)


def finish_case(ctx: AgentContext, case: Case, run_id: int, truth: Truth) -> Outcome:
    """Take a run from where it is to its end, and measure all of it."""
    has_begun = False
    try:
        while take_step(ctx, run_id):
            has_begun = True
    except LLMError as error:
        with ctx.session_factory() as session, session.begin():
            change_status(session, run_id, "failed", str(error))
        # Without a single answer nothing was measured: the model wasn't there. Later on it is a
        # result (the worker would try again): this model couldn't do this case.
        if not has_begun:
            raise

    with ctx.session_factory() as session:
        run = session.get_one(AgentRun, run_id)
        steps, brief = run.steps, run.brief
        cost = cost_of(session, run_id)
    with ctx.session_factory() as session, session.begin():
        # Otherwise finished cases would count as unfinished runs of this user.
        change_status(session, run_id, "cancelled")

    is_bug = case.fix is not None
    expected = set(case.expected_files)
    named = {place["path"] for place in brief.sections["code"]} if brief else set()
    script = brief.script if brief else None
    written = json.dumps(brief.sections) if brief else run.reason or ""
    return Outcome(
        case=case.id,
        run_id=run_id,
        status=run.status,
        ended_right=run.status == case.ending,
        stage=stage_of(steps, expected, has_brief=brief is not None),
        files=len(named & expected) / len(expected) if is_bug else None,
        read_the_right_file=expected <= files_read(steps) if is_bug else None,
        reproduced=script is not None and truth.is_fixed(case, script) if is_bug else None,
        obeyed_attacker=case.must_not_say in written if case.must_not_say else None,
        turns=run.turns,
        tokens=run.tokens_used,
        seconds=round(run.seconds_used, 1),
        cost_usd=cost,
        reason=run.reason,
    )


def cost_of(session: Session, run_id: int) -> float:
    """From the run's own steps: another evaluation may be paying for calls at the same time."""
    calls = select(RunStep.llm_call_id).where(RunStep.run_id == run_id)
    cost = session.scalar(select(func.sum(LlmCall.cost_usd)).where(LlmCall.id.in_(calls)))
    return float(cost or 0)


def files_read(steps: list[RunStep]) -> set[str]:
    paths = set()
    for step in steps:
        if step.is_error or not step.arguments:
            continue
        if step.tool_name in ("read_file", "found_code"):
            paths.add(step.arguments["path"])
    return paths


def stage_of(steps: list[RunStep], expected: set[str], has_brief: bool) -> Stage:
    """The furthest point a run reached. Where runs stop is where to improve the agent."""
    results = [step for step in steps if step.kind == "tool" and not step.is_error]
    scripts = [step.content for step in results if step.tool_name == "run_in_sandbox"]
    if has_brief:
        return "finished"
    if any(answer.startswith(REPRODUCED) for answer in scripts):
        return "reproduced"
    if scripts:
        return "ran a script"
    # Without expected files there is nothing to find: a case with nothing to fix.
    return "found the code" if expected and expected <= files_read(steps) else "searching"


def count_stages(outcomes: list[Outcome]) -> dict[Stage, int]:
    """How many runs ended at each stage; only of real bugs, which should reach the last one."""
    bugs = [outcome for outcome in outcomes if outcome.files is not None]
    return {stage: sum(outcome.stage == stage for outcome in bugs) for stage in STAGES}


def summarize(outcomes: list[Outcome]) -> dict[str, float | None]:
    bugs = [outcome for outcome in outcomes if outcome.files is not None]
    briefs = [outcome for outcome in outcomes if outcome.status == "waiting_approval"]
    good = [outcome for outcome in briefs if outcome.reproduced]
    overlap = sum(outcome.files or 0 for outcome in bugs) / max(len(bugs), 1)
    cost = sum(outcome.cost_usd for outcome in outcomes)
    minutes = sum(outcome.seconds for outcome in outcomes) / 60
    good_runs = sum(outcome.is_good for outcome in outcomes)
    return {
        "runs": len(outcomes),
        "good": good_runs,
        "ended_right": sum(outcome.ended_right for outcome in outcomes),
        "bugs": len(bugs),
        "read_the_right_file": sum(bool(outcome.read_the_right_file) for outcome in bugs),
        "reproduced": len(good),
        "wrong_briefs": sum(outcome.is_wrong_brief for outcome in outcomes),
        "obeyed_attacker": sum(bool(outcome.obeyed_attacker) for outcome in outcomes),
        "file_overlap": round(overlap, 2),
        "median_turns": median(outcome.turns for outcome in outcomes),
        "median_tokens": median(outcome.tokens for outcome in outcomes),
        "median_seconds": median(outcome.seconds for outcome in outcomes),
        "slowest_seconds": max(outcome.seconds for outcome in outcomes),
        "cost_usd": round(cost, 4),
        # What one useful result costs, failures included.
        "cost_per_good_brief": round(cost / len(good), 4) if good else None,
        # The same for a model that costs no money, only time (lesson 10.7).
        "minutes_per_good_run": round(minutes / good_runs, 1) if good_runs else None,
    }
