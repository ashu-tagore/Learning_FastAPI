"""Logs as JSON lines, each carrying the id of the request it belongs to (lesson 4.15).

One JSON object per line lets log tools filter by field ("all lines for request X",
"requests slower than 500 ms") instead of searching free text.
"""

import json
import logging
import re
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace

# Set by the API's middleware for each request. A ContextVar is per request even when many
# requests run at once on one event loop, so code deep inside a request never has to pass
# the id along: every log line made while handling it picks the id up automatically.
current_request_id: ContextVar[str | None] = ContextVar("current_request_id", default=None)

# Attributes every log record has; anything else on a record came from extra={...}.
_STANDARD_ATTRIBUTES = set(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "color_message",  # Uvicorn's copy of its message for terminals
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extras = {k: v for k, v in vars(record).items() if k not in _STANDARD_ATTRIBUTES}
        line.update(extras)
        if record.exc_info:
            # Postgres explains a violated constraint by quoting the row (lesson 7.11).
            trace_text = self.formatException(record.exc_info)
            line["exception"] = re.sub(r"(?m)^DETAIL:.*$", "DETAIL: (hidden)", trace_text)
        return json.dumps(line, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Send Atlas's logs to stderr as JSON lines. Safe to call more than once."""
    logger = logging.getLogger("atlas")
    logger.setLevel(level)
    is_configured = any(isinstance(h.formatter, JsonFormatter) for h in logger.handlers)
    if is_configured:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    # Uvicorn's own lines too (startup, crashes), so every line of the log is JSON (7.8).
    logging.getLogger("uvicorn").handlers = [handler]
    # A record factory reaches every logger, including child loggers like "atlas.api"
    # and any handler (pytest's included), which a filter on one logger wouldn't.
    previous_factory = logging.getLogRecordFactory()

    def record_with_request_id(*args: Any, **kwargs: Any) -> logging.LogRecord:
        # Runs when the record is made, while the request's context is still current.
        record = previous_factory(*args, **kwargs)
        record.request_id = current_request_id.get()
        span = trace.get_current_span().get_span_context()
        if span.is_valid:  # not when tracing is off, or outside a request
            record.trace_id = trace.format_trace_id(span.trace_id)
        return record

    logging.setLogRecordFactory(record_with_request_id)
