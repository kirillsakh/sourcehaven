import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer, get_current_span
from sqlalchemy import event
from sqlalchemy.engine import Connection, ExceptionContext
from sqlalchemy.engine.interfaces import DBAPICursor, ExecutionContext
from sqlalchemy.ext.asyncio import AsyncEngine

_SPAN_KEY: Final[str] = "sourcehaven.db_span"
_FIRST_KEYWORD: Final[re.Pattern[str]] = re.compile(r"[\s(]*(\w+)")
_UNKNOWN_OPERATION: Final[str] = "SQL"


def _operation(statement: str) -> str:
    match: re.Match[str] | None = _FIRST_KEYWORD.match(statement)
    return match.group(1).upper() if match else _UNKNOWN_OPERATION


def instrument_engine(engine: AsyncEngine, tracer: Tracer) -> None:
    """Create one CLIENT span per statement executed inside a trace, as a child of the current span.

    Statements outside any trace, such as health probes, worker polling and startup checks,
    get no span: each would become a one-span trace of its own.

    SQLAlchemy 2.1 is outside the range the OpenTelemetry SQLAlchemy instrumentation supports,
    so the cursor events are used directly. The span carries the driver-level statement, which
    holds placeholders instead of values. The bound parameters carry visitor content and are
    never read.

    Args:
        engine: The engine to instrument; instrument it once.
        tracer: Tracer that creates the statement spans.
    """

    def end_span(conn: Connection | None, *, error: BaseException | None = None) -> None:
        if conn is None:
            return
        span: Span | None = conn.info.pop(_SPAN_KEY, None)
        if span is None:
            return
        if error is not None:
            span.set_attribute("error.type", type(error).__name__)
            span.set_status(Status(StatusCode.ERROR))
        span.end()

    def before_cursor_execute(
        conn: Connection,
        cursor: DBAPICursor,
        statement: str,
        parameters: Mapping[str, Any] | Sequence[Any] | None,
        context: ExecutionContext | None,
        executemany: bool,
    ) -> None:
        end_span(conn)
        if not get_current_span().get_span_context().is_valid:
            return
        operation: str = _operation(statement)
        conn.info[_SPAN_KEY] = tracer.start_span(
            operation,
            kind=SpanKind.CLIENT,
            attributes={
                "db.system.name": "postgresql",
                "db.operation.name": operation,
                "db.query.text": statement,
            },
        )

    def after_cursor_execute(
        conn: Connection,
        cursor: DBAPICursor,
        statement: str,
        parameters: Mapping[str, Any] | Sequence[Any] | None,
        context: ExecutionContext | None,
        executemany: bool,
    ) -> None:
        end_span(conn)

    def handle_error(exception_context: ExceptionContext) -> None:
        end_span(exception_context.connection, error=exception_context.original_exception)

    event.listen(engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    event.listen(engine.sync_engine, "after_cursor_execute", after_cursor_execute)
    event.listen(engine.sync_engine, "handle_error", handle_error)
