"""What Atlas knows about people: hand it over, delete it, and don't keep it for ever (7.11).

    export_account(session, user_id)   everything about one person, as plain data
    delete_account(session, user_id)   gone from every table, at once
    apply_retention(session_factory)   once a day: remove what has outlived its purpose

docs/context/10-personal-data.md lists every place that holds personal data, backups and
logs included, with the reason for each period below.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, delete, exists, func, inspect, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import InstrumentedAttribute, Session, sessionmaker

from atlas.models import (
    AccountDeletion,
    AgentRun,
    Base,
    Citation,
    Conversation,
    Digest,
    Feedback,
    IdempotencyKey,
    IssueBrief,
    Job,
    Message,
    Notification,
    OutboxEvent,
    RefreshToken,
    RunStep,
    User,
)

# Small transactions: deleting a year of rows in one would hold its locks, and keep VACUUM
# waiting, for as long as it runs (lessons 7.3 and 7.4).
BATCH_SIZE = 1000

# Tables about a user that an export leaves out, and why.
NOT_EXPORTED = {
    "refresh_tokens": "sessions: hashes of random strings",
    "idempotency_keys": "copies of answers the client already has",
    "account_deletions": "only about accounts that are gone",
}
SECRET_COLUMNS = {"password_hash", "token_hash"}

Rows = list[dict[str, Any]]


@dataclass(frozen=True)
class Rule:
    """Delete a model's rows once `since` is longer ago than `keep`."""

    name: str
    model: type[Base]
    since: InstrumentedAttribute[Any]
    keep: timedelta


RULES = (
    # Clients retry within minutes, never the next day (lesson 4.16).
    Rule("idempotency keys", IdempotencyKey, IdempotencyKey.created_at, timedelta(days=1)),
    # Not earlier: a used token that comes back is how a theft is noticed (lesson 4.10).
    Rule("refresh tokens", RefreshToken, RefreshToken.expires_at, timedelta(0)),
    Rule("notifications", Notification, Notification.created_at, timedelta(days=90)),
    Rule("digests", Digest, Digest.created_at, timedelta(days=90)),
    Rule("finished jobs", Job, Job.finished_at, timedelta(days=30)),
    # Long enough to look at last week's when a consumer made a mistake (lesson 9.3).
    Rule("published events", OutboxEvent, OutboxEvent.published_at, timedelta(days=7)),
    # Longer than any backup is kept: until then, a restore could bring the account back.
    Rule("deletion records", AccountDeletion, AccountDeletion.deleted_at, timedelta(days=90)),
)


def export_account(session: Session, user_id: int) -> dict[str, Rows]:
    """Every row about this person, by table, without secrets.

    Tables with a user_id are found, not listed: a new one is exported without anybody
    having to remember this function.
    """
    exported = {"users": _rows(session, _visible(User).where(User.id == user_id))}
    for table in Base.metadata.sorted_tables:
        is_about_a_user = "user_id" in table.columns and table.name not in NOT_EXPORTED
        if is_about_a_user:
            mine = select(*table.columns).where(table.columns.user_id == user_id)
            exported[table.name] = _rows(session, mine)

    # These belong to a person through their conversation.
    my_messages = (
        select(Message.id).join(Message.conversation).where(Conversation.user_id == user_id)
    )
    exported["messages"] = _rows(session, _visible(Message).where(Message.id.in_(my_messages)))
    for model in (Citation, Feedback):
        exported[model.__tablename__] = _rows(
            session, _visible(model).where(model.message_id.in_(my_messages))
        )
    my_runs = select(AgentRun.id).where(AgentRun.user_id == user_id)
    exported["run_steps"] = _rows(session, _visible(RunStep).where(RunStep.run_id.in_(my_runs)))
    exported["issue_briefs"] = _rows(
        session, _visible(IssueBrief).where(IssueBrief.run_id.in_(my_runs))
    )
    return exported


def _visible(model: type[Base]) -> Select[Any]:
    columns = model.__table__.columns
    return select(*[column for column in columns if column.name not in SECRET_COLUMNS])


def _rows(session: Session, statement: Select[Any]) -> Rows:
    return [dict(row) for row in session.execute(statement).mappings()]


def delete_account(session: Session, user_id: int) -> None:
    """Delete the person; what points at them follows, except that model calls only lose the name.

    What stays is a number and a time. If a backup from before is ever restored, that is
    how Atlas knows whom to delete again.
    """
    # An id used again after a restore may already have a record; the newer deletion counts.
    session.execute(
        insert(AccountDeletion)
        .values(user_id=user_id)
        .on_conflict_do_update(index_elements=["user_id"], set_={"deleted_at": func.now()})
    )
    session.execute(delete(User).where(User.id == user_id))


def apply_retention(
    session_factory: sessionmaker[Session], now: datetime | None = None, dry_run: bool = False
) -> dict[str, int]:
    """Apply every rule and repeat deletions a restore has undone; return the row counts."""
    now = now or datetime.now(UTC)
    # Ids can be used again after a restore, because the counter went back in time too. An
    # account younger than the deletion belongs to somebody else.
    was_deleted = exists().where(
        AccountDeletion.user_id == User.id, User.created_at < AccountDeletion.deleted_at
    )
    expired: dict[str, tuple[type[Base], Any]] = {"accounts restored": (User, was_deleted)}
    for rule in RULES:
        expired[rule.name] = (rule.model, rule.since < now - rule.keep)

    counts = {}
    for name, (model, condition) in expired.items():
        if dry_run:
            with session_factory() as session:
                counts[name] = session.scalar(
                    select(func.count()).select_from(model).where(condition)
                )
        else:
            counts[name] = _delete_in_batches(session_factory, model, condition)
    return {name: count or 0 for name, count in counts.items()}


def _delete_in_batches(
    session_factory: sessionmaker[Session], model: type[Base], condition: Any
) -> int:
    (key,) = inspect(model).primary_key
    total = 0
    while True:
        batch = select(key).where(condition).limit(BATCH_SIZE)
        with session_factory() as session, session.begin():
            deleted = len(session.scalars(delete(model).where(key.in_(batch)).returning(key)).all())
        total += deleted
        if deleted < BATCH_SIZE:
            return total
