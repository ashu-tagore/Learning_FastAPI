"""The shapes of data crossing the HTTP boundary: what clients send and what they get back.

Models (models.py) describe tables; schemas describe requests and responses. Keeping them
separate is what keeps fields like password_hash out of every response.
"""

import base64
import binascii
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, EmailStr, Field

# ---------- Domain types (lesson 4.3) ----------
# Each type is parsed once, at the edge. Code that receives an Email or a RepoFullName
# never re-checks it: an invalid value can't get that far.


def normalise_email(address: str) -> str:
    # Atlas treats addresses as case-insensitive and stores one form, so
    # "Ada@Example.com" and "ada@example.com" can't become two accounts.
    return address.lower()


Email = Annotated[EmailStr, AfterValidator(normalise_email)]

# The upper bound matters too: hashing is slow on purpose (lesson 4.7), so a megabyte
# "password" would make each login attempt expensive for the server.
Password = Annotated[str, Field(min_length=10, max_length=128)]

# "owner/name", as GitHub writes it; at most the 200 characters the repos column holds.
# The worker builds a folder path from it, so neither half may be "." or ".." (lesson 7.10).
REPO_NAME_PART = r"\.{0,2}[\w-][\w.-]*"
RepoFullName = Annotated[
    str,
    Field(
        pattern=f"^{REPO_NAME_PART}/{REPO_NAME_PART}$",
        max_length=200,
        examples=["pytorch/ignite"],
    ),
]

# Request bodies refuse fields they don't list. Silently ignoring them would hide client
# mistakes ("skils_profile") and attack attempts ("role": "admin", lesson 4.11) alike.
REQUEST_BODY = ConfigDict(extra="forbid")

# ---------- Users and authentication ----------


class UserCreate(BaseModel):
    model_config = REQUEST_BODY

    email: Email
    password: Password


class UserOut(BaseModel):
    # from_attributes lets Pydantic read user.email from an ORM object, not only dict keys.
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr | None
    github_login: str | None
    role: Literal["user", "admin"]
    skills_profile: str
    email_when_ready: bool
    created_at: datetime


class UserUpdate(BaseModel):
    """PATCH body: a client sends only the fields it wants to change.

    Each field has a default so it may be left out, but its type doesn't allow null:
    "absent" means "leave it alone", while null would mean "store nothing", which the
    column forbids. Routes read model_dump(exclude_unset=True), so defaults never apply.
    """

    model_config = REQUEST_BODY

    skills_profile: str = Field(default="", max_length=2000)
    email_when_ready: bool = False


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int  # seconds until the access token expires


class RefreshRequest(BaseModel):
    model_config = REQUEST_BODY

    refresh_token: str


class AccountDeletionRequest(BaseModel):
    model_config = REQUEST_BODY

    # Required for accounts that have one; the route checks.
    password: str | None = Field(default=None, max_length=128)


# ---------- Repositories ----------


class RepoCreate(BaseModel):
    model_config = REQUEST_BODY

    full_name: RepoFullName


class RepoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    indexed_at: datetime | None
    indexed_commit: str | None
    # When that was last checked against GitHub. Old, and the sync is broken.
    code_synced_at: datetime | None
    issues_synced_until: datetime | None


class SnapshotOut(BaseModel):
    """Where to download the repository's files at the indexed commit (lesson 5.4)."""

    commit: str
    url: str  # works without a token, for anyone who has it, until expires_at
    expires_at: datetime


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    repo_full_name: str
    issue_number: int
    title: str
    change: Literal["relabelled", "closed"]
    labels: list[str]
    created_at: datetime


class DigestIssue(BaseModel):
    repo: str
    number: int
    title: str
    url: str
    labels: list[str]


class DigestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    issues: list[DigestIssue]
    notification_count: int


# ---------- Background jobs ----------


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: Literal["sync_repo", "sync_issues", "snapshot_repo", "embed_repo", "score_fits"]
    repo_id: int
    status: Literal["queued", "running", "succeeded", "dead"]
    attempts: int
    last_error: str | None
    created_at: datetime
    finished_at: datetime | None


class QueuedJobs(BaseModel):
    """The jobs a request led to; an empty list means there was nothing to do."""

    jobs: list[JobOut]


# ---------- Issues ----------


class IssueOut(BaseModel):
    id: int
    repo: str
    number: int
    title: str
    url: str
    author: str
    labels: list[str]
    comments: int
    created_at: datetime


class FitOut(BaseModel):
    """A model's opinion of how well an issue fits me (lesson 6.3): a suggestion, not a fact."""

    issue: IssueOut
    score: int
    reasons: list[str]
    first_step: str
    model: str


def encode_issue_cursor(last_number: int) -> str:
    # Opaque to clients: they pass it back unchanged, so its format can change later.
    raw = json.dumps({"before": last_number}).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_issue_cursor(cursor: str) -> int:
    """The issue number a cursor this API issued points below (lesson 4.12)."""
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        return int(payload["before"])
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeEncodeError):
        raise ValueError("not a cursor this API issued") from None


# Parsed at the edge like the other domain types: a route receives the issue number itself.
IssueCursor = Annotated[int, BeforeValidator(decode_issue_cursor)]


