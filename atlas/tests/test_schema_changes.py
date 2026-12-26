"""Migrations that don't block people, and the pooler's copy of the limits (lesson 7.7)."""

import io
import re
from configparser import ConfigParser
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

import atlas
from atlas.timeouts import API_LIMITS

MIGRATIONS = Path(atlas.__file__).parent / "migrations"
# The migrations before this rule. They ran long ago; changing them would change nothing.
LAST_BEFORE_THE_RULE = "0013"


def blocking_indexes(sql: str) -> list[str]:
    """Statements that build an index on an existing table and make its writers wait."""
    new_tables = set(re.findall(r"CREATE TABLE (\w+)", sql))
    plain_indexes = re.findall(r"(CREATE (?:UNIQUE )?INDEX (?!CONCURRENTLY)\w+ ON (\w+)[^;]*)", sql)
    # A table created by the same migration is empty, and nobody uses it yet.
    return [statement for statement, table in plain_indexes if table not in new_tables]


def test_new_migrations_build_indexes_without_blocking_writes() -> None:
    printed = io.StringIO()
    config = Config(output_buffer=printed)
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", "postgresql+psycopg://")

    command.upgrade(config, f"{LAST_BEFORE_THE_RULE}:head", sql=True)

    assert "CREATE INDEX CONCURRENTLY ix_saved_issues_issue" in printed.getvalue()
    assert blocking_indexes(printed.getvalue()) == []


@pytest.mark.parametrize(
    ("sql", "is_blocking"),
    [
        ("CREATE INDEX ix_a ON jobs (kind);", True),
        ("CREATE UNIQUE INDEX ix_a ON jobs (kind);", True),
        ("CREATE INDEX CONCURRENTLY ix_a ON jobs (kind);", False),
        ("CREATE TABLE plans (id int);\nCREATE INDEX ix_a ON plans (id);", False),
    ],
)
def test_the_rule_recognises_a_blocking_index(sql: str, is_blocking: bool) -> None:
    assert bool(blocking_indexes(sql)) is is_blocking


def test_the_pooler_sets_the_same_limits_as_the_api() -> None:
    """PgBouncer ignores the limits the API asks for, so its own must not drift apart."""
    pooler = ConfigParser(interpolation=None)
    pooler.read(Path(__file__).parent.parent / "postgres" / "pgbouncer.ini")

    in_pooler = dict(re.findall(r"SET (\w+) = ''(\w+)''", pooler["databases"]["atlas"]))
    in_api = dict(re.findall(r"-c (\w+)=(\w+)", API_LIMITS["options"]))

    assert in_pooler == in_api
    assert pooler["pgbouncer"]["ignore_startup_parameters"] == "options"
