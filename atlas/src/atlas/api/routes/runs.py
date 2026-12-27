"""Agent runs: start one, watch it, and stop it (lesson 8.3).

The API only writes down what should happen. The agent worker does the work.
"""

from asyncio import sleep
from collections.abc import AsyncIterator
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from atlas.agent.briefs import copied_from
from atlas.agent.runs import (
    NotIndexed,
    RunExists,
    RunLimits,
    TooManyRuns,
    change_status,
    create_run,
)
from atlas.api.deps import CurrentUser, SessionDep, SettingsDep
from atlas.api.errors import ApiError
from atlas.api.routes.issues import get_issue_or_404
from atlas.api.schemas import (
    ApproveIn,
    RejectIn,
    RunCreate,
    RunDetail,
    RunOut,
    RunStatus,
    RunStepOut,
)
from atlas.models import AgentRun, Approval, RunStep, User

router = APIRouter(prefix="/runs", tags=["agent runs"])

RUNS_SHOWN = 50
STILL_WORKING = ("queued", "running", "paused")


def run_out(run: AgentRun) -> RunOut:
    return RunOut(
        id=run.id,
        repo=run.repo.full_name,
        issue_number=run.issue_number,
        issue_title=run.issue_title,
        commit=run.commit,
        status=cast(RunStatus, run.status),  # a check in the database keeps it to these
        reason=run.reason,
        brief_id=run.brief.id if run.brief else None,
        turns=run.turns,
        max_turns=run.max_turns,
        tokens_used=run.tokens_used,
        token_budget=run.token_budget,
        seconds_used=run.seconds_used,
        max_seconds=run.max_seconds,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


async def get_own_run(session: SessionDep, run_id: int, user: User) -> AgentRun:
    run = await session.scalar(
        select(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.user_id == user.id)
        .options(selectinload(AgentRun.repo), selectinload(AgentRun.brief))
        # After a change of status, read the row again instead of answering from memory.
        .execution_options(populate_existing=True)
    )
    # Someone else's run gets the same 404 as a missing one: no hint that it exists.
    if run is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "run_not_found", f"Run {run_id} not found")
    return run


async def run_to_watch(run_id: int, user: CurrentUser, session: SessionDep) -> AgentRun:
    """Checked before the stream starts, so that a missing run is a 404."""
    return await get_own_run(session, run_id, user)


@router.post("", status_code=status.HTTP_201_CREATED)
async def start_run(
    body: RunCreate, user: CurrentUser, session: SessionDep, settings: SettingsDep
) -> RunOut:
    issue = await get_issue_or_404(session, body.issue_id)
    limits = RunLimits(
        settings.agent_max_turns, settings.agent_token_budget, settings.agent_max_minutes * 60
    )
    try:
        run = await session.run_sync(create_run, user.id, issue, limits)
    except NotIndexed:
        raise ApiError(
            status.HTTP_409_CONFLICT, "not_indexed", "This repository has not been read yet"
        ) from None
    except RunExists:
        raise ApiError(
            status.HTTP_409_CONFLICT, "run_exists", "You already have a run for this issue"
        ) from None
    except TooManyRuns:
        raise ApiError(
            status.HTTP_409_CONFLICT, "too_many_runs", "Finish or cancel another run first"
        ) from None
    run_id = run.id
    await session.commit()
    return run_out(await get_own_run(session, run_id, user))


@router.get("")
async def list_runs(user: CurrentUser, session: SessionDep) -> list[RunOut]:
    runs = await session.scalars(
        select(AgentRun)
        .where(AgentRun.user_id == user.id)
        .options(selectinload(AgentRun.repo), selectinload(AgentRun.brief))
        .order_by(AgentRun.id.desc())
        .limit(RUNS_SHOWN)
    )
    return [run_out(run) for run in runs]


@router.get("/{run_id}")
async def read_run(run_id: int, user: CurrentUser, session: SessionDep) -> RunDetail:
    run = await get_own_run(session, run_id, user)
    steps = await session.scalars(
        select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.ordinal)
    )
    return RunDetail(
        **run_out(run).model_dump(), steps=[RunStepOut.model_validate(step) for step in steps]
    )


