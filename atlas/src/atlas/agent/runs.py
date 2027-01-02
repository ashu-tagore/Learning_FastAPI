"""An agent's run as rows in Postgres: what happened, and what may happen next (lesson 8.3).

    queued ---> running ---> waiting_approval ---> done | rejected
      ^  \\        /  \\
      |   v      v    +----> not_actionable | failed
      +-- paused
    Everything that isn't over can be cancelled.

A run is its steps: the task, each reply of the model and each tool result is one row, added
once and never changed. The conversation is rebuilt from them, so no process has to
remember it, and a run can go on in another one.
"""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from atlas.llm import ChatResult, Message, ToolCall
from atlas.llm.calls import record
from atlas.models import AgentRun, Issue, LlmCall, RunStep, User
from atlas.outbox import add_event
from atlas.untrusted import quoted

UNFINISHED = ("queued", "running", "paused", "waiting_approval")

# From which statuses each change may start. Any other is refused.
ALLOWED_FROM = {
    "queued": ("paused",),
    "paused": ("queued", "running"),
    "cancelled": UNFINISHED,
    # Also when paused: the step in progress at that moment may turn out to be the last.
    "waiting_approval": ("running", "paused"),
    "not_actionable": ("running", "paused"),
    "failed": ("running", "paused"),
    # Only a person gets a run to these (lesson 8.7).
    "done": ("waiting_approval",),
    "rejected": ("waiting_approval",),
}

# One user can't fill the queue for everybody, or spend without a limit.
MAX_UNFINISHED = 3

# The model reads the task again at every turn.
BODY_CHARS = 6_000

# A run whose worker vanished is taken over after this long. Longer than the slowest step:
# a model may take 9 minutes to answer.
LEASE = timedelta(minutes=12)
# A brief is a long answer, and a small CPU writes a few words per second. With 5 minutes, one
# run in seven was cut off, mostly while it wrote its brief (lesson 10.4).
MODEL_SECONDS = 9 * 60.0


class RunExists(Exception):
    """The user already has an unfinished run for this issue."""


class TooManyRuns(Exception):
    """The user has as many unfinished runs as one person may have."""


class NotIndexed(Exception):
    """Atlas has not read the repository's code yet."""


class RunTaken(Exception):
    """The run was cancelled, or another worker has already added this step."""


@dataclass(frozen=True)
class RunLimits:
    max_turns: int = 15
    # Everything the model reads and writes. The conversation is read again at each turn.
    token_budget: int = 200_000
    # Working time: a paused or waiting run doesn't use any.
    max_seconds: int = 30 * 60


@dataclass(frozen=True)
class RunState:
    """A run as it is now, as plain values: nothing here touches the database again."""

    id: int
    status: str
    repo: str
    commit: str
    conversation: list[Message]
    turns: int
    max_turns: int
    tokens_used: int
    token_budget: int
    seconds_used: float
    max_seconds: int
    attempts: int
    user_id: int

    @property
    def used_up(self) -> str | None:
        """The limit this run has reached, in words for the user."""
        if self.turns >= self.max_turns:
            return f"The model used all of its {self.max_turns} turns without an answer."
        if self.tokens_used >= self.token_budget:
            return f"The run used its budget of {self.token_budget:,} tokens."
        if self.seconds_used >= self.max_seconds:
            return f"The run used its {self.max_seconds // 60} minutes of working time."
        return None

    @property
    def reminders(self) -> int:
        """How often the model had to be told to go on. The first message is the task."""
        return sum(message.role == "user" for message in self.conversation[1:])

    @property
    def unanswered(self) -> list[ToolCall]:
        """Tools the model asked for that have no result yet: the next things to do."""
        # Only results after the last reply count: not every provider makes ids that are
        # unique in the whole conversation.
        answered = set()
        for message in reversed(self.conversation):
            if message.answers is None:
                return [call for call in message.tool_calls if call.id not in answered]
            answered.add(message.answers.id)
        return []


