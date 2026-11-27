import importlib.metadata
import os
from dataclasses import dataclass
from typing import Final, Literal

from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.metrics import Meter, MeterProvider, NoOpMeterProvider
from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import NoOpTracerProvider, Tracer, TracerProvider

from sourcehaven.config import Settings
from sourcehaven.telemetry.instruments import Instruments, create_instruments
from sourcehaven.telemetry.redaction import RedactingSpanExporter, metric_views

ServiceName = Literal["sourcehaven-api", "sourcehaven-worker"]

SHUTDOWN_TIMEOUT_SECONDS: Final[float] = 5.0
EXPORT_TIMEOUT_SECONDS: Final[float] = 5.0
METRIC_EXPORT_INTERVAL_MILLIS: Final[int] = 15_000
SPAN_QUEUE_SIZE: Final[int] = 2048
INSTRUMENTATION_SCOPE: Final[str] = "sourcehaven"


@dataclass(frozen=True)
class Telemetry:
    """The tracer, meter and instruments of one process, built once and passed explicitly."""

    enabled: bool
    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    tracer: Tracer
    meter: Meter
    instruments: Instruments

    def shutdown(self) -> None:
        """Flush pending telemetry and stop both providers, each bounded by the timeout."""
        timeout_millis: int = int(SHUTDOWN_TIMEOUT_SECONDS * 1000)
        if isinstance(self.tracer_provider, SdkTracerProvider):
            self.tracer_provider.force_flush(timeout_millis)
            self.tracer_provider.shutdown()
        if isinstance(self.meter_provider, SdkMeterProvider):
            # Shutdown already collects and exports once more; a flush first would export twice.
            self.meter_provider.shutdown(timeout_millis)


def _telemetry_for(
    tracer_provider: TracerProvider, meter_provider: MeterProvider, *, enabled: bool
) -> Telemetry:
    meter: Meter = meter_provider.get_meter(INSTRUMENTATION_SCOPE)
    return Telemetry(
        enabled=enabled,
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        tracer=tracer_provider.get_tracer(INSTRUMENTATION_SCOPE),
        meter=meter,
        instruments=create_instruments(meter),
    )


def disabled_telemetry() -> Telemetry:
    """Return telemetry on the API's no-op providers, which record and export nothing."""
    return _telemetry_for(NoOpTracerProvider(), NoOpMeterProvider(), enabled=False)


def build_telemetry(
    settings: Settings,
    service: ServiceName,
    *,
    span_exporter: SpanExporter | None = None,
    metric_reader: MetricReader | None = None,
    synchronous_export: bool = False,
) -> Telemetry:
    """Build the process's OpenTelemetry providers, or no-op ones when telemetry is disabled.

    The endpoint, sampler and resource overrides come from the standard `OTEL_*` variables that
    the SDK constructors read. The providers are never installed as the global ones.

    Args:
        settings: Application settings; `telemetry_enabled` decides whether anything is built.
        service: The `service.name` resource attribute of this process.
        span_exporter: Replaces the OTLP span exporter, for tests.
        metric_reader: Replaces the periodic OTLP metric reader, for tests.
        synchronous_export: Export each span as it ends instead of in batches, for tests.
    """
    if not settings.telemetry_enabled:
        return disabled_telemetry()

    # The instrumentations read this once, at first use, so it must be set before they run.
    os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "http")

    resource: Resource = Resource.create(
        {
            "service.name": service,
            "service.version": importlib.metadata.version("sourcehaven"),
            "deployment.environment.name": settings.environment,
        }
    )
    exporter: SpanExporter = RedactingSpanExporter(
        span_exporter or OTLPSpanExporter(timeout=EXPORT_TIMEOUT_SECONDS)
    )
    span_processor: SpanProcessor = (
        SimpleSpanProcessor(exporter)
        if synchronous_export
        else BatchSpanProcessor(
            exporter,
            max_queue_size=SPAN_QUEUE_SIZE,
            export_timeout_millis=EXPORT_TIMEOUT_SECONDS * 1000,
        )
    )
    # Explicit shutdown replaces the SDK's atexit hook, which would shut the providers down twice.
    tracer_provider: SdkTracerProvider = SdkTracerProvider(
        resource=resource, shutdown_on_exit=False
    )
    tracer_provider.add_span_processor(span_processor)

    reader: MetricReader = metric_reader or PeriodicExportingMetricReader(
        OTLPMetricExporter(timeout=EXPORT_TIMEOUT_SECONDS),
        export_interval_millis=METRIC_EXPORT_INTERVAL_MILLIS,
    )
    meter_provider: SdkMeterProvider = SdkMeterProvider(
        metric_readers=[reader], resource=resource, views=metric_views(), shutdown_on_exit=False
    )
    return _telemetry_for(tracer_provider, meter_provider, enabled=True)
