"""Private notes on issues (the review lesson's unguided build, 4.20).

A note points at repository + issue number rather than at the issue row, so it survives
the issue closing and being removed from the issues table (lesson 3.4's stretch).
"""

from typing import Annotated

from fastapi import APIRouter, Header, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select

from atlas.api import idempotency
from atlas.api.deps import CurrentUser, SessionDep
from atlas.api.errors import ApiError
from atlas.api.routes.issues import get_issue_or_404
from atlas.api.schemas import NoteCreate, NoteOut, NoteUpdate
from atlas.models import IssueNote, Repo, User

router = APIRouter(tags=["notes"])


def note_out(note: IssueNote, repo_full_name: str) -> NoteOut:
    return NoteOut(
        id=note.id,
        repo=repo_full_name,
        issue_number=note.issue_number,
        body=note.body,
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


async def get_own_note(session: SessionDep, note_id: int, user: User) -> IssueNote:
    # The owner is part of the query, so someone else's note gets the same 404 as a missing
    # one: no hint that it exists.
    note = await session.scalar(
        select(IssueNote).where(IssueNote.id == note_id, IssueNote.user_id == user.id)
    )
    if note is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "note_not_found", f"Note {note_id} not found")
    return note


async def repo_name(session: SessionDep, repo_id: int) -> str:
    repo = await session.get(Repo, repo_id)
    assert repo is not None  # foreign key guarantees it
    return repo.full_name


@router.post(
    "/issues/{issue_id}/notes", status_code=status.HTTP_201_CREATED, response_model=NoteOut
)
async def create_note(
    issue_id: int,
    body: NoteCreate,
    user: CurrentUser,
    session: SessionDep,
    request: Request,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> JSONResponse:
    previous = await idempotency.replay(session, user, idempotency_key, request.url.path, body)
    if previous is not None:
        return previous

    issue = await get_issue_or_404(session, issue_id)
    note = IssueNote(
        user_id=user.id, repo_id=issue.repo_id, issue_number=issue.number, body=body.body
    )
    session.add(note)
    await session.flush()
    await session.refresh(note)
    payload = note_out(note, await repo_name(session, issue.repo_id)).model_dump(mode="json")
    idempotency.remember(
        session, user, idempotency_key, request.url.path, body, status.HTTP_201_CREATED, payload
    )
    await session.commit()
    return JSONResponse(payload, status_code=status.HTTP_201_CREATED)


@router.get("/issues/{issue_id}/notes", response_model=list[NoteOut])
async def list_notes(issue_id: int, user: CurrentUser, session: SessionDep) -> list[NoteOut]:
    issue = await get_issue_or_404(session, issue_id)
    notes = await session.scalars(
        select(IssueNote)
        .where(
            IssueNote.user_id == user.id,
            IssueNote.repo_id == issue.repo_id,
            IssueNote.issue_number == issue.number,
        )
        .order_by(IssueNote.created_at)
    )
    name = await repo_name(session, issue.repo_id)
    return [note_out(note, name) for note in notes]


@router.patch("/notes/{note_id}", response_model=NoteOut)
async def update_note(
    note_id: int, body: NoteUpdate, user: CurrentUser, session: SessionDep
) -> NoteOut:
    note = await get_own_note(session, note_id, user)
    note.body = body.body
    await session.commit()
    await session.refresh(note)
    return note_out(note, await repo_name(session, note.repo_id))


@router.delete("/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_note(note_id: int, user: CurrentUser, session: SessionDep) -> Response:
    note = await get_own_note(session, note_id, user)
    await session.delete(note)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
