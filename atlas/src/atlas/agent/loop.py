"""The agent loop, one durable step at a time (lessons 8.1 and 8.3).

    atlas agent-worker      take runs from the database and work on them

A step is one reply of the model, or one tool. It is saved before the next one starts, so
stopping at any moment loses at most the step in progress. Which step comes next follows
from the saved ones alone: another process, or this one after a restart, goes on from there.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.codebase import Codebase, ReadFile, SearchCodebase
from atlas.agent.runs import (
    RunState,
    RunTaken,
    add_step,
    change_status,
    claim_run,
    finish_run,
    hand_over,
    load_run,
    retry_later,
)
from atlas.agent.toolbox import Tool, ToolBox
from atlas.llm import ChatProvider, ChatRequest

logger = logging.getLogger("atlas.agent")

SYSTEM = """You investigate an issue of an open source project, so that a person can work on it.
Find facts with the tools; never answer from memory and never guess.
Search first, then read the most promising files. Answer these questions:
1. Which files and lines does the issue concern?
2. What does that code do today, and why does that lead to the issue?
3. What is still unclear?
Name files and lines. Do not write a patch or replacement code: the person does that.
When you know enough, reply in at most 200 words."""

# Claude thinks inside this limit too, so it is far more than an answer needs.
MAX_TOKENS = 4096
MAX_ATTEMPTS = 3
RETRY_SECONDS = 30
POLL_SECONDS = 2.0


@dataclass(frozen=True)
class AgentContext:
    session_factory: sessionmaker[Session]
    chat: ChatProvider
    # What an agent may use, for one repository.
    tools_for: Callable[[str], ToolBox]


def code_tools(codebase: Codebase) -> ToolBox:
    return ToolBox(
        [
            Tool("search_codebase", SearchCodebase, codebase.search),
            Tool("read_file", ReadFile, codebase.read),
        ]
    )


def work(ctx: AgentContext, stop: threading.Event, stop_when_idle: bool = False) -> int:
    """Take runs and work on them until `stop` is set; return how many were taken."""
    taken = 0
    while not stop.is_set():
        try:
            with ctx.session_factory() as session, session.begin():
                run_id = claim_run(session)
            if run_id is not None:
                taken += 1
                advance(ctx, run_id, stop)
                continue
        except OperationalError:
            # The database is away. The run keeps its steps, and its lease ends by itself.
            logger.exception("database unreachable")
        if stop_when_idle:
            break
        stop.wait(POLL_SECONDS)
    return taken


def advance(ctx: AgentContext, run_id: int, stop: threading.Event) -> None:
    """Take steps until the run is over, or paused, or this worker has to stop."""
    while not stop.is_set():
        try:
            goes_on = take_step(ctx, run_id)
        except RunTaken:
            logger.info("run taken by somebody else", extra={"run_id": run_id})
            return
        except OperationalError:
            raise
        except Exception:
            # The model is unreachable, or a tool is broken: not something the model can fix.
            logger.exception("step failed", extra={"run_id": run_id})
            with ctx.session_factory() as session, session.begin():
                retry_later(session, run_id, timedelta(seconds=RETRY_SECONDS))
            return
        if not goes_on:
            return
    with ctx.session_factory() as session, session.begin():
        hand_over(session, run_id)


def take_step(ctx: AgentContext, run_id: int) -> bool:
    """Do the next thing and save it. Returns whether there is more to do."""
    with ctx.session_factory() as session:
        state = load_run(session, run_id)
    if state is None or state.status != "running":
        return False

    problem = state.used_up
    if state.attempts > MAX_ATTEMPTS:
        problem = f"The same step failed {MAX_ATTEMPTS} times."
    if problem is not None:
        with ctx.session_factory() as session, session.begin():
            change_status(session, run_id, "failed", problem)
        return False

    waiting = state.unanswered
    if waiting:
        started = time.monotonic()
        result = ctx.tools_for(state.repo).run(waiting[0])
        with ctx.session_factory() as session, session.begin():
            add_step(session, state, result, time.monotonic() - started)
        return True
    return _ask_the_model(ctx, state)


def _ask_the_model(ctx: AgentContext, state: RunState) -> bool:
    started = time.monotonic()
    # Minutes may pass here. No transaction is open meanwhile (lesson 7.4).
    reply = ctx.chat.complete(
        ChatRequest(
            messages=state.conversation,
            system=SYSTEM,
            max_tokens=MAX_TOKENS,
            tools=ctx.tools_for(state.repo).specs,
            purpose="agent",
        )
    )
    with ctx.session_factory() as session, session.begin():
        add_step(session, state, reply.as_message(), time.monotonic() - started, reply)
        if reply.stop_reason == "tool_use":
            return True
        if reply.stop_reason == "end":
            finish_run(session, state.id, reply.text)
        else:
            # A tool call in such a reply may be incomplete, so none is run.
            change_status(session, state.id, "failed", f"The model stopped: {reply.stop_reason}.")
    return False
