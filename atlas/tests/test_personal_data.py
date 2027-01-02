"""Personal data (lesson 7.11): handed over, deleted everywhere, and not kept for ever."""

import logging
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import Engine, Table, func, select, update
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from atlas import cli, personal_data
from atlas.api.app import create_app
from atlas.config import ApiSettings
from atlas.events import IssueEvent
from atlas.jobs import WorkerContext
from atlas.logs import JsonFormatter
from atlas.models import (
    AccountDeletion,
    Base,
    IdempotencyKey,
    LlmCall,
    RefreshToken,
    User,
)
from atlas.notifier import notify
from atlas.personal_data import apply_retention, delete_account, export_account
from atlas.worker import run_scheduler
from tests.conftest import sign_up
from tests.seed import seed

NOW = datetime.now(UTC)
PASSWORD = "a-long-password"


def tables_about_people() -> set[str]:
    """Every table that leads to users, directly or through other tables."""
    found = {"users"}
    while True:
        more = {table.name for table in Base.metadata.tables.values() if points_at(table, found)}
        if more <= found:
            return found
        found |= more


def points_at(table: Table, names: set[str]) -> bool:
    return any(key.column.table.name in names for key in table.foreign_keys)


def rows_in(session: Session, name: str) -> int:
    return session.scalar(select(func.count()).select_from(Base.metadata.tables[name])) or 0


@pytest.fixture
def person(session: Session) -> int:
    """Somebody with a row in every table that can hold one."""
    seed(session)
    session.flush()
    user_id = session.scalar(select(User.id).where(User.email == "seed@example.com"))
    assert user_id is not None
    empty = [name for name in tables_about_people() if rows_in(session, name) == 0]
    assert empty == [], "add a row to tests/seed.py, or this file tests nothing"
    return user_id


# ---------- Export and deletion ----------


def test_an_export_covers_every_table_about_people(session: Session, person: int) -> None:
    """Fails when a new table is added: decide what an export says about it."""
    exported = export_account(session, person)

    left_out = set(personal_data.NOT_EXPORTED) - {"account_deletions"}
    assert set(exported) == tables_about_people() - left_out
    assert all(rows for rows in exported.values())


def test_an_export_holds_no_secrets_and_nobody_else(session: Session, person: int) -> None:
    session.add(User(email="somebody-else@example.com", password_hash="hash"))
    session.flush()

    exported = export_account(session, person)

    assert [row["email"] for row in exported["users"]] == ["seed@example.com"]
    assert "password_hash" not in exported["users"][0]
    assert exported["issue_notes"][0]["body"] == "A note."


def test_deleting_an_account_empties_every_table(session: Session, person: int) -> None:
    delete_account(session, person)
    session.flush()

    left = {name: rows_in(session, name) for name in tables_about_people() - {"llm_calls"}}
    assert left == dict.fromkeys(left, 0)
    # What answers cost stays known; it no longer leads to anybody.
    assert session.scalars(select(LlmCall.user_id)).all() == [None]


def test_an_id_can_be_deleted_twice(session: Session, person: int) -> None:
    """After a restore, a new account can get the number of one that was deleted."""
    long_ago = NOW - timedelta(days=5)
    session.add(AccountDeletion(user_id=person, deleted_at=long_ago))
    session.flush()

    delete_account(session, person)
    session.expire_all()

    assert session.scalar(select(User.id)) is None
    record = session.get_one(AccountDeletion, person)
    assert record.deleted_at > long_ago


@pytest.mark.anyio
async def test_a_user_can_take_their_data_and_leave(
    client: httpx.AsyncClient, async_session: AsyncSession
) -> None:
    ada = await sign_up(client, "ada@example.com", PASSWORD)

    export = await client.get("/users/me/export", headers=ada)
    assert export.json()["users"][0]["email"] == "ada@example.com"

    # A stolen token alone can't destroy the account.
    for body in ({}, {"password": "not-the-password"}):
        response = await client.post("/users/me/deletion", json=body, headers=ada)
        assert response.status_code == 403

    response = await client.post("/users/me/deletion", json={"password": PASSWORD}, headers=ada)
    assert response.status_code == 204
    # The access token hasn't expired, but there's nobody behind it any more.
    assert (await client.get("/users/me", headers=ada)).status_code == 401
    assert await async_session.scalar(select(func.count()).select_from(User)) == 0
    # The address is free again: nothing remembers it.
    again = await client.post(
        "/auth/register", json={"email": "ada@example.com", "password": PASSWORD}
    )
    assert again.status_code == 201


def test_an_event_about_a_deleted_user_is_harmless(session: Session, person: int) -> None:
    """Events wait in Redis with user ids in them; this one used to crash the notifier."""
    delete_account(session, person)
    session.add(User(email="still-here@example.com", password_hash="hash"))
    session.flush()
    still_here = session.scalar(select(User.id))
    assert still_here is not None

    saved_by = [person, still_here]
    event = IssueEvent("pytorch/ignite", 1, "Title", "closed", [], saved_by, "some-key")
    assert notify(session, event) == 1

    only_deleted = IssueEvent("pytorch/ignite", 1, "Title", "closed", [], [person], "other-key")
    assert notify(session, only_deleted) == 0


