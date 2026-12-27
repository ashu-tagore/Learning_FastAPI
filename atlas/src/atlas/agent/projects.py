"""What Atlas knows about each project it writes briefs for (lesson 8.7).

Written by a person from the project's own documents, and checked again when those change.
A model would remember most of it, and get one command wrong.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Project:
    setup: tuple[str, ...]
    # Run before every pull request. The tests of the changed area come from the brief.
    checks: tuple[str, ...]
    rules: str


# From CONTRIBUTING.md and AGENTS.md, read on 2026-12-27.
IGNITE = Project(
    setup=(
        "conda create -n ignite python=3.11 && conda activate ignite",
        "pip install -e .",
        "pip install -r requirements-dev.txt",
        "pre-commit install",
    ),
    checks=("pre-commit run --all-files", "pyrefly check"),
    rules="Ignite's AGENTS.md: an agent must not open issues or pull requests, push, or write "
    "commit messages, descriptions or replies. You have to understand the task and be able to "
    "explain it. If you are unsure whether it is a bug, ask in the issue first.",
)

PROJECTS = {"pytorch/ignite": IGNITE}

UNKNOWN = Project(
    setup=(),
    checks=(),
    rules="Read the project's contributing guide first, and its rules about using AI.",
)


def project_for(repo: str) -> Project:
    return PROJECTS.get(repo, UNKNOWN)
