"""The Atlas web API.

Run it with:
    uv run uvicorn atlas.api.app:create_app --factory --reload
"""

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus

import httpx
import redis
import redis.asyncio
from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import DataError, OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from atlas import __version__
from atlas.api.body_limit import BodyLimit
from atlas.api.deps import SessionDep, SessionFactoryDep
from atlas.api.errors import ApiError
from atlas.api.guard import Guard
from atlas.api.limits import RateLimiter, ResponseCache
from atlas.api.routes import (
    ask,
    auth,
    briefs,
    digests,
    internal,
    issues,
    jobs,
    notes,
    notifications,
    repos,
    runs,
    search,
    usage,
    users,
    webhooks,
)
from atlas.api.schemas import ErrorResponse
from atlas.api.telemetry import (
    is_a_probe,
    observe_request,
    observe_waiting_work,
    send_to,
    start_tracing,
    trace_queries,
)
from atlas.config import ApiSettings
from atlas.llm.calls import make_chat, make_embeddings
from atlas.logs import configure_logging, current_request_id
from atlas.queue import RedisQueue
from atlas.snapshots import SnapshotStore, make_s3_client
from atlas.timeouts import API_LIMITS, REPLICA_LIMITS, is_worth_retrying

logger = logging.getLogger("atlas.api")

# What browsers should refuse to do with Atlas's responses (lesson 7.10).
SECURITY_HEADERS = {
    # Never guess that a response is a script when its Content-Type says otherwise.
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "frame-ancestors 'none'",
}
# The web interface keeps tokens where a script can read them (lesson 4.10), so only scripts
# from its own files may run, and they may only talk to Atlas. Not for /docs, whose scripts
# come from a CDN.
WEB_POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "connect-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ]
)


