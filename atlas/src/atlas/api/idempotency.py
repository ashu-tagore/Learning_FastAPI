"""Idempotency keys: a client may safely retry a POST without creating something twice.

The client sends a unique `Idempotency-Key` header with a POST. The first time, Atlas
handles it and stores the response under that key. If the same key arrives again (say
the client's connection dropped before it saw the answer), Atlas replays the stored
response instead of acting again.
"""

import hashlib
from typing import Any

from fastapi import status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.api.errors import ApiError
from atlas.models import IdempotencyKey, User


def fingerprint(body: BaseModel) -> str:
    return hashlib.sha256(body.model_dump_json().encode()).hexdigest()


async def replay(
    session: AsyncSession, user: User, key: str | None, path: str, body: BaseModel
) -> JSONResponse | None:
    """The stored response for this key, or None if the request is new."""
    if key is None:
        return None
    # A copy sent at the same moment waits here for the first one's commit, and then finds
    # its response. Without the lock, both would act.
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    stored = await session.scalar(
        select(IdempotencyKey).where(IdempotencyKey.user_id == user.id, IdempotencyKey.key == key)
    )
    if stored is None:
        return None

    used_for_another_request = stored.request_path != path or stored.request_hash != fingerprint(
        body
    )
    if used_for_another_request:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "idempotency_key_reused",
            "This Idempotency-Key was already used for a different request",
        )
    return JSONResponse(stored.response_body, status_code=stored.response_status)


def remember(
    session: AsyncSession,
    user: User,
    key: str | None,
    path: str,
    body: BaseModel,
    status_code: int,
    response: Any,
) -> None:
    """Store the response in the same transaction as the change it describes."""
    if key is None:
        return
    session.add(
        IdempotencyKey(
            user_id=user.id,
            key=key,
            request_path=path,
            request_hash=fingerprint(body),
            response_status=status_code,
            response_body=response,
        )
    )
