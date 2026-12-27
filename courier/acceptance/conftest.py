import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
import redis

from world import STREAM, World

SOLUTION = Path(__file__).parents[1] / "solution"
COMMAND = os.environ.get("COURIER_COMMAND", f"uv run --quiet --project {SOLUTION} courier")
DATABASE_SERVER = os.environ.get(
    "TEST_DATABASE_SERVER", "postgresql://atlas:atlas-dev-password@localhost:5432"
)
REDIS_SERVER = os.environ.get("TEST_REDIS_SERVER", "redis://localhost:6379")
# Atlas's stream has a fixed name, so tests that run side by side (-n 4) need a Redis database
# each. Not 0, where a running Atlas keeps its events.
WORKER = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))
REDIS_URL = f"{REDIS_SERVER}/{8 + WORKER}"


def refuse_strangers(client: redis.Redis) -> None:
    """A courier left over from an interrupted run would take this one's events."""
    here = str(8 + WORKER)
    others = [
        other
        for other in client.client_list()
        if other["db"] == here and "xreadgroup" in other["cmd"]
    ]
    if others:
        pytest.exit(f"Another courier is reading from {REDIS_URL}. Stop it first.")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    """An empty database and stream for each test, and nothing running yet."""
    name = f"courier_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(f"{DATABASE_SERVER}/postgres", autocommit=True) as server:
        server.execute(f'CREATE DATABASE "{name}"')
        with redis.Redis.from_url(REDIS_URL) as client:
            refuse_strangers(client)
            client.delete(STREAM)
        made = World(COMMAND, f"{DATABASE_SERVER}/{name}", REDIS_URL, tmp_path / "courier.log")
        try:
            yield made
        finally:
            made.close()
            server.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
