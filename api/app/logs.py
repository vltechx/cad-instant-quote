"""Structured JSON logs that always carry the correlation ID.

One JSON object per line, so CloudWatch Logs Insights can filter on fields
(e.g. `filter correlation_id = "abc"`). Never log file contents.

Node analogy: `correlation_id_var` is like AsyncLocalStorage: set once per request (or per queue
message), and every log call made while handling it picks the value up without passing it around.
"""

import json
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

CORRELATION_HEADER = "X-Correlation-ID"
correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="-")

_VALID_CORRELATION_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Extra fields copied from `log.info(..., extra={...})` into the JSON line.
CONTEXT_FIELDS = (
    "tenant_id",
    "file_id",
    "quote_id",
    "status",
    "sha256",
    "dfm_version",
    "analysis_cache",
    "attempt",
    "duration_ms",
    "queue",
    "event",
)


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def accept_correlation_id(value: str | None) -> str:
    """Keep a caller's correlation ID if it looks safe to log, otherwise make a new one."""
    if value and _VALID_CORRELATION_ID.match(value):
        return value
    return new_correlation_id()


@contextmanager
def correlation_context(correlation_id: str) -> Iterator[None]:
    """Workers wrap each message in this, so their logs carry the original request's ID."""
    token = correlation_id_var.set(correlation_id)
    try:
        yield
    finally:
        correlation_id_var.reset(token)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "correlation_id": correlation_id_var.get(),
        }
        for field in CONTEXT_FIELDS:
            if hasattr(record, field):
                entry[field] = getattr(record, field)
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    """Send our loggers' output as JSON lines. Safe to call more than once.

    On Lambda the runtime already attached a handler to the root logger; we only swap its format.
    """
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for handler in root.handlers:
        handler.setFormatter(JsonFormatter())
    logging.getLogger("app").setLevel(level)
