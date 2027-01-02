"""Database tables, described as Python classes (SQLAlchemy ORM).

repos ──< documents ──< chunks
  │
  ├──< issues >──< labels      (issue_labels joins the two)
  └──< labels

users ──< refresh_tokens
  ├──< saved_issues >── issues
  ├──< issue_notes             (point at repo + issue number, so they survive an issue closing)
  ├──< idempotency_keys
  ├──< issue_fits >── issues   (a model's score of each issue for the user)
  ├──< notifications           (also by repo name + number: the issue may be gone)
  └──< digests                 (one per user per day)

  └──< conversations ──< messages ──< citations    (questions and answers, lesson 6.7)
                             └──── feedback        (a rating of an answer)

  └──< agent_runs ──< run_steps                   (an agent's work on an issue, lesson 8.3)

account_deletions              (ids of deleted users, for after a restore, lesson 7.11)
outbox                         (events about runs, until the relay has sent them, lesson 9.3)
llm_calls                      (every request to a language model, with its cost)
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Repo(Base):
    __tablename__ = "repos"

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), unique=True)  # "pytorch/ignite"
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When chunks were last embedded (lesson 6.4): semantic results change with it, so it
    # is part of the search cache's version, like indexed_at.
    embedded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The commit the stored index reflects; the next sync indexes only what changed since.
    indexed_commit: Mapped[str | None] = mapped_column(String(40))
    # When that commit was last found to be the newest (lesson 6.7). indexed_at only moves when
    # the code changes, so it can't tell a quiet project from a broken sync.
    code_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Conditional requests (lesson 5.3): GitHub's etag for the last issues poll, and the
    # newest `updated_at` seen so far, which is where the next poll starts.
    issues_etag: Mapped[str | None] = mapped_column(String(200))
    issues_synced_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    documents: Mapped[list["Document"]] = relationship(back_populates="repo")


class Document(Base):
    """One source file at the time it was indexed."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("repo_id", "path"),
        CheckConstraint("kind IN ('code', 'doc')", name="documents_kind_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # ON DELETE CASCADE: deleting a repo deletes its documents in the same statement.
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(10))
    # A fingerprint of the content: unchanged files can be skipped when re-indexing (Part 5).
    content_hash: Mapped[str] = mapped_column(String(64))
    line_count: Mapped[int]

    repo: Mapped[Repo] = relationship(back_populates="documents")
    chunks: Mapped[list["Chunk"]] = relationship(back_populates="document")


# The size of nomic-embed-text's vectors. A model with another size needs a migration.
EMBEDDING_DIMENSIONS = 768


class Chunk(Base):
    """A run of consecutive lines from one document: the unit search returns."""

    __tablename__ = "chunks"
    __table_args__ = (
        CheckConstraint("start_line <= end_line", name="chunks_line_range_valid"),
        # A GIN index makes "which chunks contain these words?" fast (lesson 3.6).
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        # HNSW: an approximate nearest-neighbour index for "which chunks mean something
        # close to this?" by cosine distance (lesson 6.4).
        Index(
            "ix_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    start_line: Mapped[int]
    end_line: Mapped[int]
    # The function, class, method or heading the chunk belongs to (lesson 6.5).
    symbol: Mapped[str | None] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    # Filled in later by the embed_repo job (lesson 6.4); null until then.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # Which model made the embedding: vectors from different models can't be compared.
    embedding_model: Mapped[str | None] = mapped_column(String(100))
    # Postgres computes and stores the searchable form whenever text changes.
    # Punctuation becomes spaces first: the English parser would otherwise read
    # code like `self.fire_event` as a web address instead of the words "fire" and "event".
    tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', regexp_replace(text, '[^[:alnum:]]+', ' ', 'g'))",
            persisted=True,
        ),
    )

    document: Mapped[Document] = relationship(back_populates="chunks")


# A many-to-many link: an issue has many labels, a label is on many issues.
issue_labels = Table(
    "issue_labels",
    Base.metadata,
    Column("issue_id", ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True),
    Column("label_id", ForeignKey("labels.id", ondelete="CASCADE"), primary_key=True),
)


