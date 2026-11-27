import json
import logging
import sys
import traceback
from datetime import UTC, datetime
from types import TracebackType
from typing import Final, TextIO

from opentelemetry import trace
from opentelemetry.trace import SpanContext

from sourcehaven.telemetry.setup import ServiceName

REQUEST_LOG_FIELDS: Final[tuple[str, ...]] = ("method", "route", "status", "duration_ms")
QUIET_HTTP_LOGGERS: Final[tuple[str, ...]] = ("httpx", "httpx2", "httpcore")


class JsonFormatter(logging.Formatter):
    """Format each record as one line of JSON.

    Only the fixed fields, the current trace ids, and the `REQUEST_LOG_FIELDS` keys set through
    `extra=` are emitted. Exceptions are reduced to their class name and traceback frames, so an
    exception message (which may quote document or question text) never reaches the log.
    """

    def __init__(self, *, service: ServiceName, environment: str) -> None:
        super().__init__()
        self._service: ServiceName = service
        self._environment: str = environment

    def format(self, record: logging.LogRecord) -> str:
        timestamp: str = datetime.fromtimestamp(record.created, UTC).isoformat(
            timespec="milliseconds"
        )
        line: dict[str, object] = {
            "timestamp": timestamp.removesuffix("+00:00") + "Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service": self._service,
            "environment": self._environment,
        }
        span_context: SpanContext = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            line["trace_id"] = format(span_context.trace_id, "032x")
            line["span_id"] = format(span_context.span_id, "016x")
        for field in REQUEST_LOG_FIELDS:
            if hasattr(record, field):
                line[field] = getattr(record, field)
        if record.exc_info is not None and record.exc_info[0] is not None:
            exc_type, _, exc_traceback = record.exc_info
            line["error_type"] = exc_type.__name__
            line["stack"] = _frames(exc_traceback)
        return json.dumps(line, default=str)


def _frames(exc_traceback: TracebackType | None) -> str:
    # Source lines are left out: a literal in the failing statement can hold the same text as
    # the exception message.
    return "\n".join(
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(exc_traceback)
    )


def configure_logging(
    *, service: ServiceName, environment: str, stream: TextIO | None = None
) -> None:
    """Send the root logger's records to one JSON handler.

    Calling it again replaces the handler, so the root logger never holds two.
    """
    handler: logging.StreamHandler[TextIO] = logging.StreamHandler(
        stream if stream is not None else sys.stdout
    )
    handler.setFormatter(JsonFormatter(service=service, environment=environment))
    root: logging.Logger = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for name in QUIET_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
