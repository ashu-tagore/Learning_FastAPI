"""What my model calls used, per day and feature, and how close I am to the limit (8.3)."""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query

from atlas.api.deps import CurrentUser, SessionDep, SettingsDep
from atlas.api.schemas import UsageOut, UsageRow
from atlas.llm.usage import cost_today, next_reset, start_of_today, usage_by_day

router = APIRouter(tags=["usage"])


@router.get("/usage")
async def read_usage(
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
) -> UsageOut:
    """The last days, today included, newest first. Days are days in UTC."""
    first_day = (start_of_today() - timedelta(days=days - 1)).date()
    rows = await session.run_sync(usage_by_day, user.id, first_day)
    return UsageOut(
        cost_today_usd=await session.run_sync(cost_today, user.id),
        daily_limit_usd=settings.daily_limit_usd,
        resets_at=next_reset(),
        days=[UsageRow.model_validate(row) for row in rows],
    )
