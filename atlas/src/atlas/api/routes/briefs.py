"""Issue Briefs: read one, or take it home as Markdown (lesson 8.7)."""

from fastapi import APIRouter, Response, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from atlas.agent.briefs import as_markdown
from atlas.api.deps import CurrentUser, SessionDep
from atlas.api.errors import ApiError
from atlas.api.schemas import BriefOut
from atlas.models import AgentRun, IssueBrief, User

router = APIRouter(prefix="/briefs", tags=["agent runs"])


async def get_own_brief(session: SessionDep, brief_id: int, user: User) -> IssueBrief:
    brief = await session.scalar(
        select(IssueBrief)
        .join(IssueBrief.run)
        .where(IssueBrief.id == brief_id, AgentRun.user_id == user.id)
        .options(
            selectinload(IssueBrief.run).selectinload(AgentRun.repo),
            selectinload(IssueBrief.run).selectinload(AgentRun.approval),
        )
    )
    if brief is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "brief_not_found", f"Brief {brief_id} not found")
    return brief


# `:int`, because without it the first route would also take "7.md", and refuse it.
@router.get("/{brief_id:int}")
async def read_brief(brief_id: int, user: CurrentUser, session: SessionDep) -> BriefOut:
    brief = await get_own_brief(session, brief_id, user)
    return BriefOut(
        id=brief.id,
        run_id=brief.run_id,
        approved=brief.run.status == "done",
        markdown=as_markdown(brief.run, brief, brief.run.approval),
        created_at=brief.created_at,
    )


@router.get("/{brief_id:int}.md", response_class=Response)
async def download_brief(brief_id: int, user: CurrentUser, session: SessionDep) -> Response:
    """The finished document. Only after approval: until then it lacks your explanation."""
    brief = await get_own_brief(session, brief_id, user)
    if brief.run.status != "done":
        raise ApiError(
            status.HTTP_409_CONFLICT, "not_approved", "Approve the brief before you take it home"
        )
    name = f"issue-{brief.run.issue_number}-brief.md"
    return Response(
        as_markdown(brief.run, brief, brief.run.approval),
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
