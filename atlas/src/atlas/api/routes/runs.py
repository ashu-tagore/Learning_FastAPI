"""Agent runs: start one, watch it, and stop it (lesson 8.3).

The API only writes down what should happen. The agent worker does the work.
"""

from typing import cast

from fastapi import APIRouter, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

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
from atlas.api.schemas import RunCreate, RunDetail, RunOut, RunStatus, RunStepOut
from atlas.models import AgentRun, RunStep, User

router = APIRouter(prefix="/runs", tags=["agent runs"])

RUNS_SHOWN = 50


def run_out(run: AgentRun) -> RunOut:
    return RunOut(
        id=run.id,
        repo=run.repo.full_name,
        issue_number=run.issue_number,
        issue_title=run.issue_title,
        commit=run.commit,
        status=cast(RunStatus, run.status),  # a check in the database keeps it to these
        reason=run.reason,
        answer=run.answer,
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
        .options(selectinload(AgentRun.repo))
        # After a change of status, read the row again instead of answering from memory.
        .execution_options(populate_existing=True)
    )
    # Someone else's run gets the same 404 as a missing one: no hint that it exists.
    if run is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "run_not_found", f"Run {run_id} not found")
    return run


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
        .options(selectinload(AgentRun.repo))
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


async def move(session: SessionDep, run_id: int, user: User, new_status: str) -> RunOut:
    run = await get_own_run(session, run_id, user)
    changed = await session.run_sync(change_status, run_id, new_status)
    if not changed:
        raise ApiError(
            status.HTTP_409_CONFLICT, "wrong_status", f"The run is {run.status} at the moment"
        )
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