class IssuePage(BaseModel):
    items: list[IssueOut]
    # Pass this back as ?cursor= to get the next page; null on the last page.
    next_cursor: str | None


# ---------- Search ----------


class SearchHit(BaseModel):
    path: str
    start_line: int
    end_line: int
    # Keyword: text rank. Semantic: cosine similarity. Hybrid: fused score (lesson 6.6).
    # Comparable within one result list, not across modes.
    rank: float
    snippet: str
    symbol: str | None = None


class SearchPage(BaseModel):
    items: list[SearchHit]
    limit: int
    offset: int
    next_offset: int | None


# ---------- Notes (review lesson 4.20) ----------


class NoteCreate(BaseModel):
    model_config = REQUEST_BODY

    body: str = Field(min_length=1, max_length=5000)


class NoteUpdate(BaseModel):
    model_config = REQUEST_BODY

    body: str = Field(min_length=1, max_length=5000)


class NoteOut(BaseModel):
    id: int
    repo: str
    issue_number: int
    body: str
    created_at: datetime
    updated_at: datetime


# ---------- Agent runs (lesson 8.3) ----------

RunStatus = Literal[
    "queued",
    "running",
    "paused",
    "waiting_approval",
    "done",
    "rejected",
    "not_actionable",
    "failed",
    "cancelled",
]


class RunCreate(BaseModel):
    model_config = REQUEST_BODY

    issue_id: int


class RunOut(BaseModel):
    id: int
    repo: str
    issue_number: int
    issue_title: str
    commit: str
    status: RunStatus
    # Why it ended without a brief, for people.
    reason: str | None
    brief_id: int | None
    turns: int
    max_turns: int
    tokens_used: int
    token_budget: int
    seconds_used: float
    max_seconds: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ordinal: int
    kind: Literal["task", "model", "tool", "reminder"]
    content: str
    # What the model asked for: on its own step, and on the step of each tool.
    tool_calls: list[dict[str, Any]] | None
    tool_name: str | None
    arguments: dict[str, Any] | None
    is_error: bool
    started_at: datetime
    finished_at: datetime


class RunDetail(RunOut):
    steps: list[RunStepOut]


class ApproveIn(BaseModel):
    model_config = REQUEST_BODY

    # Three sentences or so. Less doesn't show whether somebody understood the problem.
    explanation: str = Field(min_length=100, max_length=4_000)


class RejectIn(BaseModel):
    model_config = REQUEST_BODY

    reason: str = Field(default="", max_length=1_000)


class BriefOut(BaseModel):
    id: int
    run_id: int
    approved: bool
    # The whole document, as text. It quotes strangers and a model: never render it as HTML
    # without cleaning it.
    markdown: str
    created_at: datetime


# ---------- Errors ----------


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    repo: RepoFullName = "pytorch/ignite"
    # Continue a conversation; its repository wins over `repo`.
    conversation_id: int | None = None


class SourceOut(BaseModel):
    """A chunk the model was given, numbered as the answer cites it."""

    number: int
    path: str
    start_line: int
    end_line: int
    symbol: str | None
    url: str | None  # GitHub, at the indexed commit; None for a folder indexed locally


class AnswerDone(BaseModel):
    """The last event of an answer: where it was stored and what it cited."""

    conversation_id: int
    message_id: int
    cited: list[int]
    # Numbers the answer cites that match no source: shown to the reader as a warning.
    invalid_citations: list[int]
    # "end", or "max_tokens" when the answer was cut off; "not_found" when no model ran.
    stop_reason: str


class ExplainIn(BaseModel):
    repo: RepoFullName = "pytorch/ignite"
    path: str = Field(min_length=1, max_length=500)


class ExplainDone(BaseModel):
    """The last event of an explanation (lesson 6.9). Explanations aren't stored."""

    cited: list[int]
    invalid_citations: list[int]
    stop_reason: str
    # The file had more chunks than were sent: the explanation covers only its start.
    truncated: bool


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    repo_full_name: str
    title: str
    created_at: datetime
    updated_at: datetime


class CitationOut(BaseModel):
    number: int
    path: str
    start_line: int
    end_line: int
    symbol: str | None
    url: str | None


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime
    citations: list[CitationOut]
    rating: Literal["up", "down"] | None


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class UsageRow(BaseModel):
    """What one feature used on one day."""

    model_config = ConfigDict(from_attributes=True)

    day: date
    purpose: str
    calls: int
    input_tokens: int
    output_tokens: int
    # Null if the price of a call isn't known. A string in JSON, so no digit gets lost.
    cost_usd: Decimal | None


class UsageOut(BaseModel):
    cost_today_usd: Decimal | None
    daily_limit_usd: Decimal | None
    resets_at: datetime
    days: list[UsageRow]


class FeedbackIn(BaseModel):
    rating: Literal["up", "down"]
    note: str = Field(default="", max_length=1000)


class FeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    message_id: int
    rating: Literal["up", "down"]
    note: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str | None = None
    details: list[dict[str, object]] | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


# ---------- For other services (lesson 9.5) ----------


class Recipient(BaseModel):
    run_id: int
    status: str
    repo: str
    issue_number: int
    issue_title: str
    email: str | None
