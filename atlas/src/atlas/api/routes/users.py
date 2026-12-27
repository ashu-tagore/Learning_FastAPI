"""The signed-in user's own account."""

from typing import Any, cast

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from atlas.api.deps import CurrentUser, SessionDep
from atlas.api.errors import ApiError
from atlas.api.limits import limit_per_user
from atlas.api.routes.issues import issue_out
from atlas.api.schemas import AccountDeletionRequest, FitOut, IssueOut, UserOut, UserUpdate
from atlas.models import Issue, IssueFit, User, saved_issues
from atlas.personal_data import delete_account, export_account
from atlas.security import verify_password

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserOut)
async def read_me(user: CurrentUser) -> User:
    return user


@router.patch("/me", response_model=UserOut)
async def update_me(changes: UserUpdate, user: CurrentUser, session: SessionDep) -> User:
    # exclude_unset: only the fields the client actually sent, so PATCH changes just those.
    for field, value in changes.model_dump(exclude_unset=True).items():
        setattr(user, field, value)
    await session.commit()
    await session.refresh(user)
    return user


@router.get("/me/saved-issues", response_model=list[IssueOut])
async def list_saved_issues(user: CurrentUser, session: SessionDep) -> list[IssueOut]:
    statement = (
        select(Issue)
        .join(saved_issues, saved_issues.c.issue_id == Issue.id)
        .where(saved_issues.c.user_id == user.id)
        .order_by(saved_issues.c.saved_at.desc())
        # Load every issue's labels and repo in one extra query each, not one per issue (N+1).
        .options(selectinload(Issue.labels), selectinload(Issue.repo))
    )
    return [issue_out(issue) for issue in await session.scalars(statement)]


@router.get("/me/fits", response_model=list[FitOut])
async def my_fits(user: CurrentUser, session: SessionDep, limit: int = 20) -> list[FitOut]:
    """Issues ranked by how well a model thinks they fit my skills profile, best first.

    Scored ahead of time, by a job that the scheduler queues (lesson 8.5): a model takes
    seconds per issue, far too long to wait for inside a request.
    """
    fits = await session.scalars(
        select(IssueFit)
        .where(IssueFit.user_id == user.id, IssueFit.score.is_not(None))
        .order_by(IssueFit.score.desc(), IssueFit.issue_id.desc())
        .limit(min(limit, 100))
        .options(
            selectinload(IssueFit.issue).selectinload(Issue.labels),
            selectinload(IssueFit.issue).selectinload(Issue.repo),
        )
    )
    return [
        FitOut(
            issue=issue_out(fit.issue),
            score=cast(int, fit.score),  # the query leaves the empty ones out
            reasons=fit.reasons,
            first_step=fit.first_step,
            model=fit.model,
        )
        for fit in fits
    ]


@router.get("/me/export", dependencies=[Depends(limit_per_user("export", 5))])
async def export_me(user: CurrentUser, session: SessionDep) -> dict[str, list[dict[str, Any]]]:
    """Everything Atlas stores about me, by table (lesson 7.11)."""
    return await session.run_sync(export_account, user.id)


@router.post(
    "/me/deletion",
    status_code=status.HTTP_204_NO_CONTENT,
    # It checks a password, so it's limited like a login (lesson 7.10).
    dependencies=[Depends(limit_per_user("deletion", 5))],
)
async def delete_me(
    body: AccountDeletionRequest, user: CurrentUser, session: SessionDep
) -> Response:
    """Delete my account and everything in it. It can't be undone (lesson 7.11)."""
    # A stolen access token must not be enough to destroy an account. Accounts that sign in
    # with GitHub have no password to ask for.
    if user.password_hash is not None:
        password_matches = await run_in_threadpool(
            verify_password, body.password or "", user.password_hash
        )
        if not password_matches:
            raise ApiError(
                status.HTTP_403_FORBIDDEN, "wrong_password", "Confirm with your current password"
            )
    await session.run_sync(delete_account, user.id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
