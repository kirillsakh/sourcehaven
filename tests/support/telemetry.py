from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from opentelemetry.sdk.metrics.export import DataPointT, InMemoryMetricReader, MetricsData
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from sourcehaven.config import Settings
from sourcehaven.telemetry.setup import ServiceName, Telemetry, build_telemetry


@dataclass(frozen=True)
class CapturedTelemetry:
    """Enabled telemetry whose spans and metrics are kept in memory for assertions."""

    telemetry: Telemetry
    spans: InMemorySpanExporter
    metrics: InMemoryMetricReader

    def finished(self, name: str) -> list[ReadableSpan]:
        return [span for span in self.spans.get_finished_spans() if span.name == name]

    def one(self, name: str) -> ReadableSpan:
        matches: list[ReadableSpan] = self.finished(name)
        assert len(matches) == 1, f"expected one {name!r} span, found {len(matches)}"
        return matches[0]

    def points(self, metric: str) -> list[DataPointT]:
        """Return every data point of the named metric, across all resources and scopes."""
        data: MetricsData | None = self.metrics.get_metrics_data()
        if data is None:
            return []
        return [
            point
            for resource_metrics in data.resource_metrics
            for scope_metrics in resource_metrics.scope_metrics
            for recorded in scope_metrics.metrics
            if recorded.name == metric
            for point in recorded.data.data_points
        ]


def capture_telemetry(service: ServiceName = "sourcehaven-api") -> CapturedTelemetry:
    """Build enabled telemetry that exports each span synchronously into memory."""
    spans: InMemorySpanExporter = InMemorySpanExporter()
    metrics: InMemoryMetricReader = InMemoryMetricReader()
    settings: Settings = Settings(
        environment="test",
        embedding_provider="hash",
        generation_provider="fake",
        telemetry_enabled=True,
    )
    telemetry: Telemetry = build_telemetry(
        settings, service, span_exporter=spans, metric_reader=metrics, synchronous_export=True
    )
    return CapturedTelemetry(telemetry=telemetry, spans=spans, metrics=metrics)


@pytest.fixture
def captured_telemetry(monkeypatch: pytest.MonkeyPatch) -> Iterator[CapturedTelemetry]:
    # build_telemetry sets this variable; setting it here lets monkeypatch undo it afterwards.
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "http")
    captured: CapturedTelemetry = capture_telemetry()
    yield captured
    captured.telemetry.shutdown()
