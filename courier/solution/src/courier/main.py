"""Courier: an email when an Issue Brief waits for its reader (lesson 9.5).

    Redis stream -> inbox (a table) -> ask Atlas -> mail server

Run as many as you like. Each step can be repeated, so a crash at any moment costs a delay,
or at worst a second copy of an email with the same Message-ID.
"""

import json
import logging
import signal
import smtplib
import socket
import threading
import time
from datetime import timedelta
from email.message import EmailMessage
from typing import Any, cast

import httpx
import psycopg
import redis
from pydantic import BaseModel, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from courier.inbox import Inbox, Task

logger = logging.getLogger("courier")

STREAM = "atlas:events:runs"
GROUP = "courier"
CLEAN_UP_SECONDS = 3600
# Seconds of silence, not in total: an email takes seven answers. An attempt has to end before
# RETRY_SECONDS have passed, or the next one begins next to it, and an email goes out twice.
ATLAS_TIMEOUT = 5
MAIL_TIMEOUT = 5


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    database_url: str
    redis_url: str
    atlas_url: str
    atlas_token: SecretStr
    app_url: str
    smtp_host: str
    smtp_port: int = 25
    mail_from: str
    retry_seconds: float = 60


class Recipient(BaseModel):
    """Atlas's answer. Checked, because it comes from another program."""

    status: str
    email: str | None
    repo: str
    issue_number: int
    issue_title: str


class TryAgain(Exception):
    """Something that may work later. The text goes into the log, so it names nobody."""


# ---------- Events in ----------


class Events:
    def __init__(self, url: str, claim_after: float) -> None:
        self.client = redis.Redis.from_url(url, decode_responses=True, encoding_errors="replace")
        self.claim_after_ms = int(claim_after * 1000)
        self.name = f"{socket.gethostname()}-{time.time_ns()}"

    def join(self) -> None:
        """From the beginning of the stream: briefs may have become ready before us."""
        try:
            self.client.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except redis.ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    def store_new_ones(self, inbox: Inbox, wait_ms: int) -> None:
        claimed = self.client.xautoclaim(
            STREAM, GROUP, self.name, min_idle_time=self.claim_after_ms
        )[1]
        # BLOCK 0 would mean "for ever".
        answer = cast(
            list[Any],
            self.client.xreadgroup(
                GROUP, self.name, {STREAM: ">"}, count=100, block=wait_ms or None
            ),
        )
        new = answer[0][1] if answer else []
        for entry_id, fields in claimed + new:
            run_id = run_that_waits(fields)
            if run_id is not None:
                try:
                    inbox.add(fields["id"], run_id)
                except psycopg.DataError:
                    logger.warning("ignored an event that can't be stored")
            # Last: after a crash before this line, Redis gives the event to another courier.
            self.client.xack(STREAM, GROUP, entry_id)


def run_that_waits(fields: dict[str, str]) -> int | None:
    """The run whose brief became ready, or None for any other event, nonsense included."""
    if fields.get("type") != "run.status_changed" or "id" not in fields:
        return None
    try:
        data = json.loads(fields["data"])
        is_ready = data["status"] == "waiting_approval"
        return int(data["run_id"]) if is_ready else None
    except (ValueError, KeyError, TypeError, OverflowError):
        logger.warning("ignored an event that can't be read")
        return None


# ---------- Emails out ----------


def ask_atlas(settings: Settings, run_id: int) -> Recipient | None:
    """Whom to write to, as of now; None if there is nobody."""
    try:
        response = httpx.get(
            f"{settings.atlas_url}/internal/runs/{run_id}/recipient",
            headers={"Authorization": f"Bearer {settings.atlas_token.get_secret_value()}"},
            timeout=ATLAS_TIMEOUT,
        )
    except httpx.HTTPError as error:
        raise TryAgain(f"Atlas can't be reached: {type(error).__name__}") from error
    # A 404 can also come from a wrong address or a proxy. Those are repaired; a run isn't.
    is_gone = response.status_code == 404 and '"run_not_found"' in response.text
    if is_gone:
        return None
    if response.status_code != 200:
        raise TryAgain(f"Atlas answered {response.status_code}")
    try:
        recipient = Recipient.model_validate_json(response.content)
    except ValidationError as error:
        raise TryAgain("Atlas answered something else than agreed") from error
    is_wanted = recipient.status == "waiting_approval" and recipient.email is not None
    return recipient if is_wanted else None


