"""The Issue Brief: how a run ends, and what a person has to add (lesson 8.7).

The model fills in a form. What can be checked without believing it is checked before the
form is accepted: files, lines and quotes have to exist, and the reproduction is taken from
what the sandbox showed, not from what the model says about it. A brief never contains a fix.
"""

import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from atlas.agent.codebase import ProjectFiles
from atlas.agent.projects import project_for
from atlas.agent.runs import RunState
from atlas.agent.toolbox import ToolError
from atlas.agent.workbench import REPRODUCED
from atlas.answer import github_url
from atlas.models import AgentRun, Approval, IssueBrief

FORM = ConfigDict(extra="forbid")


class CodePlace(BaseModel):
    model_config = FORM

    path: str = Field(max_length=300)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    why: str = Field(min_length=10, max_length=300, description="What this code does wrong")


class Convention(BaseModel):
    model_config = FORM

    path: str = Field(max_length=300, description="For example AGENTS.md or CONTRIBUTING.md")
    quote: str = Field(min_length=10, max_length=300, description="Copied from it, word by word")


class BriefDraft(BaseModel):
    """Finish: the issue is a real problem that you reproduced. A person continues from here
    and writes the fix, so describe the way in words, never in code."""

    model_config = FORM

    summary: str = Field(
        min_length=80,
        max_length=1_500,
        description="3 to 5 plain sentences: what happens, what should happen, why it doesn't",
    )
    why_actionable: str = Field(
        min_length=20, max_length=800, description="Who meets this problem in real use, and how"
    )
    code: list[CodePlace] = Field(min_length=1, max_length=8)
    conventions: list[Convention] = Field(
        max_length=8, description="Rules of the project that this change has to follow"
    )
    test_file: str = Field(max_length=300, description="The existing test file to extend")
    approach: list[str] = Field(min_length=1, max_length=8, description="Steps, without code")
    open_questions: list[str] = Field(max_length=5, description="What to ask the maintainers")


class NotActionable(BaseModel):
    """Finish: there is nothing to fix here. Use it when the issue can't be reproduced, comes
    from wrong use or an unsupported version, or is only a matter of taste."""

    model_config = FORM

    reason: str = Field(min_length=40, max_length=1_500, description="What you tried and saw")


# The tools that end a run, and the status they end it in.
ENDINGS = {"submit_brief": "waiting_approval", "report_not_actionable": "not_actionable"}


@dataclass(frozen=True)
class Reproduction:
    script: str
    output: str


def reproduction_of(run: RunState) -> Reproduction | None:
    """The newest script of this run that failed as described, by the sandbox's judgment."""
    for message in reversed(run.conversation):
        if message.answers is None or not message.content.startswith(REPRODUCED):
            continue
        if message.answers.name == "run_in_sandbox":
            return Reproduction(message.answers.arguments["script"], message.content)
    return None


def check_draft(draft: BriefDraft, files: ProjectFiles) -> None:
    """Raise a ToolError that lists everything that can be shown to be wrong."""
    problems = [problem for place in draft.code for problem in problems_with_place(place, files)]
    for rule in draft.conventions:
        text = files.read(rule.path)
        if text is None:
            problems.append(f"There is no file {rule.path}.")
        elif not is_quoted(rule.quote, text):
            problems.append(f"{rule.path} doesn't contain this quote: {rule.quote}")
    if files.read(draft.test_file) is None:
        problems.append(f"There is no test file {draft.test_file}.")
    prose = [draft.summary, draft.why_actionable, *draft.approach, *draft.open_questions]
    if any(looks_like_code(text) for text in prose):
        problems.append("Describe the approach in words. The person writes the code.")
    if problems:
        raise ToolError("The brief was not accepted. " + " ".join(problems))


def problems_with_place(place: CodePlace, files: ProjectFiles) -> list[str]:
    text = files.read(place.path)
    if text is None:
        return [f"There is no file {place.path}."]
    length = len(text.splitlines())
    is_inside = place.start_line <= place.end_line <= length
    if not is_inside:
        return [f"{place.path} has {length} lines, not {place.start_line}-{place.end_line}."]
    return []


def is_quoted(quote: str, text: str) -> bool:
    """Whether the words are there; line breaks and indentation don't matter."""
    return " ".join(quote.split()) in " ".join(text.split())


def looks_like_code(text: str) -> bool:
    is_block = "```" in text or "diff --git" in text or "@@ -" in text
    statement = r"^\s*(def |class |import |from \S+ import |return |(if|for|while) .*:\s*$)"
    return is_block or re.search(statement, text, re.MULTILINE) is not None


# ---------- What the person adds ----------

COPIED_WORDS = 8


def copied_from(explanation: str, brief: IssueBrief) -> str | None:
    """The first run of words that the explanation shares with the brief, if it is long."""
    sections = brief.sections
    prose = [sections["summary"], sections["why_actionable"], *sections["approach"]]
    prose += [place["why"] for place in sections["code"]]
    theirs = " ".join(words_in(" ".join(prose)))
    mine = words_in(explanation)
    for start in range(len(mine) - COPIED_WORDS + 1):
        phrase = " ".join(mine[start : start + COPIED_WORDS])
        if f" {phrase} " in f" {theirs} ":
            return phrase
    return None


def words_in(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


# ---------- The document ----------


def as_markdown(run: AgentRun, brief: IssueBrief, approval: Approval | None) -> str:
    repo = run.repo.full_name
    project = project_for(repo)
    draft = BriefDraft.model_validate(brief.sections)
    issue_url = f"https://github.com/{repo}/issues/{run.issue_number}"

    places = []
    for place in draft.code:
        url = github_url(repo, run.commit, place.path, place.start_line, place.end_line)
        places.append(f"[{place.path}:{place.start_line}-{place.end_line}]({url}): {place.why}")
    rules = [f'{rule.path}: "{rule.quote}"' for rule in draft.conventions]
    checks = [f"pytest {draft.test_file} -vvv", *project.checks]
    explanation = approval.explanation if approval else "(missing: the brief isn't approved yet)"

    return "\n\n".join(
        [
            f"# Issue Brief: {run.issue_title}",
            f"Issue: [{repo}#{run.issue_number}]({issue_url})  \n"
            f"Commit: `{run.commit}`  \n"
            f"Run {run.id}, {brief.created_at:%Y-%m-%d}",
            f"## Summary\n\n{draft.summary}",
            f"## Is it actionable?\n\nYes. {draft.why_actionable}",
            f"## Where in the code\n\n{as_list(places)}",
            f"## Conventions that apply\n\n{as_list(rules)}",
            f"## Set up and run the checks\n\n{as_code([*project.setup, *checks], 'bash')}",
            f"## Reproduction\n\n{reproduction_section(brief)}",
            f"## Suggested approach\n\n{as_list(draft.approach)}",
            f"## Open questions\n\n{as_list(draft.open_questions)}",
            f"## Your explanation\n\n{explanation}",
            f"---\n\n{project.rules}\n\nAtlas wrote this brief. You write the code, the "
            "description of the pull request and every reply.",
        ]
    )


def reproduction_section(brief: IssueBrief) -> str:
    if brief.script is None or brief.output is None:
        return "**Could not reproduce**: Atlas has no sandbox for this project."
    return (
        "**Fails as described**, checked twice in a sandbox.\n\n"
        f"{as_code([brief.script.strip()], 'python')}\n\n{as_code([brief.output.strip()], 'text')}"
    )


def as_list(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items) or "None."


def as_code(lines: list[str], language: str) -> str:
    return "\n".join([f"```{language}", *lines, "```"])
