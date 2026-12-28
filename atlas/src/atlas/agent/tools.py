"""Which tools a run gets (lesson 8.6)."""

from collections.abc import Callable
from functools import lru_cache

from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.briefs import (
    BriefDraft,
    FoundCode,
    NotActionable,
    check_draft,
    check_places,
    check_report,
    reproduction_in,
)
from atlas.agent.codebase import Codebase, FindTests, ProjectFiles, ReadFile, SearchCodebase
from atlas.agent.runs import RunState
from atlas.agent.toolbox import Tool, ToolBox, ToolError
from atlas.agent.workbench import RunScript, RunTests, Workbench, package_of
from atlas.llm import EmbeddingProvider
from atlas.sandbox import Sandbox

SANDBOX_TOOLS = ("run_in_sandbox", "run_tests")
# Reproducing takes a few tries. A model that needs more is guessing.
MAX_SANDBOX_RUNS = 8


def make_tools(
    session_factory: sessionmaker[Session],
    embedder: EmbeddingProvider,
    # The archive of a repository at a commit.
    download: Callable[[str, str], bytes],
    sandbox_images: dict[str, str],
) -> Callable[[RunState], ToolBox]:
    # The same few megabytes at every step of a run.
    archive_of = lru_cache(maxsize=2)(download)

    def tools_for(run: RunState) -> ToolBox:
        source = archive_of(run.repo, run.commit)
        files = ProjectFiles(source)
        codebase = Codebase(session_factory, embedder, run.repo, files)
        tools = code_tools(codebase)
        image = sandbox_images.get(run.repo)
        if image is not None:
            # A request that was refused as a repetition ran nothing.
            used = [
                m
                for m in run.conversation
                if m.answers and m.answers.name in SANDBOX_TOOLS and not m.is_error
            ]
            workbench = Workbench(
                Sandbox(image),
                source,
                package=package_of(run.repo),
                runs_left=MAX_SANDBOX_RUNS - len(used),
            )
            tools += [
                Tool("run_in_sandbox", RunScript, workbench.run_script),
                Tool("run_tests", RunTests, workbench.run_tests),
            ]
        has_sandbox = image is not None

        def found_code(found: FoundCode) -> str:
            check_places(found, files)
            # Shown once more: this answer is what the next phase knows of the search.
            shown = [
                codebase.read(ReadFile(path=p.path, start_line=p.start_line, end_line=p.end_line))
                for p in found.code
            ]
            return "\n\n".join(shown)

        def submit(draft: BriefDraft) -> str:
            if has_sandbox and reproduction_in(run.conversation) is None:
                raise ToolError(
                    "No script has failed as described yet. Use run_in_sandbox first, or "
                    "report_not_actionable if the problem can't be reproduced."
                )
            check_draft(draft, files)
            return "Accepted. A person reads it now."

        def report(reason: NotActionable) -> str:
            check_report(reason, run, has_sandbox)
            return "Noted."

        tools += [
            Tool("found_code", FoundCode, found_code),
            Tool("submit_brief", BriefDraft, submit),
            Tool("report_not_actionable", NotActionable, report),
        ]
        return ToolBox(tools)

    return tools_for


def code_tools(codebase: Codebase) -> list[Tool]:
    """Only looking: these are also what MCP clients get."""
    return [
        Tool("search_codebase", SearchCodebase, codebase.search),
        Tool("read_file", ReadFile, codebase.read),
        Tool("find_tests", FindTests, codebase.find_tests),
    ]
