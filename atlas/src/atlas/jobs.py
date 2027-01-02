"""Background jobs: creating them, running them once, and deciding what happens on failure.

The rules (lessons 5.1 to 5.3):
- A job is a row in Postgres; the queue only carries its id.
- The queue delivers at least once, so running a job must be safe to repeat: a job that
  already succeeded is skipped, and the sync handlers converge on the same end state.
- A failed attempt is retried after a random, growing delay; after MAX_ATTEMPTS it is dead.
- A GitHub rate limit is not the job's fault: it waits until the limit resets, and the
  attempt is not counted.
- A worker may write a job's end only while the job is still its own. One that was paused
  past its lease finds the job taken over, and its transaction is undone (lesson 9.1).
- The database's clock decides when a lease is over: the workers' clocks may disagree.
"""

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import Float, Select, case, cast, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from atlas import github, gitrepo, storage
from atlas.config import Settings
from atlas.embedding import embed_pending
from atlas.events import EventStream
from atlas.fit import score_user_issues
from atlas.llm import ChatProvider, EmbeddingProvider
from atlas.models import Job, Repo, User
from atlas.queue import JobQueue
from atlas.snapshots import SnapshotStore

logger = logging.getLogger("atlas.jobs")

MAX_ATTEMPTS = 5
# A running job whose worker vanished (killed, crashed, lost its network) is taken over
# once this lease ends. Longer than any real sync; shorter than a user's patience.
LEASE = timedelta(minutes=10)
# Scoring stops after this long and queues itself again, so that syncs get their turn too.
SCORING_SECONDS = 180.0
# The same condition as the partial unique index ix_jobs_one_pending, word for word.
PENDING = text("status IN ('queued', 'running')")


@dataclass
class WorkerContext:
    """Everything a job needs from the outside world, so tests can swap any of it."""

    session_factory: sessionmaker[Session]
    queue: JobQueue
    settings: Settings
    snapshots: SnapshotStore
    events: EventStream
    embedder: EmbeddingProvider
    github_transport: httpx.AsyncBaseTransport | None = None
    # Only for scoring (lesson 8.5).
    chat: ChatProvider | None = None


def backoff_seconds(attempts: int, base: float = 30, cap: float = 3600) -> float:
    """Full jitter: a random delay up to an exponentially growing ceiling.

    Without the randomness, every job that failed in the same outage retries at the same
    moment and causes the next outage.
    """
    ceiling = min(cap, base * 2 ** (attempts - 1))
    return random.uniform(0, ceiling)


def create_job(session: Session, kind: str, repo_id: int) -> tuple[int, bool]:
    """The pending job of this kind for this repo: (id, True) if new, (id, False) if one existed.

    The partial unique index ix_jobs_one_pending makes "at most one pending job" a rule the
    database enforces, so two requests racing each other can't both create one.
    """
    statement = (
        insert(Job)
        .values(kind=kind, repo_id=repo_id)
        .on_conflict_do_nothing(
            index_elements=["kind", "repo_id"],
            # Literal SQL, not parameters: Postgres matches this condition to the partial
            # index's, and from the 11th run on one connection (once psycopg has prepared
            # the statement and Postgres switches to a generic plan) it can't match a
            # placeholder, and the INSERT fails (lesson 5.5).
            index_where=PENDING,
        )
        .returning(Job.id)
    )
    new_id = session.scalar(statement)
    if new_id is not None:
        return new_id, True

    existing_id = session.scalar(
        select(Job.id).where(Job.kind == kind, Job.repo_id == repo_id, PENDING)
    )
    if existing_id is None:
        # The pending job finished between the two statements: try once more.
        return create_job(session, kind, repo_id)
    return existing_id, False


def oldest_waiting_seconds() -> Select[float | None]:
    """How long the job at the head of the queue should have been running by now.

    Nothing at all without unfinished jobs, and negative while none of them is due yet.
    """
    # Behind a job that says "running" there may be no worker any more. Once its lease is
    # over, it waits like the others.
    should_run_at = case(
        (Job.status == "queued", func.coalesce(Job.due_at, Job.created_at)),
        else_=Job.started_at + LEASE,
    )
    age = func.extract("epoch", func.now() - func.min(should_run_at))
    return select(cast(age, Float)).where(Job.status.in_(["queued", "running"]))


def run_job(ctx: WorkerContext, job_id: int) -> str:
    """Run one delivery of a job and say what happened.

    "skipped": already finished or being run by another worker; nothing to do.
    "succeeded": done.
    "retrying": failed; queued again after a backoff delay.
    "deferred": GitHub's rate limit is used up; queued again for when it resets.
    "continued": did part of its work and is queued again at once (lesson 6.4).
    "dead": failed MAX_ATTEMPTS times; a person needs to look at last_error.
    "lost": another worker took the job over meanwhile; how this run ended was not saved.
    """
    job = _claim(ctx, job_id)
    if job is None:
        return "skipped"
    try:
        return _run_attempt(ctx, job)
    except JobLost:
        logger.warning("job taken over by another worker", extra={"job_id": job.id})
        return "lost"