def write_email(settings: Settings, task: Task, to: Recipient) -> EmailMessage:
    # A stranger wrote the title. A line break in a header would begin another header.
    title = " ".join(to.issue_title.split())
    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = to.email
    message["Subject"] = f"Your brief for #{to.issue_number} is ready: {title}"
    # The same for each attempt, so that a mail program can recognise a second copy.
    message["Message-ID"] = f"<{task.event_id}@courier.atlas>"
    message.set_content(
        f"Atlas has finished its work on an issue of {to.repo}:\n\n"
        f"  #{to.issue_number} {title}\n\n"
        f"Read the brief and decide: {settings.app_url}\n\n"
        "You get this email because you asked for it in your profile. Turn it off there.\n"
    )
    return message


def send(settings: Settings, message: EmailMessage) -> bool:
    """False if the mail server will never take it."""
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=MAIL_TIMEOUT) as server:
            server.send_message(message)
        return True
    except smtplib.SMTPRecipientsRefused as error:
        codes = [code for code, _ in error.recipients.values()]
        is_final = all(code >= 500 for code in codes)
    except smtplib.SMTPResponseException as error:
        codes = [error.smtp_code]
        is_final = error.smtp_code >= 500
    except (smtplib.SMTPException, OSError) as error:
        raise TryAgain(f"mail server: {type(error).__name__}") from error
    # Only the codes: the server's own words often repeat the address.
    if not is_final:
        raise TryAgain(f"mail server answered {codes}")
    logger.warning("mail server refused for good: %s", codes)
    return False


def handle(settings: Settings, inbox: Inbox, task: Task) -> None:
    try:
        recipient = ask_atlas(settings, task.run_id)
        if recipient is None:
            outcome = "not needed"
        else:
            was_sent = send(settings, write_email(settings, task, recipient))
            outcome = "sent" if was_sent else "refused"
    except TryAgain as problem:
        logger.warning("run %d, attempt %d: %s", task.run_id, task.attempts, problem)
        return
    except ValueError as error:
        # An address or number that doesn't fit into an email. No text: it may be the address.
        logger.error("run %d: no email can be written: %s", task.run_id, type(error).__name__)
        outcome = "impossible"
    inbox.finish(task, outcome)
    logger.info("run %d: %s", task.run_id, outcome)


# ---------- The loop ----------


def work(settings: Settings, stop: threading.Event) -> None:
    first_wait = timedelta(seconds=settings.retry_seconds)
    inbox = Inbox(settings.database_url, first_wait)
    events = Events(settings.redis_url, settings.retry_seconds)
    events.join()
    cleaned_at = float("-inf")
    task: Task | None = None
    while not stop.is_set():
        # Waits for new events only when there was nothing to do.
        events.store_new_ones(inbox, wait_ms=0 if task else 500)
        task = inbox.take()
        if task is not None:
            handle(settings, inbox, task)
        if time.monotonic() - cleaned_at > CLEAN_UP_SECONDS:
            inbox.clean_up()
            cleaned_at = time.monotonic()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # It logs each address it asks.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()  # type: ignore[call-arg]  # from the environment
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    logger.info("started")
    while not stop.is_set():
        try:
            work(settings, stop)
        except (redis.RedisError, psycopg.OperationalError) as error:
            # Nothing is lost: events stay in Redis, tasks in the inbox. Begin again.
            logger.error("database or Redis unreachable: %s", type(error).__name__)
            stop.wait(2)
    logger.info("stopped")
