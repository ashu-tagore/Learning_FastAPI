"""A worker that was paused, not dead, and comes back after its job moved on (lesson 9.1)."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, tzinfo

import httpx
import pytest
from sqlalchemy import select, update

from atlas import jobs
from atlas.jobs import WorkerContext, create_job, run_job
from atlas.models import Issue, Job
from tests.fake_github import FakeIssueTracker
from tests.test_jobs import add_repo, load_job, queue_job

Answer = Callable[[httpx.Request], httpx.Response]


def pause_during_request(
    worker: WorkerContext, meanwhile: Callable[[], None], then: Answer
) -> None:
    """The worker's next request to GitHub takes so long that `meanwhile` happens first."""
    normal = worker.github_transport

    def handle(request: httpx.Request) -> httpx.Response:
        worker.github_transport = normal
        # In a thread of its own, because the paused worker still occupies this one.
        with ThreadPoolExecutor() as other_worker:
            other_worker.submit(meanwhile).result()
        return then(request)

    worker.github_transport = httpx.MockTransport(handle)


def end_lease(worker: WorkerContext, job_id: int) -> None:
    long_ago = datetime.now(UTC) - timedelta(minutes=11)
    with worker.session_factory() as session, session.begin():
        session.execute(update(Job).where(Job.id == job_id).values(started_at=long_ago))


def connection_lost(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("the connection died during the pause")


def test_a_late_failure_does_not_reopen_a_finished_job(worker: WorkerContext) -> None:
    job_id = queue_job(worker, "sync_issues", add_repo(worker))

    def second_worker_finishes() -> None:
        end_lease(worker, job_id)
        assert run_job(worker, job_id) == "succeeded"

    pause_during_request(worker, second_worker_finishes, then=connection_lost)

    assert run_job(worker, job_id) == "lost"
    job = load_job(worker, job_id)
    assert (job.status, job.attempts, job.last_error) == ("succeeded", 2, None)


def test_a_late_failure_does_not_collide_with_the_next_job(worker: WorkerContext) -> None:
    repo_id = add_repo(worker)
    job_id = queue_job(worker, "sync_issues", repo_id)

    def second_worker_finishes_and_the_scheduler_goes_on() -> None:
        end_lease(worker, job_id)
        run_job(worker, job_id)
        with worker.session_factory() as session, session.begin():
            create_job(session, "sync_issues", repo_id)

    pause_during_request(
        worker, second_worker_finishes_and_the_scheduler_goes_on, then=connection_lost
    )

    assert run_job(worker, job_id) == "lost"


def test_late_results_are_thrown_away(
    worker: WorkerContext, issue_tracker: FakeIssueTracker
) -> None:
    issue_tracker.put(1, "Crash", "2026-11-01T10:00:00Z")
    job_id = queue_job(worker, "sync_issues", add_repo(worker))
    answer_before_the_pause: list[httpx.Response] = []

    def second_worker_sees_it_closed() -> None:
        issue_tracker.put(1, "Crash", "2026-11-03T10:00:00Z", state="closed")
        end_lease(worker, job_id)
        run_job(worker, job_id)

    def remember(request: httpx.Request) -> httpx.Response:
        return answer_before_the_pause[0]

    probe = httpx.Request("GET", "https://api.github.com/repos/pytorch/ignite/issues?state=all")
    answer_before_the_pause.append(issue_tracker.handle(probe))
    pause_during_request(worker, second_worker_sees_it_closed, then=remember)

    assert run_job(worker, job_id) == "lost"
    with worker.session_factory() as session:
        assert session.scalars(select(Issue.number)).all() == []


class ElevenMinutesFast(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "ElevenMinutesFast":
        return super().now(tz) + timedelta(minutes=11)


def test_a_worker_whose_clock_is_fast_does_not_steal_jobs(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = queue_job(worker, "sync_issues", add_repo(worker))
    outcomes: list[str] = []

    def worker_with_a_fast_clock_tries() -> None:
        with monkeypatch.context() as patch:
            patch.setattr(jobs, "datetime", ElevenMinutesFast)
            outcomes.append(run_job(worker, job_id))

    pause_during_request(
        worker, worker_with_a_fast_clock_tries, then=lambda request: httpx.Response(200, json=[])
    )

    assert run_job(worker, job_id) == "succeeded"
    assert outcomes == ["skipped"]