# ---------- Retention ----------


@pytest.mark.parametrize(
    ("name", "model", "column", "keep"),
    [(rule.name, rule.model, rule.since.key, rule.keep) for rule in personal_data.RULES],
    ids=[rule.name for rule in personal_data.RULES],
)
def test_rows_go_when_their_time_is_up_and_not_before(
    worker: WorkerContext, name: str, model: type[Base], column: str, keep: timedelta
) -> None:
    with worker.session_factory() as session, session.begin():
        seed(session)

    def rows_after_cleaning_with_age(age: timedelta) -> tuple[int, int]:
        with worker.session_factory() as session, session.begin():
            session.execute(update(model).values({column: NOW - age}))
        counts = apply_retention(worker.session_factory, now=NOW)
        with worker.session_factory() as session:
            return counts[name], rows_in(session, model.__tablename__)

    assert rows_after_cleaning_with_age(keep - timedelta(minutes=1)) == (0, 1)
    assert rows_after_cleaning_with_age(keep + timedelta(minutes=1)) == (1, 0)


def test_a_dry_run_only_counts(worker: WorkerContext) -> None:
    with worker.session_factory() as session, session.begin():
        seed(session)
        session.execute(update(IdempotencyKey).values(created_at=NOW - timedelta(days=9)))

    counts = apply_retention(worker.session_factory, now=NOW, dry_run=True)

    assert counts["idempotency keys"] == 1
    with worker.session_factory() as session:
        assert rows_in(session, "idempotency_keys") == 1


def test_more_rows_than_one_batch(worker: WorkerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(personal_data, "BATCH_SIZE", 2)
    with worker.session_factory() as session, session.begin():
        user = User(email="ada@example.com", password_hash="hash")
        session.add(user)
        session.flush()
        for number in range(5):
            session.add(RefreshToken(user_id=user.id, token_hash=f"{number}", expires_at=NOW))

    counts = apply_retention(worker.session_factory, now=NOW + timedelta(minutes=1))

    assert counts["refresh tokens"] == 5


def test_an_account_that_a_restore_brought_back_is_deleted_again(worker: WorkerContext) -> None:
    yesterday = NOW - timedelta(days=1)
    with worker.session_factory() as session, session.begin():
        restored = User(id=901, email="ada@example.com", password_hash="hash")
        restored.created_at = yesterday - timedelta(days=30)
        # Signed up after the restore, and got a number that had been used before.
        newcomer = User(id=902, email="grace@example.com", password_hash="hash", created_at=NOW)
        session.add_all([restored, newcomer])
        session.add_all([AccountDeletion(user_id=n, deleted_at=yesterday) for n in (901, 902)])

    counts = apply_retention(worker.session_factory, now=NOW)

    assert counts["accounts restored"] == 1
    with worker.session_factory() as session:
        assert list(session.scalars(select(User.email))) == ["grace@example.com"]


def test_the_scheduler_cleans_once_a_day_and_survives_a_failure(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    cleanings: list[int] = []

    def broken_retention(session_factory: object) -> dict[str, int]:
        cleanings.append(1)
        raise RuntimeError("no database")

    class ThreeRounds(threading.Event):
        rounds = 0

        def wait(self, timeout: float | None = None) -> bool:
            self.rounds += 1
            if self.rounds == 3:
                self.set()
            return True

    monkeypatch.setattr("atlas.worker.apply_retention", broken_retention)
    stop = ThreeRounds()
    run_scheduler(worker, stop)

    assert stop.rounds == 3
    assert len(cleanings) == 1


# ---------- Logs ----------


@pytest.mark.anyio
async def test_a_failed_statement_is_logged_without_its_values(
    api_settings: ApiSettings, engine: Engine
) -> None:
    """An odd character in a profile once wrote the whole profile to the log."""
    url = engine.url.render_as_string(hide_password=False)
    urls = {"database_url": url, "replica_database_url": url}
    app = create_app(api_settings.model_copy(update=urls))
    async with app.router.lifespan_context(app):
        for factory in (app.state.session_factory, app.state.replica_session_factory):
            async with factory() as session:
                with pytest.raises(DataError) as caught:
                    await session.execute(select(User).where(User.email == "ada@example.com\x00"))
            assert "ada@example.com" not in str(caught.value)

    # The worker, the scheduler and the command line.
    assert cli.worker_engine(url).hide_parameters


def test_a_violated_constraint_is_logged_without_the_row(engine: Engine) -> None:
    url = engine.url.render_as_string(hide_password=False)
    record = logging.makeLogRecord({"msg": "unhandled error", "levelno": logging.ERROR})
    # Never committed: the tables stay empty for the other tests.
    with Session(cli.worker_engine(url)) as session:
        for _ in range(2):
            session.add(User(email="ada@example.com", password_hash="hash"))
        try:
            session.flush()
        except IntegrityError as error:
            record.exc_info = (type(error), error, error.__traceback__)

    line = JsonFormatter().format(record)

    assert "users_email_key" in line
    assert "ada@example.com" not in line
