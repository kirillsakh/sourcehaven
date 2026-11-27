import contextlib
import json
import logging
import sys
import threading
import traceback
from datetime import UTC, datetime
from types import TracebackType
from typing import Final, TextIO

from opentelemetry import trace
from opentelemetry.trace import SpanContext

from sourcehaven.telemetry.setup import ServiceName

REQUEST_LOG_FIELDS: Final[tuple[str, ...]] = ("method", "route", "status", "duration_ms")
QUIET_HTTP_LOGGERS: Final[tuple[str, ...]] = ("httpx", "httpx2", "httpcore")
UNFORMATTABLE_RECORD_MESSAGE: Final[str] = "log record could not be formatted"
UNCAUGHT_EXCEPTION_LOGGER: Final[str] = "sourcehaven"
UNCAUGHT_EXCEPTION_MESSAGE: Final[str] = "uncaught exception"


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
        line: dict[str, object] = self._fixed_fields(
            record, level=record.levelname, message=record.getMessage()
        )
        for field in REQUEST_LOG_FIELDS:
            if hasattr(record, field):
                line[field] = getattr(record, field)
        if record.exc_info is not None and record.exc_info[0] is not None:
            exc_type: type[BaseException] = record.exc_info[0]
            exc_traceback: TracebackType | None = record.exc_info[2]
            line["error_type"] = exc_type.__name__
            line["stack"] = _frames(exc_traceback)
        return json.dumps(line, default=str)

    def format_failure(self, record: logging.LogRecord, error: BaseException | None) -> str:
        """Format the fixed line that replaces a record which could not be formatted.

        Nothing from the record's message, arguments or `extra=` fields is included.

        Args:
            record: The record whose formatting failed.
            error: The exception raised while formatting it, if known.
        """
        line: dict[str, object] = self._fixed_fields(
            record, level="ERROR", message=UNFORMATTABLE_RECORD_MESSAGE
        )
        if error is not None:
            line["error_type"] = type(error).__name__
        return json.dumps(line)

    def _fixed_fields(
        self, record: logging.LogRecord, *, level: str, message: str
    ) -> dict[str, object]:
        timestamp: str = datetime.fromtimestamp(record.created, UTC).isoformat(
            timespec="milliseconds"
        )
        line: dict[str, object] = {
            "timestamp": timestamp.removesuffix("+00:00") + "Z",
            "level": level,
            "logger": record.name,
            "message": message,
            "service": self._service,
            "environment": self._environment,
        }
        span_context: SpanContext = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            line["trace_id"] = format(span_context.trace_id, "032x")
            line["span_id"] = format(span_context.span_id, "016x")
        return line


class JsonStreamHandler(logging.StreamHandler[TextIO]):
    """Write JSON lines to a stream, reporting a record that cannot be formatted as one fixed line.

    The standard `handleError` prints such a record's message and arguments, with a traceback, to
    stderr outside the JSON format; both may quote document or question text.
    """

    def __init__(self, stream: TextIO, formatter: JsonFormatter) -> None:
        super().__init__(stream)
        self.setFormatter(formatter)
        self._json_formatter: JsonFormatter = formatter

    def handleError(self, record: logging.LogRecord) -> None:
        error: BaseException | None = sys.exception()
        # A stream that cannot be written to leaves nowhere to report the failure.
        with contextlib.suppress(Exception):
            self.stream.write(self._json_formatter.format_failure(record, error) + self.terminator)
            self.flush()


def _frames(exc_traceback: TracebackType | None) -> str:
    # Source lines are left out: a literal in the failing statement can hold the same text as
    # the exception message.
    return "\n".join(
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(exc_traceback)
    )


def _log_uncaught(
    exc_type: type[BaseException],
    exc_value: BaseException | None,
    exc_traceback: TracebackType | None,
) -> None:
    logger: logging.Logger = logging.getLogger(UNCAUGHT_EXCEPTION_LOGGER)
    if exc_value is None:
        logger.error(UNCAUGHT_EXCEPTION_MESSAGE)
        return
    logger.error(UNCAUGHT_EXCEPTION_MESSAGE, exc_info=(exc_type, exc_value, exc_traceback))


def _log_uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    # Matches the default hook, which ignores a thread that ends with SystemExit.
    if issubclass(args.exc_type, SystemExit):
        return
    _log_uncaught(args.exc_type, args.exc_value, args.exc_traceback)


def configure_logging(
    *, service: ServiceName, environment: str, stream: TextIO | None = None
) -> None:
    """Send the root logger's records to one JSON handler, uncaught exceptions included.

    Calling it again replaces the handler, so the root logger never holds two. It also replaces
    `sys.excepthook` and `threading.excepthook`, whose defaults print the exception message to
    stderr, with hooks that log the exception's class name and frames through that handler.
    """
    handler: JsonStreamHandler = JsonStreamHandler(
        stream if stream is not None else sys.stdout,
        JsonFormatter(service=service, environment=environment),
    )
    root: logging.Logger = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for name in QUIET_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_uncaught_in_thread
