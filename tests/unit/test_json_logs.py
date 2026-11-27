import io
import json
import logging
import sys
import threading
from collections.abc import Callable, Iterator
from types import TracebackType

import pytest

from sourcehaven.telemetry.logs import JsonFormatter, configure_logging
from tests.support.telemetry import CapturedTelemetry


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    root: logging.Logger = logging.getLogger()
    handlers: list[logging.Handler] = list(root.handlers)
    level: int = root.level
    watched: dict[str, int] = {
        name: logging.getLogger(name).level for name in ("httpx", "httpx2", "httpcore")
    }
    excepthook: Callable[[type[BaseException], BaseException, TracebackType | None], object] = (
        sys.excepthook
    )
    thread_excepthook: Callable[[threading.ExceptHookArgs], object] = threading.excepthook
    yield
    sys.excepthook = excepthook
    threading.excepthook = thread_excepthook
    root.handlers[:] = handlers
    root.setLevel(level)
    for name, previous in watched.items():
        logging.getLogger(name).setLevel(previous)


def _format(
    level: int,
    message: str,
    *args: object,
    exc_info: logging._SysExcInfoType | None = None,
    extra: dict[str, object] | None = None,
) -> str:
    formatter: JsonFormatter = JsonFormatter(service="sourcehaven-api", environment="test")
    record: logging.LogRecord = logging.getLogger("sourcehaven.test").makeRecord(
        "sourcehaven.test", level, __file__, 1, message, args, exc_info, extra=extra
    )
    return formatter.format(record)


def test_line_has_the_fixed_fields() -> None:
    line: dict[str, object] = json.loads(_format(logging.INFO, "turn %s started", "t1"))
    assert line.keys() >= {"timestamp", "level", "logger", "message", "service", "environment"}
    assert line["message"] == "turn t1 started" and "trace_id" not in line
    assert line["level"] == "INFO" and line["service"] == "sourcehaven-api"
    assert line["environment"] == "test" and line["logger"] == "sourcehaven.test"


def test_timestamp_is_utc_iso_with_milliseconds() -> None:
    line: dict[str, object] = json.loads(_format(logging.INFO, "x"))
    timestamp: object = line["timestamp"]
    assert isinstance(timestamp, str)
    assert len(timestamp) == len("2026-11-27T10:00:00.000Z") and timestamp.endswith("Z")
    assert timestamp[10] == "T" and timestamp[19] == "."


def test_line_inside_a_span_carries_its_ids(captured_telemetry: CapturedTelemetry) -> None:
    with captured_telemetry.telemetry.tracer.start_as_current_span("s") as span:
        line: dict[str, object] = json.loads(_format(logging.INFO, "x"))
    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert line["span_id"] == format(span.get_span_context().span_id, "016x")


def test_exception_message_is_never_logged() -> None:
    try:
        raise ValueError("SECRET-PASSAGE-TEXT")
    except ValueError:
        text: str = _format(logging.WARNING, "failed", exc_info=sys.exc_info())
    assert "SECRET-PASSAGE-TEXT" not in text and json.loads(text)["error_type"] == "ValueError"


def test_chained_exception_messages_are_never_logged() -> None:
    try:
        try:
            raise KeyError("SECRET-CAUSE-TEXT")
        except KeyError as cause:
            raise RuntimeError("SECRET-OUTER-TEXT") from cause
    except RuntimeError:
        text: str = _format(logging.ERROR, "failed", exc_info=sys.exc_info())
    line: dict[str, object] = json.loads(text)
    assert "SECRET-CAUSE-TEXT" not in text and "SECRET-OUTER-TEXT" not in text
    assert line["error_type"] == "RuntimeError"
    stack: object = line["stack"]
    assert isinstance(stack, str) and "test_chained_exception_messages" in stack


def test_only_request_fields_pass_through_extra() -> None:
    line: dict[str, object] = json.loads(
        _format(logging.INFO, "request", extra={"route": "/r", "status": 200, "question": "q"})
    )
    assert line["route"] == "/r" and line["status"] == 200 and "question" not in line


def test_configure_logging_is_idempotent() -> None:
    configure_logging(service="sourcehaven-api", environment="test", stream=io.StringIO())
    configure_logging(service="sourcehaven-api", environment="test", stream=io.StringIO())
    assert len(logging.getLogger().handlers) == 1


def test_configure_logging_writes_json_and_quiets_http_clients() -> None:
    stream: io.StringIO = io.StringIO()
    configure_logging(service="sourcehaven-worker", environment="test", stream=stream)
    logging.getLogger("sourcehaven.worker").info("claimed %d", 3)
    logging.getLogger("sourcehaven.worker").debug("hidden")
    line: dict[str, object] = json.loads(stream.getvalue())
    assert line["message"] == "claimed 3" and line["service"] == "sourcehaven-worker"
    assert logging.getLogger().level == logging.INFO
    for name in ("httpx", "httpx2", "httpcore"):
        assert logging.getLogger(name).level == logging.WARNING


def test_unformattable_record_is_reported_without_its_message_or_arguments(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream: io.StringIO = io.StringIO()
    configure_logging(service="sourcehaven-worker", environment="test", stream=stream)
    logging.getLogger("sourcehaven.worker").info("SECRET-FORMAT-TEXT %d", "SECRET-ARGUMENT-TEXT")
    stderr: str = capsys.readouterr().err
    written: str = stream.getvalue() + stderr
    assert "SECRET-FORMAT-TEXT" not in written and "SECRET-ARGUMENT-TEXT" not in written
    assert stderr == ""
    line: dict[str, object] = json.loads(stream.getvalue())
    assert line["message"] == "log record could not be formatted" and line["level"] == "ERROR"
    assert line["error_type"] == "TypeError" and line["logger"] == "sourcehaven.worker"
    assert line["service"] == "sourcehaven-worker" and line["environment"] == "test"


def test_uncaught_exception_is_logged_without_its_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream: io.StringIO = io.StringIO()
    configure_logging(service="sourcehaven-api", environment="test", stream=stream)
    try:
        raise ValueError("SECRET-CRASH-TEXT")
    except ValueError as error:
        sys.excepthook(ValueError, error, error.__traceback__)
    assert "SECRET-CRASH-TEXT" not in stream.getvalue() + capsys.readouterr().err
    line: dict[str, object] = json.loads(stream.getvalue())
    assert line["message"] == "uncaught exception" and line["level"] == "ERROR"
    assert line["error_type"] == "ValueError"
    stack: object = line["stack"]
    assert isinstance(stack, str) and "test_uncaught_exception_is_logged" in stack


def _crash_thread() -> None:
    raise RuntimeError("SECRET-THREAD-TEXT")


def test_uncaught_thread_exception_is_logged_without_its_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream: io.StringIO = io.StringIO()
    configure_logging(service="sourcehaven-worker", environment="test", stream=stream)
    thread: threading.Thread = threading.Thread(target=_crash_thread)
    thread.start()
    thread.join()
    assert "SECRET-THREAD-TEXT" not in stream.getvalue() + capsys.readouterr().err
    line: dict[str, object] = json.loads(stream.getvalue())
    assert line["message"] == "uncaught exception" and line["error_type"] == "RuntimeError"
    stack: object = line["stack"]
    assert isinstance(stack, str) and "_crash_thread" in stack