class Label(Base):
    __tablename__ = "labels"
    __table_args__ = (UniqueConstraint("repo_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))


class Issue(Base):
    """An open GitHub issue, as last fetched."""

    __tablename__ = "issues"
    __table_args__ = (UniqueConstraint("repo_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    number: Mapped[int]
    title: Mapped[str] = mapped_column(String(500))
    # deferred: up to 20,000 characters that the issue lists don't show. Loaded when asked for.
    body: Mapped[str] = mapped_column(Text, server_default="", deferred=True)
    url: Mapped[str] = mapped_column(String(500))
    author: Mapped[str] = mapped_column(String(100))
    comments: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    labels: Mapped[list[Label]] = relationship(secondary=issue_labels)
    repo: Mapped[Repo] = relationship()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'admin')", name="users_role_valid"),
        # Every account signs in somehow: with an email and password, or with GitHub.
        CheckConstraint(
            "password_hash IS NOT NULL OR github_id IS NOT NULL", name="users_can_sign_in"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    # Never the password itself: an Argon2 hash (lesson 4.7).
    password_hash: Mapped[str | None] = mapped_column(String(200))
    github_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    github_login: Mapped[str | None] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(10), default="user", server_default="user")
    # Free text the learner writes about their skills; Part 6 uses it to rank issues.
    skills_profile: Mapped[str] = mapped_column(Text, default="", server_default="")
    # An email when a brief waits for them (lesson 9.5). Only for people who asked for it.
    email_when_ready: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    saved_issues: Mapped[list[Issue]] = relationship(secondary="saved_issues")


class RefreshToken(Base):
    """A long-lived token that can be exchanged for a new access token (lesson 4.10)."""

    __tablename__ = "refresh_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed: signing a user out everywhere updates all their tokens by user_id (lesson 4.13).
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Only a hash is stored: a leaked table can't be used to sign in.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AccountDeletion(Base):
    """A number, nothing else: enough to delete an account again after a restore (7.11)."""

    __tablename__ = "account_deletions"

    # Deliberately not a foreign key: the user is gone.
    user_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


saved_issues = Table(
    "saved_issues",
    Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("issue_id", ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True),
    Column("saved_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    # "Who saved this issue?", asked for every issue after a sync. The primary key starts with
    # the user, so it can't answer that without reading the whole table (lesson 7.7).
    Index("ix_saved_issues_issue", "issue_id"),
)


class IssueNote(Base):
    """A learner's private note about an issue (built in the review lesson, 4.20)."""

    __tablename__ = "issue_notes"
    __table_args__ = (
        CheckConstraint("length(body) > 0", name="issue_notes_body_not_empty"),
        # Serves "my notes on this issue", the query behind GET /issues/{id}/notes.
        Index("ix_issue_notes_user_issue", "user_id", "repo_id", "issue_number"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    issue_number: Mapped[int]
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class IdempotencyKey(Base):
    """Remembers the response to a POST so a retried request isn't applied twice (lesson 4.16)."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("user_id", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(100))
    request_path: Mapped[str] = mapped_column(String(300))
    request_hash: Mapped[str] = mapped_column(String(64), server_default="")
    response_status: Mapped[int]
    response_body: Mapped[Any] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    """A unit of background work (lesson 5.1). The queue carries only the job's id."""

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('sync_repo', 'sync_issues', 'snapshot_repo', 'embed_repo', 'score_fits')",
            name="jobs_kind_valid",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'dead')", name="jobs_status_valid"
        ),
        # At most one pending job per kind and repository: a burst of webhooks or two
        # schedulers can't pile up duplicate work (lesson 5.2).
        Index(
            "ix_jobs_one_pending",
            "kind",
            "repo_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10), default="queued", server_default="queued")
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When a retry is due. The queue knows too, but the queue can lose its data (7.9).
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Notification(Base):
    """Something a user should know about an issue they saved (lesson 5.6)."""

    __tablename__ = "notifications"
    __table_args__ = (
        # One notification per user per change, however often the event is delivered.
        UniqueConstraint("user_id", "event_key"),
        CheckConstraint("change IN ('relabelled', 'closed')", name="notifications_change_valid"),
        # Serves "my newest notifications", the query behind GET /notifications.
        Index("ix_notifications_user_created", "user_id", "created_at"),
        # The daily digest counts one day's notifications for every user at once, a filter
        # on created_at alone, which the index above (user first) can't serve: without this
        # one, each digest read the whole table, which only grows (lesson 7.3).
        Index("ix_notifications_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    repo_full_name: Mapped[str] = mapped_column(String(200))
    issue_number: Mapped[int]
    title: Mapped[str] = mapped_column(String(500))
    change: Mapped[str] = mapped_column(String(20))
    labels: Mapped[list[str]] = mapped_column(JSONB, default=list)
    event_key: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Digest(Base):
    """One user's summary of one day (lesson 5.7). Built once a day by `atlas digest`."""

    __tablename__ = "digests"
    # One per user per day: running the command twice for a day changes nothing.
    __table_args__ = (UniqueConstraint("user_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    day: Mapped[date]
    # A copy of each issue as it was that day, so the digest still reads right later.
    issues: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    notification_count: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmCall(Base):
    """One request to a language model: what it was for, its size, time and cost (6.2)."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_created", "created_at"),
        Index("ix_llm_calls_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Who caused it, for their usage page and daily limit (lesson 8.3). Null from the command
    # line, and once the account is deleted: the bill stays, the name goes.
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(100))
    purpose: Mapped[str] = mapped_column(String(50))
    input_tokens: Mapped[int]
    # How many of them came from the provider's prompt cache (lesson 10.5).
    cached_tokens: Mapped[int] = mapped_column(server_default="0")
    output_tokens: Mapped[int]
    # Exact decimal dollars: floats would drift when thousands of tiny costs are summed.
    # Null when the price isn't known (a model added to the API after this code).
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[float]
    stop_reason: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IssueFit(Base):
    """A model's judgment of how well an issue fits a learner's skills (lesson 6.3)."""

    __tablename__ = "issue_fits"
    __table_args__ = (
        UniqueConstraint("user_id", "issue_id"),
        CheckConstraint("score BETWEEN 1 AND 5", name="issue_fits_score_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # A closed issue's row is deleted on sync, and its scores with it: nothing to recommend.
    issue_id: Mapped[int] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"))
    # Null: the model gave no usable answer. Remembered, so that it isn't asked again.
    score: Mapped[int | None]
    reasons: Mapped[list[str]] = mapped_column(JSONB)
    first_step: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(100))
    # Which version of the profile was scored: a changed profile makes the score stale.
    profile_hash: Mapped[str] = mapped_column(String(64))
    # And which version of the issue (lesson 8.5).
    issue_hash: Mapped[str] = mapped_column(String(64), server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    issue: Mapped[Issue] = relationship()


class Conversation(Base):
    """A user's questions about one repository, and Atlas's answers (lesson 6.7)."""

    __tablename__ = "conversations"
    # Serves "my conversations, most recent first", the query behind GET /conversations.
    __table_args__ = (Index("ix_conversations_user_updated", "user_id", "updated_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    repo_full_name: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200))  # the first question, shortened
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", order_by="Message.id"
    )


class Message(Base):
    """One question (role "user") or one answer (role "assistant")."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="messages_role_valid"),
        Index("ix_messages_conversation", "conversation_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(10))
    content: Mapped[str] = mapped_column(Text)
    # The model call that wrote an answer, for its cost; none for questions, and none for
    # "couldn't find this", which is answered without a model.
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversation: Mapped[Conversation] = relationship(back_populates="messages")
    citations: Mapped[list["Citation"]] = relationship(order_by="Citation.number")
    feedback: Mapped["Feedback | None"] = relationship()


class Citation(Base):
    """A source an answer cited, copied rather than linked: re-indexing replaces chunks,
    and an old answer must keep pointing at the code it was based on."""

    __tablename__ = "citations"
    __table_args__ = (UniqueConstraint("message_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"))
    number: Mapped[int]  # the [n] in the answer's text
    path: Mapped[str] = mapped_column(String(500))
    start_line: Mapped[int]
    end_line: Mapped[int]
    symbol: Mapped[str | None] = mapped_column(String(300))
    # The commit the cited lines come from; None for a repository indexed from a folder.
    commit: Mapped[str | None] = mapped_column(String(40))


class Feedback(Base):
    """The asker's rating of an answer: thumbs up or down, with an optional note."""

    __tablename__ = "feedback"
    __table_args__ = (
        UniqueConstraint("message_id"),  # rating again replaces the earlier rating
        CheckConstraint("rating IN ('up', 'down')", name="feedback_rating_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"))
    rating: Mapped[str] = mapped_column(String(4))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentRun(Base):
    """An agent's work on one issue for one user (lesson 8.3). Its steps say what it did."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'paused', 'waiting_approval', 'done', 'rejected', "
            "'not_actionable', 'failed', 'cancelled')",
            name="agent_runs_status_valid",
        ),
        # Two clicks, or two tabs, start one run.
        Index(
            "ix_agent_runs_one_unfinished",
            "user_id",
            "repo_id",
            "issue_number",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running', 'paused', 'waiting_approval')"),
        ),
        # "My runs, newest first", the query behind GET /runs.
        Index("ix_agent_runs_user", "user_id", "id"),
        # The worker asks every two seconds whether there is work: a small index of only that.
        Index(
            "ix_agent_runs_to_do",
            "created_at",
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    # By number, like a note: the issue's own row goes when the issue closes.
    issue_number: Mapped[int]
    issue_title: Mapped[str] = mapped_column(Text)
    issue_labels: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    # The code it looks at and runs. The project may move on meanwhile (lesson 8.6).
    commit: Mapped[str] = mapped_column(String(40), server_default="")
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    # Why it ended the way it did, in words for the user.
    reason: Mapped[str | None] = mapped_column(Text)
    # Not written since lesson 8.7: a run ends with a brief. Dropped by the next migration, so
    # that the old version of the code can still run while this one is deployed (lesson 7.7).
    answer: Mapped[str | None] = mapped_column(Text)
    max_turns: Mapped[int]
    token_budget: Mapped[int]
    max_seconds: Mapped[int]
    # Totals of its steps, so that checking a budget needs no sum.
    turns: Mapped[int] = mapped_column(default=0, server_default="0")
    tokens_used: Mapped[int] = mapped_column(default=0, server_default="0")
    seconds_used: Mapped[float] = mapped_column(default=0, server_default="0")
    # How often the next step has been tried. One that kills its worker every time would
    # otherwise be tried for ever.
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    # Until then the run belongs to the worker that took it.
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    repo: Mapped[Repo] = relationship()
    steps: Mapped[list["RunStep"]] = relationship(order_by="RunStep.ordinal")
    brief: Mapped["IssueBrief | None"] = relationship(back_populates="run")
    approval: Mapped["Approval | None"] = relationship()


class RunStep(Base):
    """One thing that happened in a run. Added once, never changed."""

    __tablename__ = "run_steps"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('task', 'model', 'tool', 'reminder')", name="run_steps_kind_valid"
        ),
        # Two workers on one run can't both add its fifth step: the second one fails.
        UniqueConstraint("run_id", "ordinal"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    ordinal: Mapped[int]
    kind: Mapped[str] = mapped_column(String(10))
    # What was said: the task, the model's words, or what a tool returned.
    content: Mapped[str] = mapped_column(Text)
    # For a model step: the tools it asked for, and the reply in its provider's own form.
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    provider_content: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id", ondelete="SET NULL"))
    # For a tool step: which call it answers.
    call_id: Mapped[str | None] = mapped_column(Text)
    # Text, not String(100): the model writes it, and may invent a very long one.
    tool_name: Mapped[str | None] = mapped_column(Text)
    arguments: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    is_error: Mapped[bool] = mapped_column(default=False, server_default="false")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OutboxEvent(Base):
    """An event that is committed together with the change it tells about (lesson 9.3)."""

    __tablename__ = "outbox"
    __table_args__ = (
        # The relay asks every second. Nearly all rows are published, and not in here.
        Index("ix_outbox_waiting", "id", postgresql_where=text("published_at IS NULL")),
    )

    # The order. Not a name for the event: after a restore, numbers are given out again.
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    key: Mapped[uuid.UUID] = mapped_column(server_default=func.gen_random_uuid())
    type: Mapped[str] = mapped_column(String(50))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IssueBrief(Base):
    """What a run found out, as the model submitted it. Rendered when somebody reads it."""

    __tablename__ = "issue_briefs"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), unique=True
    )
    # A BriefDraft (agent/briefs.py).
    sections: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # What showed the problem in the sandbox. Empty if the project has no sandbox.
    script: Mapped[str | None] = mapped_column(Text)
    output: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    run: Mapped[AgentRun] = relationship(back_populates="brief")


class Approval(Base):
    """A person's decision about a brief. One per run, and final."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint("decision IN ('approved', 'rejected')", name="approvals_decision_valid"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    decision: Mapped[str] = mapped_column(String(10))
    # The problem in the person's own words; or why the brief was no use.
    explanation: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
