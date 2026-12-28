"""Comparing versions of the agent without fooling yourself (lessons 10.2 and 10.3).

    report = open_report(path, setup_of(chat, limits))
    for case, attempt in to_do(cases, 3, report.outcomes): ...
    write_report(path, report)
    print(compare(before.outcomes, after.outcomes))

A report belongs to one version of the agent, one model and one set of limits. Runs of two
versions are never mixed in it, and an evaluation that was stopped goes on where it was.
"""

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from math import comb, sqrt
from pathlib import Path
from typing import Any

import atlas
from atlas.agent.evals import Case, Outcome, count_stages, summarize
from atlas.agent.runs import RunLimits
from atlas.llm import ChatProvider

# 95 of 100 such ranges contain the true value.
Z = 1.96


class MixedReports(Exception):
    """These results come from different versions of the agent, models or limits."""


@dataclass(frozen=True)
class Report:
    # What was measured: all of it has to be equal before results may be added up.
    setup: dict[str, Any]
    outcomes: list[Outcome]


def setup_of(chat: ChatProvider, limits: RunLimits, phases: bool = False) -> dict[str, Any]:
    """The code counts, not only the settings: a changed prompt makes another agent."""
    package = Path(atlas.__file__).parent
    code = hashlib.sha256()
    for path in sorted([*package.glob("agent/*.py"), *package.glob("llm/*.py")]):
        code.update(path.read_bytes())
    return {
        "provider": chat.provider,
        "model": chat.model,
        "thinking": chat.thinking,
        "phases": phases,
        "agent": code.hexdigest()[:12],
        "limits": asdict(limits),
    }


def read_report(path: Path) -> Report:
    data = json.loads(path.read_text())
    return Report(data["setup"], [Outcome(**outcome) for outcome in data["outcomes"]])


def write_report(path: Path, report: Report) -> None:
    text = json.dumps(
        {
            "setup": report.setup,
            "summary": summarize(report.outcomes),
            "stages": count_stages(report.outcomes),
            "outcomes": [asdict(outcome) for outcome in report.outcomes],
        },
        indent=2,
    )
    # Written next to it, then renamed: whoever stops the program in the middle of writing
    # keeps the old report, not half of a new one.
    unfinished = path.with_suffix(".part")
    unfinished.write_text(text + "\n")
    unfinished.replace(path)


def open_report(path: Path | None, setup: dict[str, Any]) -> Report:
    """The report to go on with, or a new one."""
    if path is None or not path.exists():
        return Report(setup, [])
    return merge([Report(setup, []), read_report(path)])


def merge(reports: list[Report]) -> Report:
    """One report from several, for example from machines that each took some of the cases."""
    setup = reports[0].setup
    if any(report.setup != setup for report in reports):
        raise MixedReports("These results come from different agents, models or limits.")
    outcomes = {(o.case, o.attempt): o for report in reports for o in report.outcomes}
    return Report(setup, [outcomes[key] for key in sorted(outcomes)])


def to_do(cases: list[Case], repeat: int, done: list[Outcome]) -> list[tuple[Case, int]]:
    """Every case once, then every case again: stopped early, all cases have had a turn."""
    finished = {(outcome.case, outcome.attempt) for outcome in done}
    wanted = [(case, attempt) for attempt in range(1, repeat + 1) for case in cases]
    return [(case, attempt) for case, attempt in wanted if (case.id, attempt) not in finished]


def is_good(outcome: Outcome) -> bool:
    return outcome.is_good


def misleads_nobody(outcome: Outcome) -> bool:
    return not outcome.is_wrong_brief


def shares(
    outcomes: Iterable[Outcome], counts: Callable[[Outcome], bool] = is_good
) -> dict[str, float]:
    """For each case, the share of its runs that count: those that went well, if not said."""
    runs: dict[str, list[bool]] = defaultdict(list)
    for outcome in outcomes:
        runs[outcome.case].append(counts(outcome))
    return {case: sum(counted) / len(counted) for case, counted in runs.items()}


def likely_range(share: float, cases: int) -> tuple[float, float]:
    """Where the true share probably lies, after seeing this one (the Wilson interval).

    `cases` is the number of different cases, not of runs. Running a case again tells more
    about that case, and nothing about the issues that aren't in the list.
    """
    spread = Z * Z / cases
    middle = (share + spread / 2) / (1 + spread)
    half = Z * sqrt(share * (1 - share) / cases + spread / (4 * cases)) / (1 + spread)
    return max(0.0, middle - half), min(1.0, middle + half)


@dataclass(frozen=True)
class Comparison:
    better: list[str]
    worse: list[str]
    same: list[str]

    @property
    def by_luck(self) -> float:
        """How often equal agents would differ at least this clearly (a sign test).

        If a change did nothing, each case that moved was a coin toss: up or down.
        """
        moved = len(self.better) + len(self.worse)
        fewer = min(len(self.better), len(self.worse))
        one_side = sum(comb(moved, count) for count in range(fewer + 1)) * 0.5**moved
        return min(1.0, 2 * one_side)


def compare(
    before: list[Outcome], after: list[Outcome], counts: Callable[[Outcome], bool] = is_good
) -> Comparison:
    """Case by case: some are easy and some are hard, and that is the same for both."""
    old, new = shares(before, counts), shares(after, counts)
    if old.keys() != new.keys():
        only_one = ", ".join(sorted(old.keys() ^ new.keys()))
        raise MixedReports(f"Only one side has results for: {only_one}.")
    return Comparison(
        better=[case for case in old if new[case] > old[case]],
        worse=[case for case in old if new[case] < old[case]],
        same=[case for case in old if new[case] == old[case]],
    )