async def move(
    session: SessionDep,
    run_id: int,
    user: User,
    new_status: str,
    approval: Approval | None = None,
) -> RunOut:
    run = await get_own_run(session, run_id, user)
    changed = await session.run_sync(change_status, run_id, new_status)
    if not changed:
        raise ApiError(
            status.HTTP_409_CONFLICT, "wrong_status", f"The run is {run.status} at the moment"
        )
    if approval is not None:
        session.add(approval)
    await session.commit()
    return run_out(await get_own_run(session, run_id, user))


@router.post("/{run_id}/pause")
async def pause_run(run_id: int, user: CurrentUser, session: SessionDep) -> RunOut:
    """Stop after the step in progress. The run keeps everything it found."""
    return await move(session, run_id, user, "paused")


@router.post("/{run_id}/resume")
async def resume_run(run_id: int, user: CurrentUser, session: SessionDep) -> RunOut:
    return await move(session, run_id, user, "queued")


@router.post("/{run_id}/cancel")
async def cancel_run(run_id: int, user: CurrentUser, session: SessionDep) -> RunOut:
    """End the run for good. A step in progress is thrown away when it finishes."""
    return await move(session, run_id, user, "cancelled")


# ---------- A person decides (lesson 8.7) ----------


@router.post("/{run_id}/approve")
async def approve_run(
    run_id: int, body: ApproveIn, user: CurrentUser, session: SessionDep
) -> RunOut:
    """Accept the brief by explaining the problem in your own words."""
    run = await get_own_run(session, run_id, user)
    copied = copied_from(body.explanation, run.brief) if run.brief else None
    if copied is not None:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "explanation_copied",
            f'Use your own words. This is in the brief: "{copied}"',
        )
    approval = Approval(
        run_id=run_id, user_id=user.id, decision="approved", explanation=body.explanation
    )
    return await move(session, run_id, user, "done", approval)


@router.post("/{run_id}/reject")
async def reject_run(run_id: int, body: RejectIn, user: CurrentUser, session: SessionDep) -> RunOut:
    """The brief is no use. The run stays readable, and the issue can be tried again."""
    decision = Approval(
        run_id=run_id, user_id=user.id, decision="rejected", explanation=body.reason
    )
    return await move(session, run_id, user, "rejected", decision)


# ---------- Watching a run ----------

POLL_SECONDS = 1.0
# Then the stream ends, and the browser asks again from where it was. Without an end, a
# forgotten tab would keep a connection for days.
STREAM_SECONDS = 10 * 60


@router.get("/{run_id}/events", response_class=EventSourceResponse)
async def watch_run(
    run: Annotated[AgentRun, Depends(run_to_watch)],
    user: CurrentUser,
    session: SessionDep,
    last_event_id: Annotated[int, Header(ge=-1)] = -1,
) -> AsyncIterator[ServerSentEvent]:
    """Send each step as it is saved, and the run whenever its status changes.

    A `step` event has the step's number as its id. A client that lost the connection sends
    the last one as Last-Event-ID, and gets only what it missed.
    """
    run_id = run.id
    seen_status = None
    for _ in range(int(STREAM_SECONDS / POLL_SECONDS)):
        run = await get_own_run(session, run_id, user)
        new_steps = await session.scalars(
            select(RunStep)
            .where(RunStep.run_id == run_id, RunStep.ordinal > last_event_id)
            .order_by(RunStep.ordinal)
        )
        steps = [RunStepOut.model_validate(step) for step in new_steps]
        now = run_out(run)
        # Gives the connection back while this waits: hundreds may be watching.
        await session.commit()

        for step in steps:
            last_event_id = step.ordinal
            yield ServerSentEvent(event="step", data=step, id=str(step.ordinal))
        if now.status != seen_status:
            seen_status = now.status
            yield ServerSentEvent(event="run", data=now)
        if now.status not in STILL_WORKING:
            return
        await sleep(POLL_SECONDS)
