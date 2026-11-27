from collections.abc import Sequence

import pytest
from opentelemetry.sdk.metrics.export import DataPointT, HistogramDataPoint
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link, SpanContext, SpanKind, TraceFlags
from opentelemetry.trace.status import Status, StatusCode

from sourcehaven.telemetry.redaction import RedactingSpanExporter, redact_span
from tests.support.telemetry import CapturedTelemetry

FORBIDDEN: dict[str, str] = {
    "client.address": "203.0.113.77",
    "user_agent.original": "Agent/1",
    "url.full": "https://x/?q=1",
    "url.path": "/api/conversations/abc",
    "url.query": "q=secret",
    "http.target": "/p?q=1",
    "http.url": "https://x/p?q=1",
    "net.peer.ip": "203.0.113.77",
    "question": "secret",
}


class RecordingExporter(SpanExporter):
    def __init__(self) -> None:
        self.exported: list[ReadableSpan] = []
        self.shutdown_calls: int = 0
        self.flush_timeouts: list[int] = []

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.exported.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self.shutdown_calls += 1

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        self.flush_timeouts.append(timeout_millis)
        return True


def test_forbidden_attributes_are_removed(captured_telemetry: CapturedTelemetry) -> None:
    with captured_telemetry.telemetry.tracer.start_as_current_span(
        "r", attributes={**FORBIDDEN, "http.route": "/api/x/{id}", "sourcehaven.turn.id": "t"}
    ):
        pass
    assert dict(captured_telemetry.one("r").attributes or {}) == {
        "http.route": "/api/x/{id}",
        "sourcehaven.turn.id": "t",
    }


def test_exception_keeps_only_its_type(captured_telemetry: CapturedTelemetry) -> None:
    with pytest.raises(ValueError), captured_telemetry.telemetry.tracer.start_as_current_span("e"):
        raise ValueError("quote from the document")
    span: ReadableSpan = captured_telemetry.one("e")
    assert [dict(e.attributes or {}) for e in span.events] == [{"exception.type": "ValueError"}]
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description is None
    assert "quote from the document" not in repr(span.to_json())


def test_every_event_and_link_is_filtered_by_the_allowlist() -> None:
    context: SpanContext = SpanContext(1, 2, False, TraceFlags(1))
    span: ReadableSpan = ReadableSpan(
        name="s",
        context=context,
        kind=SpanKind.SERVER,
        attributes={"http.route": "/r", "url.path": "/secret"},
        events=[
            Event("custom", {"sourcehaven.stage": "parse", "question": "secret"}, 5),
            Event("exception", {"exception.type": "E", "exception.message": "quote"}, 6),
        ],
        links=[Link(context, {"sourcehaven.job.id": "j", "filename": "a.pdf"})],
        status=Status(StatusCode.ERROR, "E: quote"),
        start_time=1,
        end_time=9,
    )
    redacted: ReadableSpan = redact_span(span)
    assert [(e.name, dict(e.attributes or {}), e.timestamp) for e in redacted.events] == [
        ("custom", {"sourcehaven.stage": "parse"}, 5),
        ("exception", {"exception.type": "E"}, 6),
    ]
    assert [dict(link.attributes or {}) for link in redacted.links] == [{"sourcehaven.job.id": "j"}]
    assert redacted.status.status_code is StatusCode.ERROR
    assert redacted.status.description is None
    assert (redacted.name, redacted.context, redacted.kind) == ("s", context, SpanKind.SERVER)
    assert (redacted.start_time, redacted.end_time) == (1, 9)
    assert redacted.resource is span.resource


def test_exporter_redacts_then_delegates() -> None:
    inner: RecordingExporter = RecordingExporter()
    exporter: RedactingSpanExporter = RedactingSpanExporter(inner)
    span: ReadableSpan = ReadableSpan(name="s", attributes={"client.address": "203.0.113.77"})
    assert exporter.export([span]) is SpanExportResult.SUCCESS
    assert [dict(s.attributes or {}) for s in inner.exported] == [{}]
    assert exporter.force_flush(7) is True
    exporter.shutdown()
    assert inner.flush_timeouts == [7]
    assert inner.shutdown_calls == 1


def test_server_metric_keeps_only_route_method_and_status(
    captured_telemetry: CapturedTelemetry,
) -> None:
    histogram = captured_telemetry.telemetry.meter.create_histogram(
        "http.server.request.duration", unit="s"
    )
    histogram.record(
        0.1,
        {
            "http.route": "/r",
            "http.request.method": "GET",
            "http.response.status_code": 200,
            "client.address": "203.0.113.77",
            "url.scheme": "https",
        },
    )
    assert set(captured_telemetry.points("http.server.request.duration")[0].attributes or {}) == {
        "http.route",
        "http.request.method",
        "http.response.status_code",
    }


def test_client_metric_keeps_only_method_status_and_server(
    captured_telemetry: CapturedTelemetry,
) -> None:
    histogram = captured_telemetry.telemetry.meter.create_histogram(
        "http.client.request.duration", unit="s"
    )
    histogram.record(
        0.1,
        {
            "http.request.method": "POST",
            "http.response.status_code": 200,
            "server.address": "tei",
            "server.port": 80,
            "url.full": "http://tei/embed",
        },
    )
    point: DataPointT = captured_telemetry.points("http.client.request.duration")[0]
    assert isinstance(point, HistogramDataPoint)
    assert set(point.attributes or {}) == {
        "http.request.method",
        "http.response.status_code",
        "server.address",
    }
    assert point.explicit_bounds[0] == 0.005
