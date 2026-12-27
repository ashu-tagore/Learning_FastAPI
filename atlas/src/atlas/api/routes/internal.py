"""For Atlas's other services, not for people (lesson 9.5)."""

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from atlas.api.deps import SessionDep, SettingsDep
from atlas.api.errors import ApiError
from atlas.api.schemas import Recipient
from atlas.models import AgentRun, User


def require_courier(
    settings: SettingsDep, authorization: Annotated[str | None, Header()] = None
) -> None:
    expected = settings.courier_token
    # Compared as bytes: compare_digest refuses text with other characters than ASCII.
    is_courier = expected is not None and hmac.compare_digest(
        (authorization or "").encode(), f"Bearer {expected.get_secret_value()}".encode()
    )
    if not is_courier:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "not_a_service", "A service token is needed")


router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(require_courier)])


@router.get("/runs/{run_id}/recipient")
async def recipient_of(run_id: int, session: SessionDep) -> Recipient:
    """Whom to tell that the run's brief is ready. `email` is empty if nobody is to be told.

    Asked just before sending, so nobody else has to store an address or a preference.
    """
    found = (
        await session.execute(
            select(AgentRun, User)
            .join(User, User.id == AgentRun.user_id)
            .where(AgentRun.id == run_id)
            .options(joinedload(AgentRun.repo))
        )
    ).one_or_none()
    if found is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "run_not_found", f"Run {run_id} not found")
    run, user = found
    wants_to_know = run.status == "waiting_approval" and user.email_when_ready
    return Recipient(
        run_id=run.id,
        status=run.status,
        repo=run.repo.full_name,
        issue_number=run.issue_number,
        issue_title=run.issue_title,
        email=user.email if wants_to_know else None,
    )
