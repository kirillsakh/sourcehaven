import logging
import os
import time

import httpx
import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanKind, StatusCode
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from sourcehaven.config import Settings
from sourcehaven.telemetry.logs import REQUEST_LOG_FIELDS
from sourcehaven.telemetry.setup import Telemetry, build_telemetry
from tests.support.app import TEST_TELEMETRY_VARIABLE, ApiClient, ApiClientFactory
from tests.support.streaming import SseEvent
from tests.support.telemetry import CapturedTelemetry
from tests.support.visitors import ReadyVisitorFactory, Visitor, VisitorFactory

pytestmark = pytest.mark.integration

CONVERSATION_ROUTE: str = "/api/conversations/{conversation_id}"
ANSWER_DEADLINE_SECONDS: float = 2.0


def _enabled_test_settings() -> Settings:
    return Settings(
        environment="test",
        embedding_provider="hash",
        generation_provider="fake",
        telemetry_enabled=True,
    )


def _request_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage() == "request"]


def _request_fields(record: logging.LogRecord) -> dict[str, object]:
    return {field: getattr(record, field) for field in REQUEST_LOG_FIELDS}


async def test_request_span_uses_the_route_template_and_returns_the_request_id(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor: Visitor = await make_visitor(telemetry=captured_telemetry.telemetry)
    conversation_id: str = await visitor.start_conversation()

    response: httpx.Response = await visitor.client.get(f"/api/conversations/{conversation_id}")

    span: ReadableSpan = captured_telemetry.one(f"GET {CONVERSATION_ROUTE}")
    assert span.attributes is not None
    assert span.attributes["http.route"] == CONVERSATION_ROUTE
    assert span.context is not None
    assert response.headers["x-request-id"] == format(span.context.trace_id, "032x")


async def test_unmatched_routes_still_get_a_request_id_and_a_log_line(
    make_api_client: ApiClientFactory,
    captured_telemetry: CapturedTelemetry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    async with make_api_client(telemetry=captured_telemetry.telemetry) as client:
        response: httpx.Response = await client.get("/api/no-such-route")

    assert response.status_code == 404
    assert len(response.headers["x-request-id"]) == 32
    (record,) = _request_records(caplog)
    fields: dict[str, object] = _request_fields(record)
    assert (fields["route"], fields["status"]) == ("unmatched", 404)


async def test_health_checks_are_neither_traced_nor_logged(
    make_api_client: ApiClientFactory,
    captured_telemetry: CapturedTelemetry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    async with make_api_client(telemetry=captured_telemetry.telemetry) as client:
        response: httpx.Response = await client.get("/api/health/live")

    assert response.status_code == 200
    assert "x-request-id" not in response.headers
    assert not captured_telemetry.spans.get_finished_spans()
    assert not _request_records(caplog)


async def test_each_request_logs_one_line_with_route_status_and_duration(
    make_visitor: VisitorFactory,
    captured_telemetry: CapturedTelemetry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    visitor: Visitor = await make_visitor(telemetry=captured_telemetry.telemetry)
    conversation_id: str = await visitor.start_conversation()
    caplog.set_level(logging.INFO)

    response: httpx.Response = await visitor.client.get(f"/api/conversations/{conversation_id}")

    assert response.status_code == 200
    (record,) = _request_records(caplog)
    fields: dict[str, object] = _request_fields(record)
    duration_ms: object = fields.pop("duration_ms")
    assert fields == {"method": "GET", "route": CONVERSATION_ROUTE, "status": 200}
    assert isinstance(duration_ms, float) and duration_ms > 0


async def test_disabled_telemetry_sends_no_request_id(api_client: ApiClient) -> None:
    if os.environ.get(TEST_TELEMETRY_VARIABLE) == "on":
        pytest.skip("this test is about the telemetry-off path")

    response: httpx.Response = await api_client.get("/api/no-such-route")

    assert response.status_code == 404
    assert "x-request-id" not in response.headers
    assert not getattr(api_client.app, "_is_instrumented_by_opentelemetry", False)


async def test_unreachable_collector_does_not_delay_the_answer(
    ready_visitor: ReadyVisitorFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    # build_telemetry sets this variable; setting it here lets monkeypatch undo it afterwards.
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "http")
    telemetry: Telemetry = build_telemetry(_enabled_test_settings(), "sourcehaven-api")
    try:
        visitor, (document,) = await ready_visitor("facts_small_en.pdf", telemetry=telemetry)

        started: float = time.perf_counter()
        events: list[SseEvent] = await visitor.ask("When was the bridge completed?", [document])
        elapsed: float = time.perf_counter() - started
    finally:
        telemetry.shutdown()

    assert events[-1].name == "done"
    assert elapsed < ANSWER_DEADLINE_SECONDS


async def test_statements_are_traced_inside_the_request_without_parameters(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor, (document,) = await ready_visitor(
        "facts_small_en.pdf", telemetry=captured_telemetry.telemetry
    )
    question: str = "When was the bridge completed?"
    captured_telemetry.spans.clear()

    await visitor.ask(question, [document])

    spans: dict[int, ReadableSpan] = {
        span.context.span_id: span
        for span in captured_telemetry.spans.get_finished_spans()
        if span.context is not None
    }
    inserts: list[ReadableSpan] = [
        span for span in spans.values() if span.name == "INSERT" and _query_text(span)
    ]
    turn_insert: ReadableSpan = next(
        span for span in inserts if "INSERT INTO turns" in _query_text(span)
    )
    assert turn_insert.attributes is not None
    assert turn_insert.attributes["db.system.name"] == "postgresql"
    assert turn_insert.attributes["db.operation.name"] == "INSERT"
    assert turn_insert.kind == SpanKind.CLIENT
    assert (
        _ancestry(spans, turn_insert)[-1].name == "POST /api/conversations/{conversation_id}/turns"
    )
    for span in spans.values():
        assert question not in str(dict(span.attributes or {}))


async def test_a_failing_statement_ends_its_span_with_the_error_type(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor: Visitor = await make_visitor(telemetry=captured_telemetry.telemetry)
    captured_telemetry.spans.clear()

    with (
        captured_telemetry.telemetry.tracer.start_as_current_span("request"),
        pytest.raises(DBAPIError),
    ):
        async with visitor.container.engine.connect() as connection:
            await connection.execute(text("SELECT 1 FROM no_such_table"))

    span: ReadableSpan = captured_telemetry.one("SELECT")
    assert span.status.status_code == StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes["error.type"] == "UndefinedTable"
    assert span.attributes["db.query.text"] == "SELECT 1 FROM no_such_table"


async def test_statements_outside_a_trace_get_no_span(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor: Visitor = await make_visitor(telemetry=captured_telemetry.telemetry)
    captured_telemetry.spans.clear()

    async with visitor.container.engine.connect() as connection:
        await connection.execute(text("SELECT 1"))

    assert not captured_telemetry.spans.get_finished_spans()


def _query_text(span: ReadableSpan) -> str:
    return str((span.attributes or {}).get("db.query.text", ""))


def _ancestry(spans: dict[int, ReadableSpan], span: ReadableSpan) -> list[ReadableSpan]:
    """The span's ancestors from its parent up to the root, as far as they were recorded."""
    chain: list[ReadableSpan] = []
    current: ReadableSpan = span
    while current.parent is not None and current.parent.span_id in spans:
        current = spans[current.parent.span_id]
        chain.append(current)
    return chain
