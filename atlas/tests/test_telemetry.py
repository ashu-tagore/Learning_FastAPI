"""Metrics and traces (lesson 7.8): what they record, and what they must never hold."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from prometheus_client import REGISTRY
from sqlalchemy import Engine, text
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import create_async_engine

from atlas.api.telemetry import observe_answer, start_tracing, trace_queries, tracer
from atlas.llm import ChatEvent, LLMError, TextDelta
from atlas.logs import JsonFormatter
from tests.conftest import browser, sign_up
from tests.fake_llm import FakeOllama
from tests.test_ask import ON_TOPIC, ask, indexed  # noqa: F401  # a fixture

pytestmark = pytest.mark.anyio


def metric(name: str, **labels: str) -> float:
    """The metric's value now. Metrics live as long as the process: compare before and after."""
    return REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.fixture(scope="module")
def exporter() -> InMemorySpanExporter:
    """Keeps finished spans in memory. A process can set its tracer provider only once."""
    memory = InMemorySpanExporter()
    start_tracing(SimpleSpanProcessor(memory))
    return memory


@pytest.fixture
def spans(exporter: InMemorySpanExporter) -> InMemorySpanExporter:
    exporter.clear()
    return exporter


# ---------- Metrics ----------


async def test_requests_are_counted_by_route_not_by_path(client: httpx.AsyncClient) -> None:
    labels = {"method": "GET", "route": "/issues/{issue_id}", "status": "404"}
    before = metric("atlas_request_seconds_count", **labels)

    await client.get("/issues/998")
    await client.get("/issues/999")

    assert metric("atlas_request_seconds_count", **labels) == before + 2


async def test_unknown_paths_share_one_label(client: httpx.AsyncClient) -> None:
    await client.get("/wp-admin/setup.php")

    text = (await client.get("/metrics")).text
    assert 'route="unmatched"' in text
    assert "wp-admin" not in text


async def test_a_streamed_answer_is_measured_to_its_end(
    api_app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    async def slow_words() -> AsyncIterator[str]:
        yield "first"
        await asyncio.sleep(0.2)
        yield "last"

    @api_app.get("/slow-words")
    async def slow_route() -> StreamingResponse:
        return StreamingResponse(slow_words())

    caplog.set_level(logging.INFO, logger="atlas")
    async with browser(api_app) as client:
        await client.get("/slow-words")

    [line] = [r for r in caplog.records if r.getMessage() == "request finished"]
    assert json.loads(JsonFormatter().format(line))["duration_ms"] >= 200


async def test_an_unreachable_model_is_counted_although_the_status_is_200(
    client: httpx.AsyncClient,
    fake_ollama: FakeOllama,
    indexed: None,  # noqa: F811
) -> None:
    headers = await sign_up(client, "ada@example.com")
    fake_ollama.failures = [400]
    before = metric("atlas_answers_total", outcome="model_unavailable")

    events = await ask(client, headers, ON_TOPIC)

    assert events[-1][0] == "error"
    assert metric("atlas_answers_total", outcome="model_unavailable") == before + 1


async def test_a_reused_refresh_token_is_counted(client: httpx.AsyncClient) -> None:
    await sign_up(client, "ada@example.com")
    login = {"username": "ada@example.com", "password": "a-long-password"}
    token = (await client.post("/auth/login", data=login)).json()["refresh_token"]
    before = metric("atlas_refresh_tokens_reused_total")

    for _ in range(2):
        await client.post("/auth/refresh", json={"refresh_token": token})

    assert metric("atlas_refresh_tokens_reused_total") == before + 1


async def test_alerts_and_dashboard_ask_only_for_metrics_that_exist(
    client: httpx.AsyncClient,
) -> None:
    """A rule about a misspelt metric is valid, and never fires."""
    monitoring = Path(__file__).parent.parent / "monitoring"
    rules = (monitoring / "alerts.yml").read_text()
    dashboard = (monitoring / "grafana" / "dashboards" / "atlas.json").read_text()
    # atlas_replica is not a metric: it is the value of a label.
    asked_for = set(re.findall(r"\batlas_\w+", rules + dashboard)) - {"atlas_replica"}
    # A histogram "x" is exported as x_bucket, x_count and x_sum, but only once it was used.
    asked_for = {re.sub("_(bucket|count|sum)$", "", name) for name in asked_for}

    exported = set(re.findall(r"# HELP (atlas_\w+)", (await client.get("/metrics")).text))

    assert asked_for
    assert asked_for <= exported


# ---------- Traces ----------


def test_reading_and_writing_are_separate_spans(spans: InMemorySpanExporter) -> None:
    list(observe_answer(iter([TextDelta("It"), TextDelta(" stops")]), "answer"))

    assert [span.name for span in spans.get_finished_spans()] == [
        "model reads the prompt",
        "model writes the answer",
    ]


def test_a_failing_model_still_ends_its_span(spans: InMemorySpanExporter) -> None:
    def failing() -> Iterator[ChatEvent]:
        raise LLMError("the model is gone")
        yield  # never reached; makes this a generator

    with pytest.raises(LLMError):
        list(observe_answer(failing(), "answer"))

    [span] = spans.get_finished_spans()
    assert span.attributes is not None
    assert span.attributes["error.type"] == "LLMError"


async def test_a_trace_has_the_request_id_and_not_what_was_typed(
    client: httpx.AsyncClient, spans: InMemorySpanExporter
) -> None:
    await client.get("/issues?label=my-secret-plan", headers={"X-Request-ID": "report-42"})

    finished = spans.get_finished_spans()
    [request] = [span for span in finished if span.name == "GET /issues"]
    assert request.attributes is not None
    assert request.attributes["request_id"] == "report-42"
    assert all("my-secret-plan" not in span.to_json() for span in finished)


async def test_probes_are_not_traced(
    client: httpx.AsyncClient, spans: InMemorySpanExporter
) -> None:
    await client.get("/health")

    assert spans.get_finished_spans() == ()


async def test_a_failed_query_is_traced_without_the_values_in_its_error(
    engine: Engine, spans: InMemorySpanExporter
) -> None:
    async_engine = create_async_engine(engine.url)
    trace_queries(async_engine)

    with pytest.raises(DataError, match="ada@example.com"):
        async with async_engine.connect() as connection:
            with tracer.start_as_current_span("a request"):
                broken = text("SELECT CAST(CAST(:value AS text) AS int)")
                await connection.execute(broken, {"value": "ada@example.com"})
    await async_engine.dispose()

    [query] = [span for span in spans.get_finished_spans() if span.name == "SELECT"]
    assert query.status.status_code == StatusCode.ERROR
    assert "ada@example.com" not in query.to_json()


async def test_queries_outside_a_traced_request_are_not_traced(
    engine: Engine, spans: InMemorySpanExporter
) -> None:
    async_engine = create_async_engine(engine.url)
    trace_queries(async_engine)

    async with async_engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    await async_engine.dispose()

    assert spans.get_finished_spans() == ()