def _run_attempt(ctx: WorkerContext, job: Job) -> str:
    try:
        _run_handler(ctx, job)
    except JobLost:
        raise
    except github.RateLimited as error:
        delay = (error.retry_at - datetime.now(UTC)).total_seconds() + 1
        _requeue(ctx, job, str(error), delay, undo_attempt=True)
        return "deferred"
    except MoreWorkRemains as progress:
        # Not a failure: the job did a slice of its work (already committed) and stopped
        # inside its lease. Queue it again at once, without counting an attempt.
        _requeue(ctx, job, str(progress), 0, undo_attempt=True)
        return "continued"
    except Exception as error:
        logger.exception("job failed", extra={"job_id": job.id, "kind": job.kind})
        if job.attempts >= MAX_ATTEMPTS:
            _mark_dead(ctx, job, describe(error))
            return "dead"
        _requeue(ctx, job, describe(error), backoff_seconds(job.attempts))
        return "retrying"
    return "succeeded"


class JobLost(Exception):
    """The job's lease ended while this worker was busy, and another worker has it now."""


def finish_attempt(session: Session, job: Job, **values: object) -> None:
    """Write how this attempt ended, in the caller's transaction, if the job is still ours.

    The attempt's number is the proof: a takeover raises it, so a worker that comes back
    late holds an old one. It finds no row, and raising undoes the whole transaction, with
    everything else the late worker was about to write.
    """
    still_ours = session.scalar(
        update(Job)
        .where(Job.id == job.id, Job.status == "running", Job.attempts == job.attempts)
        .values(**values)
        .returning(Job.id)
    )
    if still_ours is None:
        raise JobLost


def mark_succeeded(session: Session, job: Job) -> None:
    finish_attempt(session, job, status="succeeded", finished_at=func.now(), last_error=None)


