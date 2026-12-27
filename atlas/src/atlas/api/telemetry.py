"""What the API reports about itself: metrics for alerts, traces for explanations (lesson 7.8).

Metrics say that something is wrong: numbers over all requests, kept in this process and
collected from GET /metrics every few seconds. Traces say where the time of one request
went; they are sent to `otlp_endpoint`, or not made at all when that is unset.

Neither may hold what a user typed. Metrics carry route templates, never paths, and traces
carry SQL with placeholders, never the values.
"""

import asyncio
import logging
import math
import time
from collections.abc import Iterator, MutableMapping
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import StatusCode
from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from atlas.jobs import oldest_waiting_seconds
from atlas.llm import ChatEvent, TextDelta
from atlas.outbox import oldest_unpublished_seconds
from atlas.timeouts import stop_without_waiting

logger = logging.getLogger("atlas.api")

# From a cache hit to a long answer on a CPU. A percentile can't be more exact than the
# bucket it falls in, so the bounds are close together where alerts and people care.
SECONDS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 45, 60, 120, 300)

REQUESTS = Histogram(
    "atlas_request_seconds",
    "Time from a request's arrival to the last byte of its response",
    ["method", "route", "status"],
    buckets=SECONDS,
)
FIRST_WORD = Histogram(
    "atlas_first_word_seconds",
    "Time from asking the model to the first word of its answer",
    ["purpose"],
    buckets=SECONDS,
)
# A failed answer is still a 200: its status was sent before the model was asked. Without
# this counter, a model that is down looks like perfect health.
ANSWERS = Counter("atlas_answers", "Streamed answers, by how they ended", ["outcome"])
for outcome in ("answered", "not_found", "model_unavailable"):
    # Present as 0 from the start: Prometheus can't see the first failure of a counter that
    # didn't exist a moment ago.
    ANSWERS.labels(outcome)
DEPENDENCY_CALLS = Counter(
    "atlas_dependency_calls",
    "Calls to the model server: ok, failed, or refused by Atlas itself (lesson 7.9)",
    ["dependency", "outcome"],
)
STOLEN_TOKENS = Counter(
    "atlas_refresh_tokens_reused", "Refresh tokens used a second time, so probably stolen"
)
# Asked of the database at every GET /metrics, not kept in this process: a worker that died
# can't report anything, but the jobs it doesn't take grow old (lesson 7.15).
OLDEST_WAITING_JOB = Gauge(
    "atlas_oldest_waiting_job_seconds", "How long the job at the head of the queue is overdue"
)
OLDEST_WAITING_EVENT = Gauge(
    "atlas_oldest_waiting_event_seconds", "How long the oldest unpublished event has waited"
)

tracer = trace.get_tracer("atlas")


def observe_request(scope: Any, status: int, seconds: float) -> None:
    # The template ("/issues/{issue_id}"), not the path: every distinct label value is a time
    # series of its own, and a scanner trying random URLs could create millions.
    route = getattr(scope.get("route"), "path", "unmatched")
    REQUESTS.labels(scope["method"], route, status).observe(seconds)


async def observe_waiting_work(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def ask() -> None:
        async with session_factory() as session:
            overdue = await session.scalar(oldest_waiting_seconds())
            unpublished = await session.scalar(oldest_unpublished_seconds())
        OLDEST_WAITING_JOB.set(max(0.0, overdue or 0.0))
        OLDEST_WAITING_EVENT.set(unpublished or 0.0)

    # Unknown until the answer is there, which is not the same as zero.
    OLDEST_WAITING_JOB.set(math.nan)
    OLDEST_WAITING_EVENT.set(math.nan)
    question = asyncio.create_task(ask())
    # The other metrics matter most when the database is in trouble, and Prometheus takes
    # an API that doesn't answer it in time for a dead one.
    finished, _ = await asyncio.wait({question}, timeout=2)
    if not finished:
        stop_without_waiting(question)
    elif isinstance(question.exception(), SQLAlchemyError):
        logger.warning("couldn't ask how long jobs and events have been waiting")
    else:
        await question


def observe_answer(events: Iterator[ChatEvent], purpose: str) -> Iterator[ChatEvent]:
    """Pass a model's stream through, recording how long it read and how long it wrote."""
    started = time.perf_counter()
    # Not made the "current" span: this generator is paused between events, and other code
    # runs in the meantime.
    span = tracer.start_span("model reads the prompt")
    is_first_word = True
    try:
        for item in events:
            if is_first_word and isinstance(item, TextDelta):
                is_first_word = False
                FIRST_WORD.labels(purpose).observe(time.perf_counter() - started)
                span.end()
                span = tracer.start_span("model writes the answer")
            yield item
        ANSWERS.labels("answered").inc()
    except Exception as error:
        span.set_attribute("error.type", type(error).__name__)
        span.set_status(StatusCode.ERROR)
        raise
    finally:
        span.end()


def is_a_probe(scope: MutableMapping[str, Any]) -> bool:
    """Requests that machines send every few seconds: never interesting in a trace."""
    return scope["path"] in ("/health", "/ready", "/metrics")


class _WithoutQueryStrings(SpanProcessor):
    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        # FastAPI records what follows the "?", which is what people searched for. Logs
        # leave it out for the same reason (lesson 4.15).
        if span.attributes and "url.query" in span.attributes:
            span.set_attribute("url.query", "removed")


def start_tracing(destination: SpanProcessor) -> TracerProvider:
    """Make a trace of every request in this process. FastAPI adds its own spans to it."""
    provider = TracerProvider(resource=Resource.create({"service.name": "atlas-api"}))
    provider.add_span_processor(_WithoutQueryStrings())
    provider.add_span_processor(destination)
    trace.set_tracer_provider(provider)
    return provider


def send_to(otlp_endpoint: str) -> SpanProcessor:
    # In batches from a background thread: a slow or missing collector delays no request.
    return BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{otlp_endpoint}/v1/traces"))


def trace_queries(engine: AsyncEngine) -> None:
    """Add a span for every SQL statement to the trace of the request that ran it.

    Three SQLAlchemy events rather than the ready-made library: that one also stores the
    database's error message, which can quote a value ("Key (email)=(ada@...) exists").
    """

    def started(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        # Outside a traced request (a health check, startup) it would be a trace of its own.
        if not trace.get_current_span().is_recording():
            return
        verb = statement.split(maxsplit=1)[0]
        context.atlas_span = tracer.start_span(verb, attributes={"db.query.text": statement})

    def finished(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        if hasattr(context, "atlas_span"):
            context.atlas_span.end()

    def failed(error: ExceptionContext) -> None:
        span = getattr(error.execution_context, "atlas_span", None)
        if span is not None:
            span.set_attribute("error.type", type(error.original_exception).__name__)
            span.set_status(StatusCode.ERROR)
            span.end()

    event.listen(engine.sync_engine, "before_cursor_execute", started)
    event.listen(engine.sync_engine, "after_cursor_execute", finished)
    event.listen(engine.sync_engine, "handle_error", failed)
