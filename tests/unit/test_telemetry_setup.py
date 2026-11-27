import importlib.metadata
import os
import time
from collections.abc import Iterator, Mapping
from typing import NoReturn

import pytest
from opentelemetry.sdk.metrics.export import DataPointT, HistogramDataPoint, MetricsData

from sourcehaven.config import Settings
from sourcehaven.telemetry import setup
from sourcehaven.telemetry.instruments import SECONDS_BUCKETS, Instruments
from sourcehaven.telemetry.setup import SHUTDOWN_TIMEOUT_SECONDS, Telemetry, build_telemetry
from tests.support.telemetry import CapturedTelemetry

SEMCONV_OPT_IN: str = "OTEL_SEMCONV_STABILITY_OPT_IN"

EXPECTED_NAMES: set[str] = {
    "sourcehaven.answer.time_to_first_token",
    "sourcehaven.answer.duration",
    "sourcehaven.answers",
    "sourcehaven.llm.tokens",
    "sourcehaven.retrieval.duration",
    "sourcehaven.quotes.selection",
    "sourcehaven.embedding.duration",
    "sourcehaven.embedding.errors",
    "sourcehaven.ingestion.jobs",
    "sourcehaven.ingestion.stage.duration",
    "sourcehaven.streams.active",
}


@pytest.fixture(autouse=True)
def restore_semconv_opt_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Undo the opt-in that `build_telemetry` sets in the process environment."""
    monkeypatch.setenv(SEMCONV_OPT_IN, "restore")
    monkeypatch.delenv(SEMCONV_OPT_IN)
    yield


def _enabled_settings() -> Settings:
    return Settings(
        environment="test",
        embedding_provider="hash",
        generation_provider="fake",
        telemetry_enabled=True,
    )


def _exported_metric_names(captured: CapturedTelemetry) -> set[str]:
    data: MetricsData | None = captured.metrics.get_metrics_data()
    assert data is not None
    return {
        metric.name
        for resource_metrics in data.resource_metrics
        for scope_metrics in resource_metrics.scope_metrics
        for metric in scope_metrics.metrics
    }


def _explode(*args: object, **kwargs: object) -> NoReturn:
    raise AssertionError("an exporter was built although telemetry is disabled")


def test_disabled_settings_build_no_exporter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup, "OTLPSpanExporter", _explode)
    monkeypatch.setattr(setup, "OTLPMetricExporter", _explode)
    telemetry: Telemetry = build_telemetry(Settings(embedding_provider="hash"), "sourcehaven-api")
    assert telemetry.enabled is False
    with telemetry.tracer.start_as_current_span("x") as span:
        assert not span.is_recording()
    telemetry.instruments.answers.add(1, {"outcome": "complete"})
    telemetry.shutdown()
    assert SEMCONV_OPT_IN not in os.environ


def test_enabled_telemetry_exports_spans_with_the_resource(
    captured_telemetry: CapturedTelemetry,
) -> None:
    with captured_telemetry.telemetry.tracer.start_as_current_span("probe"):
        pass
    resource: Mapping[str, object] = captured_telemetry.one("probe").resource.attributes
    assert resource["service.name"] == "sourcehaven-api"
    assert resource["service.version"] == importlib.metadata.version("sourcehaven")
    assert resource["deployment.environment.name"] == "test"


def test_every_instrument_has_its_spec_name(captured_telemetry: CapturedTelemetry) -> None:
    instruments: Instruments = captured_telemetry.telemetry.instruments
    labels: dict[str, str] = {"model": "m", "outcome": "complete"}
    instruments.answer_time_to_first_token.record(0.2, {"model": "m"})
    instruments.answer_duration.record(1.5, labels)
    instruments.answers.add(1, {"outcome": "complete"})
    instruments.llm_tokens.add(10, {"model": "m", "direction": "input"})
    instruments.retrieval_duration.record(0.05)
    instruments.quote_selections.add(1, {"outcome": "selected"})
    instruments.embedding_duration.record(0.1, {"kind": "query"})
    instruments.embedding_errors.add(1, {"kind": "query", "error": "unavailable"})
    instruments.ingestion_jobs.add(1, {"outcome": "succeeded"})
    instruments.ingestion_stage_duration.record(0.3, {"stage": "parse"})
    instruments.streams_active.add(1)
    assert _exported_metric_names(captured_telemetry) == EXPECTED_NAMES


def test_histograms_use_second_buckets(captured_telemetry: CapturedTelemetry) -> None:
    captured_telemetry.telemetry.instruments.answer_duration.record(
        1.5, {"model": "m", "outcome": "complete"}
    )
    point: DataPointT = captured_telemetry.points("sourcehaven.answer.duration")[0]
    assert isinstance(point, HistogramDataPoint)
    assert tuple(point.explicit_bounds) == SECONDS_BUCKETS


def test_shutdown_is_bounded_when_the_collector_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    telemetry: Telemetry = build_telemetry(_enabled_settings(), "sourcehaven-worker")
    with telemetry.tracer.start_as_current_span("lost"):
        pass
    started: float = time.monotonic()
    telemetry.shutdown()
    assert time.monotonic() - started < 3 * SHUTDOWN_TIMEOUT_SECONDS


def test_semconv_opt_in_is_set_before_instrumentation() -> None:
    build_telemetry(_enabled_settings(), "sourcehaven-api").shutdown()
    assert os.environ[SEMCONV_OPT_IN] == "http"


def test_an_existing_semconv_opt_in_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SEMCONV_OPT_IN, "http/dup")
    build_telemetry(_enabled_settings(), "sourcehaven-api").shutdown()
    assert os.environ[SEMCONV_OPT_IN] == "http/dup"