def describe(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def _claim(ctx: WorkerContext, job_id: int) -> Job | None:
    """Mark the job running and count the attempt, unless someone else has it.

    One UPDATE decides: a duplicate delivery of a job that is running (with a live lease)
    or already finished matches no row, so exactly one worker runs each attempt.
    """
    is_waiting = Job.status == "queued"
    # func.now() is the database's clock. With each worker's own, one that ran ten minutes
    # fast took jobs away from healthy workers (lesson 9.1).
    is_abandoned = (Job.status == "running") & (Job.started_at < func.now() - LEASE)
    with ctx.session_factory() as session, session.begin():
        job = session.scalar(
            update(Job)
            .where(Job.id == job_id, is_waiting | is_abandoned)
            .values(status="running", started_at=func.now(), attempts=Job.attempts + 1)
            .returning(Job)
        )
        if job is not None:
            session.expunge(job)
        return job


def _requeue(
    ctx: WorkerContext, job: Job, error: str, delay: float, undo_attempt: bool = False
) -> None:
    attempts = job.attempts - 1 if undo_attempt else job.attempts
    delay = max(delay, 0)
    due_at = func.now() + timedelta(seconds=delay)
    with ctx.session_factory() as session, session.begin():
        finish_attempt(
            session, job, status="queued", attempts=attempts, last_error=error, due_at=due_at
        )
    # After the commit: a worker receiving this id must find the job queued again.
    ctx.queue.send(job.id, delay_seconds=delay)


def _mark_dead(ctx: WorkerContext, job: Job, error: str) -> None:
    with ctx.session_factory() as session, session.begin():
        finish_attempt(session, job, status="dead", last_error=error, finished_at=func.now())


def _run_handler(ctx: WorkerContext, job: Job) -> None:
    """Every handler does its slow outside work first, with no transaction open, and then
    writes its results and "succeeded" in one transaction: either both happen or neither
    does. If the worker dies in between, the next delivery redoes the job (lesson 7.4)."""
    # The session closes at once; the repository's values stay readable without it.
    with ctx.session_factory() as session:
        repo = session.get_one(Repo, job.repo_id)

    if job.kind == "sync_repo":
        sync_repo(ctx, job, repo)
    elif job.kind == "snapshot_repo":
        snapshot_repo(ctx, job, repo)
    elif job.kind == "embed_repo":
        embed_repo(ctx, job)
    elif job.kind == "score_fits":
        score_fits(ctx, job, repo)
    else:
        sync_issues(ctx, job, repo)


class MoreWorkRemains(Exception):
    """A job made progress and stopped early, on purpose, to stay inside its lease."""


def embed_repo(ctx: WorkerContext, job: Job) -> None:
    """Embed the repository's chunks that need it (lesson 6.4), one time-limited slice.

    embed_pending opens its own sessions and commits each batch: a slice can take
    minutes, and the batches it finished should survive whatever happens next.
    """
    summary = embed_pending(ctx.session_factory, ctx.embedder, job.repo_id)
    if summary.remaining:
        raise MoreWorkRemains(f"embedded {summary.embedded}; {summary.remaining} chunks remain")
    with ctx.session_factory() as session, session.begin():
        mark_succeeded(session, job)


def score_fits(ctx: WorkerContext, job: Job, repo: Repo) -> None:
    """Score this repository's new and changed issues for everybody with a profile (8.5)."""
    assert ctx.chat is not None  # every worker has one; only tests leave it out
    started = time.monotonic()
    with ctx.session_factory() as session:
        learners = session.scalars(select(User).where(User.skills_profile != "")).all()
        for learner in learners:
            left = SCORING_SECONDS - (time.monotonic() - started)
            summary = score_user_issues(
                session,
                ctx.chat,
                learner,
                repo.full_name,
                seconds=left,
                daily_limit_usd=ctx.settings.daily_limit_usd,
            )
            # Queued again, it would only meet the same limit: the next schedule is soon enough.
            if summary.remaining and not summary.limit_reached:
                raise MoreWorkRemains(f"{summary.remaining} issues remain for a learner")
    with ctx.session_factory() as session, session.begin():
        mark_succeeded(session, job)


def sync_repo(ctx: WorkerContext, job: Job, repo: Repo) -> None:
    """Bring the clone and the index up to the newest commit, re-indexing only what changed."""
    path = Path(ctx.settings.repos_dir) / repo.full_name
    url = f"{ctx.settings.git_base_url}/{repo.full_name}.git"
    head = gitrepo.clone_or_update(url, path)

    with ctx.session_factory() as session, session.begin():
        # Read again: the fetch may have taken minutes, and the diff must start from the
        # commit that is indexed now.
        repo = session.get_one(Repo, repo.id)
        previous = repo.indexed_commit
        can_diff = previous is not None and gitrepo.has_commit(path, previous)
        if can_diff and previous != head:
            assert previous is not None  # can_diff implies it; this tells mypy
            changes = gitrepo.changes_between(path, previous, head)
            storage.update_index(
                session, repo.full_name, path, changed=changes.changed, deleted=changes.deleted
            )
        elif previous != head:
            # First sync, or history was rewritten upstream: nothing to diff against.
            storage.index_folder(session, repo.full_name, path)
        repo.indexed_commit = head
        repo.code_synced_at = func.now()
        mark_succeeded(session, job)


def snapshot_repo(ctx: WorkerContext, job: Job, repo: Repo) -> None:
    """Store a snapshot of the indexed commit, unless it's stored already; prune old ones.

    A separate job from sync_repo on purpose: if object storage is down, indexing carries
    on, and only snapshots wait for their retries.
    """
    commit = repo.indexed_commit
    if commit is not None:  # None: never indexed, so nothing to snapshot yet
        path = Path(ctx.settings.repos_dir) / repo.full_name
        url = f"{ctx.settings.git_base_url}/{repo.full_name}.git"
        # This worker may not have the clone (another one did the sync); fetch brings the
        # indexed commit, unless upstream history was rewritten since.
        gitrepo.clone_or_update(url, path)
        ctx.snapshots.upload(repo.full_name, commit, path)
        ctx.snapshots.prune(repo.full_name, keep=ctx.settings.snapshots_kept)
    with ctx.session_factory() as session, session.begin():
        mark_succeeded(session, job)


def sync_issues(ctx: WorkerContext, job: Job, repo: Repo) -> None:
    """Fetch only the issues that changed since the last poll, apply them, and announce them."""
    token = ctx.settings.github_token
    changes = asyncio.run(
        github.fetch_issue_changes(
            repo.full_name,
            since=repo.issues_synced_until,
            etag=repo.issues_etag,
            token=token.get_secret_value() if token else None,
            transport=ctx.github_transport,
        )
    )

    with ctx.session_factory() as session, session.begin():
        mark_succeeded(session, job)
        if changes.not_modified:
            return

        # The poll is named by where it started. A retry of a failed job starts from the same
        # watermark (the failed attempt's update was rolled back), so its events get the same
        # keys and consumers ignore the copies.
        since = repo.issues_synced_until
        poll = since.isoformat() if since else "first"
        issue_events = storage.apply_issue_changes(
            session, repo.full_name, changes.open_issues, changes.closed_numbers, poll=poll
        )
        # Published before this transaction commits: the events describe what happened on
        # GitHub, which is true whether or not Atlas's own write succeeds. If the commit
        # fails, the retry publishes them again under the same keys.
        ctx.events.publish(issue_events)
        synced = session.get_one(Repo, repo.id)
        synced.issues_etag = changes.etag
        synced.issues_synced_until = changes.newest_update
