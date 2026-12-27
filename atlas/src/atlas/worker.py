"""The worker process and the scheduler (lessons 5.1 and 5.2).

    atlas worker      receive job ids from the queue and run them, one at a time
    atlas scheduler   every few minutes, queue a sync of every repository

Run as many workers as you like: the queue hands each message to one of them, and
jobs.run_job makes a duplicate delivery harmless. Run one scheduler; two would only
create jobs that the one-pending-job rule then merges.
"""

import logging
import signal
import threading
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select

from atlas.jobs import LEASE, WorkerContext, create_job, run_job
from atlas.models import Job, Repo
from atlas.personal_data import apply_retention
from atlas.queue import WAIT_SECONDS

logger = logging.getLogger("atlas.worker")

# A job this long overdue has probably lost its queue message: the API crashed between
# committing and sending, or Redis lost its data. The scheduler re-sends it.
STUCK_AFTER = timedelta(minutes=5)

SCHEDULED = ("sync_repo", "sync_issues", "snapshot_repo", "embed_repo", "score_fits")


def work(
    ctx: WorkerContext,
    stop: threading.Event,
    wait_seconds: int = WAIT_SECONDS,
    stop_when_idle: bool = False,
) -> int:
    """Run jobs until `stop` is set; return how many deliveries were handled.

    stop_when_idle ends the loop at the first empty receive, for tests and one-off runs.
    """
    handled = 0
    while not stop.is_set():
        job_id = ctx.queue.receive(wait_seconds=wait_seconds)
        if job_id is None:
            if stop_when_idle:
                break
            continue

        outcome = run_job(ctx, job_id)
        # Acknowledge after running, never before: if this process dies mid-job, the
        # message reappears after the visibility timeout and another worker finishes it.
        ctx.queue.ack(job_id)
        handled += 1
        logger.info("job handled", extra={"job_id": job_id, "outcome": outcome})
    return handled


def schedule_once(ctx: WorkerContext) -> tuple[int, int]:
    """Queue a sync of every repository, and re-send stuck jobs; return (queued, resent)."""
    queued = 0
    with ctx.session_factory() as session, session.begin():
        repo_ids = list(session.scalars(select(Repo.id)))
        new_job_ids = []
        for repo_id in repo_ids:
            for kind in SCHEDULED:
                job_id, created = create_job(session, kind, repo_id)
                if created:
                    new_job_ids.append(job_id)

        # The database's clock, as for the lease itself (lesson 9.1).
        now = func.now()
        # A retry waiting out its backoff is due later, and must not be sent early.
        is_overdue = (Job.status == "queued") & (
            func.coalesce(Job.due_at, Job.created_at) < now - STUCK_AFTER
        )
        # Its worker was killed. The queue delivered the message again long ago, while the
        # lease still protected the job, so that delivery was skipped (lesson 7.9).
        is_abandoned = (Job.status == "running") & (Job.started_at < now - LEASE)
        stuck_job_ids = list(session.scalars(select(Job.id).where(is_overdue | is_abandoned)))

    # Sent only after the commit, so a worker never receives the id of an uncommitted job.
    for job_id in new_job_ids:
        ctx.queue.send(job_id)
        queued += 1
    # Re-sending may duplicate a message that was only slow, not lost. That is safe:
    # at-least-once delivery already allows duplicates.
    for job_id in stuck_job_ids:
        ctx.queue.send(job_id)
    return queued, len(stuck_job_ids)


def clean_up(ctx: WorkerContext) -> None:
    try:
        counts = apply_retention(ctx.session_factory)
    except Exception:
        # Tomorrow's run deletes today's rows too; syncing must not stop because of it.
        logger.exception("retention failed")
        return
    logger.info("retention applied", extra={"deleted": counts})


def run_scheduler(ctx: WorkerContext, stop: threading.Event) -> None:
    interval = ctx.settings.sync_interval_minutes * 60
    last_cleaned: date | None = None
    while not stop.is_set():
        today = datetime.now(UTC).date()
        if last_cleaned != today:
            clean_up(ctx)
            last_cleaned = today
        queued, resent = schedule_once(ctx)
        logger.info("scheduled syncs", extra={"queued": queued, "resent": resent})
        # Event.wait instead of time.sleep: a stop signal ends the wait immediately.
        stop.wait(interval)


def stop_on_signals() -> threading.Event:
    """An event set by Ctrl+C or SIGTERM (what Docker and ECS send before killing a process).

    The loops check it between jobs, so a job that has started is allowed to finish.
    """
    stop = threading.Event()

    def request_stop(signum: int, frame: object) -> None:
        logger.info("stopping after the current job", extra={"signal": signum})
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    return stop
