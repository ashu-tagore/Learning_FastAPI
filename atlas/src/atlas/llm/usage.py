"""What each person's model calls cost, and the daily limit on it (lesson 8.3).

    check_spending(session, chat, user_id, limit)   raises SpendingRefused; call it before a model
    usage_by_day(session, user_id, first_day)       one row per day and purpose

Both read the cost log that `calls.record` writes. A day is a day in UTC, the same for
everybody: the limit protects whoever pays the bill, and they have one.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Date, Row, case, cast, func, select
from sqlalchemy.orm import Session

from atlas.llm import ChatProvider
from atlas.llm.calls import price_is_known
from atlas.models import LlmCall

DAY = cast(func.timezone("UTC", LlmCall.created_at), Date)
# One call without a price makes the sum unknown. SUM alone would leave it out, and show a
# total that is too low.
COST = case((func.count() == func.count(LlmCall.cost_usd), func.sum(LlmCall.cost_usd)))


class SpendingRefused(Exception):
    """This person's next model call may not be made now. The text is for them."""


class DailyLimitReached(SpendingRefused):
    pass


class CostUnknown(SpendingRefused):
    """There is a limit, and no way to tell whether it is kept."""


def check_spending(
    session: Session, chat: ChatProvider, user_id: int, limit_usd: Decimal | None
) -> None:
    """Refuse a call once today's recorded cost has reached the limit.

    Calls that run at the same moment don't see each other, and what a call will cost is only
    known afterwards. So the last ones can go over the limit, by what they cost themselves.
    """
    is_free = chat.provider == "ollama"
    if limit_usd is None or is_free:
        return
    if not price_is_known(chat.provider, chat.model):
        raise CostUnknown(f"There is a daily limit, but Atlas has no price for {chat.model}.")
    spent = cost_today(session, user_id)
    if spent is None:
        raise CostUnknown("There is a daily limit, but one of today's calls has no known price.")
    if spent >= limit_usd:
        raise DailyLimitReached(
            f"Today's limit of ${limit_usd} is used up. It starts again at midnight UTC."
        )


def cost_today(session: Session, user_id: int) -> Decimal | None:
    """In dollars; None if the price of a call isn't known."""
    calls, cost = session.execute(
        select(func.count(), COST).where(
            LlmCall.user_id == user_id, LlmCall.created_at >= start_of_today()
        )
    ).one()
    return cost if calls else Decimal(0)


def usage_by_day(session: Session, user_id: int, first_day: date) -> Sequence[Row[Any]]:
    return session.execute(
        select(
            DAY.label("day"),
            LlmCall.purpose,
            func.count().label("calls"),
            func.sum(LlmCall.input_tokens).label("input_tokens"),
            func.sum(LlmCall.output_tokens).label("output_tokens"),
            COST.label("cost_usd"),
        )
        .where(
            LlmCall.user_id == user_id,
            LlmCall.created_at >= datetime.combine(first_day, datetime.min.time(), UTC),
        )
        .group_by(DAY, LlmCall.purpose)
        .order_by(DAY.desc(), LlmCall.purpose)
    ).all()


def start_of_today() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def next_reset() -> datetime:
    return start_of_today() + timedelta(days=1)
