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
from decimal import Decimal

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.briefs import ENDINGS, reproduction_in
from atlas.agent.context import SAME_AGAIN, what_to_read
from atlas.agent.phases import Phase
from atlas.agent.runs import (
    RunState,
    RunTaken,
    add_step,
    change_status,
    claim_run,
    hand_over,
    load_run,
    retry_later,
)
from atlas.llm import ChatProvider, ChatRequest, Message, ToolCall, tool_result, user
from atlas.llm.usage import SpendingRefused, check_spending
from atlas.models import IssueBrief

logger = logging.getLogger("atlas.agent")

# Claude thinks inside this limit too, so it is far more than an answer needs.
MAX_TOKENS = 4096
MAX_ATTEMPTS = 3
MAX_REMINDERS = 2
RETRY_SECONDS = 30
POLL_SECONDS = 2.0


@dataclass(frozen=True)
class AgentContext:
    session_factory: sessionmaker[Session]
    chat: ChatProvider
    # What the model is told, reads and may use, at this point of a run.
    phase_for: Callable[[RunState], Phase]
    # What one person may spend in a day, over all their runs and questions.
    daily_limit_usd: Decimal | None = None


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

    if state.unanswered:
        return _run_a_tool(ctx, state, state.unanswered[0])
    return _ask_the_model(ctx, state)


def _run_a_tool(ctx: AgentContext, state: RunState, call: ToolCall) -> bool:
    started = time.monotonic()
    phase = ctx.phase_for(state)
    if was_answered(phase.conversation, call):
        result = tool_result(call, SAME_AGAIN, is_error=True)
    else:
        result = phase.toolbox.run(call)
    is_the_end = call.name in ENDINGS and not result.is_error
    with ctx.session_factory() as session, session.begin():
        add_step(session, state, result, time.monotonic() - started)
        if is_the_end:
            end_run(session, state, call)
    return not is_the_end


def was_answered(conversation: list[Message], call: ToolCall) -> bool:
    """Whether the model asks for exactly what it already got. Looking and running give the
    same answer again. An ending is different: it may be accepted now."""
    if call.name in ENDINGS:
        return False
    answered = [message.answers for message in conversation if message.answers]
    return any((old.name, old.arguments) == (call.name, call.arguments) for old in answered)


def end_run(session: Session, state: RunState, call: ToolCall) -> None:
    """Keep what the model finished with. Its last step is saved in the same transaction."""
    if call.name == "report_not_actionable":
        change_status(session, state.id, ENDINGS[call.name], call.arguments["reason"])
        return
    shown = reproduction_in(state.conversation)
    session.add(
        IssueBrief(
            run_id=state.id,
            sections=call.arguments,
            script=shown.script if shown else None,
            output=shown.output if shown else None,
        )
    )
    change_status(session, state.id, ENDINGS[call.name])


def _ask_the_model(ctx: AgentContext, state: RunState) -> bool:
    try:
        with ctx.session_factory() as session:
            check_spending(session, ctx.chat, state.user_id, ctx.daily_limit_usd)
    except SpendingRefused as refusal:
        # Paused, not failed: what it found is paid for, and tomorrow it can go on.
        with ctx.session_factory() as session, session.begin():
            change_status(session, state.id, "paused", f"{refusal} Resume the run after that.")
        return False

    phase = ctx.phase_for(state)
    started = time.monotonic()
    # Minutes may pass here. No transaction is open meanwhile (lesson 7.4).
    reply = ctx.chat.complete(
        ChatRequest(
            messages=what_to_read(phase.conversation),
            system=phase.system,
            max_tokens=MAX_TOKENS,
            tools=phase.toolbox.specs,
            purpose="agent",
        )
    )
    with ctx.session_factory() as session, session.begin():
        add_step(session, state, reply.as_message(), time.monotonic() - started, reply)
        if reply.stop_reason == "tool_use":
            return True
        if reply.stop_reason != "end":
            # A tool call in such a reply may be incomplete, so none is run.
            change_status(session, state.id, "failed", f"The model stopped: {reply.stop_reason}.")
            return False

        # It talked instead of finishing. Small models do, and a reminder usually helps.
        if state.reminders >= MAX_REMINDERS:
            change_status(session, state.id, "failed", "The model stopped without a brief.")
            return False
        with_its_answer = load_run(session, state.id)
        assert with_its_answer is not None  # add_step has just found it
        add_step(session, with_its_answer, user(phase.reminder), seconds=0)
    return True