def create_run(
    session: Session, user_id: int, issue: Issue, limits: RunLimits, commit: str | None = None
) -> AgentRun:
    """`commit` is for evaluations (lesson 8.9); a run normally takes the indexed one."""
    # Locks the user's row: two requests at once would both count two runs and add a third.
    session.execute(select(User.id).where(User.id == user_id).with_for_update())
    unfinished = session.scalar(
        select(func.count())
        .select_from(AgentRun)
        .where(AgentRun.user_id == user_id, AgentRun.status.in_(UNFINISHED))
    )
    if unfinished is not None and unfinished >= MAX_UNFINISHED:
        raise TooManyRuns

    commit = commit or issue.repo.indexed_commit
    if commit is None:
        raise NotIndexed
    labels = sorted(label.name for label in issue.labels)
    body = issue.body[:BODY_CHARS].strip() or "(no description)"
    text = quoted("issue", f"{issue.title}\nLabels: {', '.join(labels) or 'none'}\n\n{body}")
    task = f"Investigate issue #{issue.number}.\n\n{text}"
    run = AgentRun(
        user_id=user_id,
        repo_id=issue.repo_id,
        issue_number=issue.number,
        issue_title=issue.title,
        issue_labels=labels,
        commit=commit,
        max_turns=limits.max_turns,
        token_budget=limits.token_budget,
        max_seconds=limits.max_seconds,
        steps=[RunStep(ordinal=0, kind="task", content=task, started_at=func.now())],
    )
    try:
        with session.begin_nested():
            session.add(run)
    except IntegrityError as error:
        raise RunExists from error
    return run


def copy_run(session: Session, run_id: int, before_step: int) -> int:
    """Start a new run with the first steps of an old one, which stays as it is (lesson 10.3).

    It goes on where the model speaks next. With a changed prompt or tool, that tries the
    change on exactly the situation where the old run went wrong, minutes later than from
    the beginning.
    """
    old = session.get_one(AgentRun, run_id, options=[selectinload(AgentRun.steps)])
    kept = [step for step in old.steps if step.ordinal < before_step]
    is_the_models_turn = any(
        step.ordinal == before_step and step.kind == "model" for step in old.steps
    )
    if not is_the_models_turn:
        raise ValueError(f"Step {before_step} of run {run_id} is not a reply of the model.")
    replies = [step.llm_call_id for step in kept if step.kind == "model"]
    tokens = session.scalar(
        select(func.sum(LlmCall.input_tokens + LlmCall.output_tokens)).where(
            LlmCall.id.in_(replies)
        )
    )
    new = AgentRun(
        user_id=old.user_id,
        repo_id=old.repo_id,
        issue_number=old.issue_number,
        issue_title=old.issue_title,
        issue_labels=old.issue_labels,
        commit=old.commit,
        max_turns=old.max_turns,
        token_budget=old.token_budget,
        max_seconds=old.max_seconds,
        # What the kept steps have used: the copy gets no more than the old run had left.
        turns=len(replies),
        tokens_used=tokens or 0,
        seconds_used=sum((s.finished_at - s.started_at).total_seconds() for s in kept),
        steps=[copy_of(step) for step in kept],
    )
    session.add(new)
    session.flush()
    return new.id


def copy_of(step: RunStep) -> RunStep:
    columns = [c.key for c in RunStep.__table__.columns if c.key not in ("id", "run_id")]
    return RunStep(**{name: getattr(step, name) for name in columns})


def change_status(session: Session, run_id: int, status: str, reason: str | None = None) -> bool:
    """Move a run to another status, if the one it's in allows that; False if it doesn't.

    A single UPDATE that carries the condition: between asking "is it running?" and saying
    "then cancel it", somebody else could have finished it.
    """
    is_final = status not in UNFINISHED
    changed = session.scalar(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status.in_(ALLOWED_FROM[status]))
        .values(
            status=status,
            reason=reason,
            # A person who resumes a run gives it a new chance.
            attempts=0,
            lease_until=None,
            finished_at=func.now() if is_final else None,
        )
        .returning(AgentRun.id)
    )
    if changed is None:
        return False
    # In the same transaction: whoever waits for this change will hear of it, or it didn't
    # happen (lesson 9.3).
    add_event(session, "run.status_changed", {"run_id": run_id, "status": status})
    return True


