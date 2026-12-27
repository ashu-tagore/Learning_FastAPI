"""Everything around a courier: a fake Atlas, a fake mail server, and the program itself."""

import asyncio
import json
import os
import shlex
import signal
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default as modern
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psycopg
import redis
from aiosmtpd.controller import Controller

STREAM = "atlas:events:runs"
TOKEN = "acceptance-test-token-0123456789abcdef"
APP_URL = "https://atlas.example/app/"
RETRY_SECONDS = 1
# Long enough for a slow machine. A test that passes never waits this long.
PATIENCE = 20.0

CONTRACT = Path(__file__).parents[1] / "contract"
RECIPIENT = json.loads((CONTRACT / "recipient.json").read_text())
EVENT = json.loads((CONTRACT / "event.json").read_text())


def wait_until(is_true: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + PATIENCE
    while time.monotonic() < deadline:
        if is_true():
            return
        time.sleep(0.05)
    raise AssertionError(f"waited {PATIENCE:.0f} seconds in vain: {what}")


# ---------- Atlas ----------


class FakeAtlas:
    """Answers GET /internal/runs/{id}/recipient."""

    def __init__(self) -> None:
        self.recipients: dict[int, Any] = {}
        # Answers in place of the next real ones: (status, body).
        self.instead: list[tuple[int, Any]] = []
        self.asked: list[int] = []
        self.hangs = threading.Event()
        atlas = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, body = atlas.answer(self.path, self.headers.get("Authorization"))
                content = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                except OSError:
                    pass  # courier was killed while it waited

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def answer(self, path: str, authorization: str | None) -> tuple[int, Any]:
        parts = path.strip("/").split("/")
        is_known = len(parts) == 4 and parts[:2] == ["internal", "runs"] and parts[3] == "recipient"
        if not is_known or not parts[2].isdigit():
            return 404, error("not_found")
        run_id = int(parts[2])
        self.asked.append(run_id)
        while self.hangs.is_set():
            time.sleep(0.05)
        if authorization != f"Bearer {TOKEN}":
            return 401, error("not_a_service")
        if self.instead:
            return self.instead.pop(0)
        if run_id not in self.recipients:
            return 404, error("run_not_found")
        return 200, self.recipients[run_id]

    def close(self) -> None:
        self.hangs.clear()
        self.server.shutdown()
        self.server.server_close()


def error(code: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": "No.", "request_id": None}}


# ---------- The mail server ----------


@dataclass
class Mail:
    to: list[str]
    message: EmailMessage


class FakeMailServer:
    def __init__(self) -> None:
        self.mails: list[Mail] = []
        # Replies in place of "250 OK" to the next emails.
        self.instead: list[str] = []
        # Takes the email and never says so.
        self.hangs = threading.Event()
        self.attempts = 0
        self.seconds_per_mail = 0.0
        with socket.create_server(("127.0.0.1", 0)) as free:
            self.port: int = free.getsockname()[1]
        self.controller = Controller(self, hostname="127.0.0.1", port=self.port)
        self.controller.start()

    async def handle_DATA(self, server: Any, session: Any, envelope: Any) -> str:
        self.attempts += 1
        await asyncio.sleep(self.seconds_per_mail)
        if self.instead:
            return self.instead.pop(0)
        parsed = message_from_bytes(envelope.content, policy=modern)
        assert isinstance(parsed, EmailMessage)
        self.mails.append(Mail(list(envelope.rcpt_tos), parsed))
        while self.hangs.is_set():
            await asyncio.sleep(0.05)
        return "250 OK"

    def run_ids(self) -> list[int]:
        """Which runs the emails are about, by the number in the invented address."""
        return [int(mail.to[0].split("@")[0].removeprefix("user")) for mail in self.mails]

    def close(self) -> None:
        self.hangs.clear()
        self.controller.stop()


# ---------- Courier itself ----------


@dataclass
class World:
    command: str
    database_url: str
    redis_url: str
    log: Path
    atlas: FakeAtlas = field(default_factory=FakeAtlas)
    mail: FakeMailServer = field(default_factory=FakeMailServer)
    processes: list[subprocess.Popen[bytes]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.redis = redis.Redis.from_url(self.redis_url, decode_responses=True)

    def start(self, **changed: str) -> subprocess.Popen[bytes]:
        environment = os.environ | {
            "DATABASE_URL": self.database_url,
            "REDIS_URL": self.redis_url,
            "ATLAS_URL": self.atlas.url,
            "ATLAS_TOKEN": TOKEN,
            "APP_URL": APP_URL,
            "SMTP_HOST": "127.0.0.1",
            "SMTP_PORT": str(self.mail.port),
            "MAIL_FROM": "Atlas <atlas@example.com>",
            "RETRY_SECONDS": str(RETRY_SECONDS),
            "PYTHONUNBUFFERED": "1",
        }
        # A session of its own: `uv run` starts the program as a child, and both must go.
        with self.log.open("ab") as log:
            process = subprocess.Popen(
                shlex.split(self.command),
                env=environment | changed,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        self.processes.append(process)
        return process

    def kill(self, process: subprocess.Popen[bytes]) -> None:
        """As a full memory does it: no warning, no cleaning up."""
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()

    def publish(self, run_id: int, status: str = "waiting_approval", key: str | None = None) -> str:
        key = key or str(uuid.uuid4())
        data = json.dumps({"run_id": run_id, "status": status})
        self.publish_raw({"id": key, "type": EVENT["type"], "data": data})
        return key

    def publish_raw(self, fields: dict[Any, Any]) -> None:
        self.redis.xadd(STREAM, fields)

    def brief_is_ready(self, run_id: int, **changed: Any) -> str:
        """A run waits for its user, and Atlas says so."""
        recipient = {"run_id": run_id, "email": f"user{run_id}@example.com"}
        self.atlas.recipients[run_id] = RECIPIENT | recipient | changed
        return self.publish(run_id)

    def wait_for_mail(self, *run_ids: int) -> None:
        try:
            wait_until(
                lambda: set(run_ids) <= set(self.mail.run_ids()), f"emails about runs {run_ids}"
            )
        except AssertionError as error:
            error.add_note(f"Emails so far: {self.mail.run_ids()}")
            error.add_note(f"Your courier said:\n{self.output()[-3000:]}")
            raise

    def let_it_work(self) -> None:
        """Long enough for a wrong email to be sent, or something to be tried again."""
        time.sleep(3 * RETRY_SECONDS)

    def output(self) -> str:
        return self.log.read_text(errors="replace")

    def tables(self) -> list[str]:
        with psycopg.connect(self.database_url) as db:
            rows = db.execute(
                "SELECT quote_ident(schemaname) || '.' || quote_ident(tablename) FROM pg_tables"
                " WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
            ).fetchall()
        return [name for (name,) in rows]

    def make_new_tables_slow(self) -> None:
        """Whoever creates a table needs half a second more until others can see it."""
        with psycopg.connect(self.database_url) as db:
            db.execute(
                "CREATE FUNCTION slowly() RETURNS event_trigger LANGUAGE plpgsql"
                " AS 'BEGIN PERFORM pg_sleep(0.5); END'"
            )
            db.execute(
                "CREATE EVENT TRIGGER slowly ON ddl_command_end WHEN TAG IN ('CREATE TABLE')"
                " EXECUTE FUNCTION slowly()"
            )

    @contextmanager
    def slow_inserts(self) -> Iterator[None]:
        """Storing a new row takes three seconds: time to be killed in the middle."""
        with psycopg.connect(self.database_url, autocommit=True) as db:
            db.execute(
                "CREATE FUNCTION wait() RETURNS trigger LANGUAGE plpgsql"
                " AS 'BEGIN PERFORM pg_sleep(3); RETURN NEW; END'"
            )
            for table in self.tables():
                db.execute(
                    f"CREATE TRIGGER wait BEFORE INSERT ON {table}"
                    " FOR EACH ROW EXECUTE FUNCTION wait()"
                )
            yield
            db.execute("DROP FUNCTION wait CASCADE")

    def everything_stored(self) -> str:
        """Each row of each table, as text."""
        tables = self.tables()
        with psycopg.connect(self.database_url) as db:
            rows = [
                str(row)
                for table in tables
                for row in db.execute(f"SELECT t::text FROM {table} t").fetchall()
            ]
        return "\n".join(rows)

    def close(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                self.kill(process)
        self.atlas.close()
        self.mail.close()
        self.redis.close()