class MeasureRequests:
    """Log and count every request once its whole response has been sent (lesson 7.8).

    Written against ASGI itself, not with @app.middleware("http"): there, a response comes
    back as soon as its headers are ready, before a streamed answer has a single word.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500  # what the client gets if the app raises

        async def send_and_note_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_note_status)
        finally:
            seconds = time.perf_counter() - started
            observe_request(scope, status_code, seconds)
            # Path only, never the query string or body: they can hold tokens and passwords.
            logger.info(
                "request finished",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status_code,
                    "duration_ms": round(seconds * 1000, 1),
                },
            )


def error_body(
    code: str, message: str, request: Request, details: object = None
) -> dict[str, object]:
    """Every error from the API has this one shape, so clients handle errors in one place."""
    error: dict[str, object] = {
        "code": code,
        "message": message,
        "request_id": getattr(request.state, "request_id", None),
    }
    if details is not None:
        error["details"] = details
    return {"error": error}


def status_code_name(status_code: int) -> str:
    # 404 -> "not_found": readable, and derived from the standard status phrases.
    return HTTPStatus(status_code).phrase.lower().replace(" ", "_").replace("-", "_")


def create_app(
    settings: ApiSettings | None = None,
    github_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Build the application. Tests pass their own settings and a fake GitHub."""
    settings = settings or ApiSettings()  # type: ignore[call-arg]  # values come from the environment
    configure_logging()

    tracer_provider = None
    if settings.otlp_endpoint:
        tracer_provider = start_tracing(send_to(settings.otlp_endpoint))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Runs once at startup: one engine (and its connection pool) for the whole process.
        # hide_parameters: a failed statement's error would otherwise quote every value in
        # it, and unexpected errors go to the log (lesson 7.11).
        engine = create_async_engine(
            settings.database_url, pool_pre_ping=True, connect_args=API_LIMITS, hide_parameters=True
        )
        # expire_on_commit=False: objects stay readable after commit without a surprise reload,
        # which in async code would be an implicit (and forbidden) database call.
        app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
        # Without a replica, reads that could use one go to the main database (lesson 7.5).
        app.state.replica_session_factory = None
        app.state.replica_paused_until = 0.0
        app.state.replica_answered_at = 0.0
        replica_engine = None
        if settings.replica_database_url:
            replica_engine = create_async_engine(
                settings.replica_database_url,
                pool_pre_ping=True,
                connect_args=REPLICA_LIMITS,
                hide_parameters=True,
            )
            app.state.replica_session_factory = async_sessionmaker(
                replica_engine, expire_on_commit=False
            )
        if tracer_provider is not None:
            trace_queries(engine)
            if replica_engine is not None:
                trace_queries(replica_engine)
        # Connects lazily, on the first send: the API starts even while Redis is down.
        # Short limits: a visitor waits for it, and the scheduler sends what didn't arrive.
        redis_client = redis.Redis.from_url(
            settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5
        )
        app.state.queue = RedisQueue(redis_client)
        # Creating the client makes no network call; nor does signing a download link.
        app.state.snapshots = SnapshotStore(make_s3_client(settings), settings.snapshot_bucket)
        # The asyncio flavour of the same client library: rate limits and the cache are
        # checked on every request, so they mustn't block the event loop (lesson 5.5).
        # Half a second, not the library's five: they are extras, and several per request. A
        # Redis that hung added 15 seconds to a search (lesson 7.15).
        async_redis = redis.asyncio.Redis.from_url(
            settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5
        )
        app.state.limiter = RateLimiter(async_redis)
        # Embeds search queries for semantic and hybrid search (lesson 6.6).
        app.state.embedder = make_embeddings(settings)
        # Writes answers for POST /ask (lesson 6.7). Makes no network call until used.
        app.state.chat = make_chat(settings)
        app.state.cache = ResponseCache(async_redis)
        yield
        # Runs once at shutdown: close pooled connections cleanly (lesson 2.1's graceful stop).
        await engine.dispose()
        if replica_engine is not None:
            await replica_engine.dispose()
        redis_client.close()
        await async_redis.aclose()
        if tracer_provider is not None:
            tracer_provider.shutdown()  # sends the last traces

    app = FastAPI(
        title="Atlas API",
        version=__version__,
        description="Search a codebase and its issues. Part of Zero to Production in FastAPI.",
        lifespan=lifespan,
        telemetry={"exclude": is_a_probe},
    )
    app.state.settings = settings
    app.state.github_transport = github_transport
    # Two guards, because one can fail without the other: embeddings always come from Ollama,
    # answers perhaps from Claude (lesson 7.9).
    app.state.embedding_guard = Guard("embeddings")
    app.state.chat_guard = Guard("chat")

    # Added first, so it's the innermost: its refusal becomes a normal answer, with an id.
    app.add_middleware(BodyLimit)

    @app.middleware("http")
    async def add_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Reuse the caller's id if it sent one, so one request can be traced across services.
        request.state.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        # Not reset afterwards: each request runs in its own copy of the context, and the
        # crash handler, which runs after this middleware has finished, still needs the id.
        current_request_id.set(request.state.request_id)
        # On the trace too: an error report quotes this id, and it finds the trace.
        trace.get_current_span().set_attribute("request_id", request.state.request_id)
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers.update(SECURITY_HEADERS)
        if request.url.path.startswith("/app"):
            response.headers["Content-Security-Policy"] = WEB_POLICY
        return response

    app.add_middleware(MeasureRequests)

    # Added last, so it wraps the others: CORS headers are on every response, errors included.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    )

    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        """Errors routes raise on purpose: their own code and message."""
        body = error_body(error.code, error.message, request)
        return JSONResponse(body, status_code=error.status_code, headers=error.headers)

    # Starlette's class, not FastAPI's subclass: unknown routes (404) and wrong methods (405)
    # are raised by Starlette's router, and FastAPI's class wouldn't catch them (lesson 4.14).
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        """Errors raised by the framework itself: a code derived from the status."""
        body = error_body(status_code_name(error.status_code), str(error.detail), request)
        return JSONResponse(body, status_code=error.status_code, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        details = [
            {"location": list(item["loc"]), "message": item["msg"]} for item in error.errors()
        ]
        body = error_body("validation_error", "The request is not valid", request, details)
        return JSONResponse(body, status_code=422)

    @app.exception_handler(OperationalError)
    async def database_error(request: Request, error: OperationalError) -> JSONResponse:
        """A statement Postgres gave up on: the database is busy, not broken (lesson 7.4)."""
        if not is_worth_retrying(error):
            raise error  # anything else is unexpected, and handled below
        logger.warning("statement stopped by the database", extra={"reason": str(error.orig)})
        body = error_body("database_busy", "The database is busy. Try again shortly.", request)
        return JSONResponse(body, status_code=503, headers={"Retry-After": "1"})

    @app.exception_handler(DataError)
    async def impossible_value(request: Request, error: DataError) -> JSONResponse:
        """A value Postgres can't hold, such as an id with twenty digits (lesson 4.14)."""
        # Only the kind of error: its text can quote what the user wrote (lesson 7.11).
        logger.warning("value refused by the database", extra={"reason": type(error.orig).__name__})
        body = error_body("invalid_value", "A value in the request can't be stored", request)
        return JSONResponse(body, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        # The full traceback goes to the server log; the client gets an id to quote, not internals.
        logger.exception("unhandled error")
        body = error_body("internal_server_error", "Something went wrong on our side", request)
        # This handler runs outside the request_id middleware, so it adds the header itself.
        request_id = getattr(request.state, "request_id", None)
        headers = {"X-Request-ID": request_id} if request_id else None
        return JSONResponse(body, status_code=500, headers=headers)

    @app.get("/health", tags=["operations"])
    async def health() -> dict[str, str]:
        """Liveness: the process is up and answering."""
        return {"status": "ok"}

    @app.get("/ready", tags=["operations"], responses={503: {"model": ErrorResponse}})
    async def ready(session: SessionDep) -> dict[str, str]:
        """Readiness: the process can reach its database, so it can do real work."""
        try:
            await session.execute(text("SELECT 1"))
        except OperationalError:
            # 503, not 500: nothing is broken in this process, it just can't serve yet.
            # Load balancers stop sending traffic on 503 and retry later (lesson 7.14).
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "database_unavailable",
                "The database is unreachable",
            ) from None
        return {"status": "ready"}

    if settings.serve_metrics:

        @app.get("/metrics", include_in_schema=False)
        async def metrics(session_factory: SessionFactoryDep) -> Response:
            """Every metric's current value, in the text format Prometheus reads."""
            await observe_waiting_work(session_factory)
            return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    for module in (
        auth,
        users,
        repos,
        issues,
        notes,
        search,
        jobs,
        webhooks,
        notifications,
        digests,
        ask,
        runs,
        briefs,
        usage,
        internal,
    ):
        app.include_router(module.router)

    if settings.web_dir:
        # The ready-made web interface (web/ in the course repository), served as plain files.
        app.mount("/app", StaticFiles(directory=settings.web_dir, html=True), name="web")

    return app