def claim_run(session: Session, run_id: int | None = None) -> int | None:
    """Take the oldest run that waits, or whose worker has disappeared; or one in particular.

    SKIP LOCKED: a second worker asking at the same moment doesn't wait for the first one's
    choice, it takes the next run.
    """
    is_waiting = AgentRun.status == "queued"
    is_abandoned = (AgentRun.status == "running") & (AgentRun.lease_until <= func.now())
    oldest = (
        select(AgentRun.id)
        .where(or_(is_waiting, is_abandoned))
        .order_by(AgentRun.created_at, AgentRun.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if run_id is not None:
        oldest = oldest.where(AgentRun.id == run_id)
    return session.scalar(
        update(AgentRun)
        .where(AgentRun.id == oldest.scalar_subquery())
        .values(
            status="running",
            lease_until=func.now() + LEASE,
            attempts=AgentRun.attempts + 1,
            started_at=func.coalesce(AgentRun.started_at, func.now()),
        )
        .returning(AgentRun.id)
    )


def hand_over(session: Session, run_id: int) -> None:
    """Let another worker take the run at once, instead of when the lease ends."""
    session.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "running")
        .values(lease_until=func.now(), attempts=0)
    )


def retry_later(session: Session, run_id: int, wait: timedelta) -> None:
    session.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "running")
        .values(lease_until=func.now() + wait)
    )


def load_run(session: Session, run_id: int) -> RunState | None:
    """The run as it is now; None if it's gone, for example with its user's account."""
    run = session.scalar(
        select(AgentRun)
        .where(AgentRun.id == run_id)
        .options(selectinload(AgentRun.steps), selectinload(AgentRun.repo))
    )
    if run is None:
        return None
    return RunState(
        id=run.id,
        status=run.status,
        repo=run.repo.full_name,
        commit=run.commit,
        conversation=[as_message(step) for step in run.steps],
        turns=run.turns,
        max_turns=run.max_turns,
        tokens_used=run.tokens_used,
        token_budget=run.token_budget,
        seconds_used=run.seconds_used,
        max_seconds=run.max_seconds,
        attempts=run.attempts,
        user_id=run.user_id,
    )


def add_step(
    session: Session,
    state: RunState,
    message: Message,
    seconds: float,
    reply: ChatResult | None = None,
) -> None:
    """Add the next step and its cost, in the caller's transaction.

    Raises RunTaken if the step no longer belongs in the run. A run paused in the middle of a
    step still gets it: the work is done and paid for.
    """
    still_ours = session.scalar(
        update(AgentRun)
        .where(AgentRun.id == state.id, AgentRun.status.in_(["running", "paused"]))
        .values(
            turns=AgentRun.turns + (1 if reply else 0),
            tokens_used=AgentRun.tokens_used
            + (reply.input_tokens + reply.output_tokens if reply else 0),
            seconds_used=AgentRun.seconds_used + seconds,
            # The worker that saves this step goes on to the next: its first attempt.
            attempts=1,
            lease_until=func.now() + LEASE,
        )
        .returning(AgentRun.id)
    )
    if still_ours is None:
        raise RunTaken
    step = as_step(message)
    step.run_id = state.id
    step.ordinal = len(state.conversation)
    # The database's clock for both: the workers' clocks may disagree.
    step.finished_at = func.clock_timestamp()
    step.started_at = func.clock_timestamp() - timedelta(seconds=seconds)
    if reply is not None:
        call = record(session, reply, state.user_id)
        session.flush()
        step.llm_call_id = call.id
    session.add(step)
    try:
        session.flush()
    except IntegrityError as error:
        raise RunTaken from error


def as_step(message: Message) -> RunStep:
    if message.role == "user":
        return RunStep(kind="reminder", content=message.content)
    if message.answers is not None:
        return RunStep(
            kind="tool",
            # Postgres can't store this one character, and a tool may return anything.
            content=message.content.replace("\x00", ""),
            call_id=message.answers.id,
            tool_name=message.answers.name,
            arguments=message.answers.arguments,
            is_error=message.is_error,
        )
    return RunStep(
        kind="model",
        content=message.content,
        tool_calls=[
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in message.tool_calls
        ],
        provider_content=message.provider_content,
    )


def as_message(step: RunStep) -> Message:
    if step.kind in ("task", "reminder"):
        return Message("user", step.content)
    if step.kind == "tool":
        assert step.call_id is not None and step.tool_name is not None
        call = ToolCall(step.call_id, step.tool_name, step.arguments or {})
        return Message("tool", step.content, answers=call, is_error=step.is_error)
    return Message(
        "assistant",
        step.content,
        tool_calls=tuple(
            ToolCall(call["id"], call["name"], call["arguments"]) for call in step.tool_calls or []
        ),
        provider_content=step.provider_content,
    )
