from collections.abc import Sequence
from typing import Final

from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link
from opentelemetry.trace.status import Status
from opentelemetry.util.types import AnyValue, Attributes

from sourcehaven.telemetry.instruments import SECONDS_BUCKETS

ALLOWED_SPAN_ATTRIBUTES: Final[frozenset[str]] = frozenset(
    {
        "http.request.method",
        "http.response.status_code",
        "http.route",
        "error.type",
        "url.scheme",
        "network.protocol.version",
        "server.address",
        "server.port",
        "db.system.name",
        "db.query.text",
        "db.operation.name",
        "gen_ai.provider.name",
        "gen_ai.operation.name",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.response.finish_reasons",
        "gen_ai.response.time_to_first_chunk",
        "exception.type",
    }
)
ALLOWED_SPAN_ATTRIBUTE_PREFIXES: Final[tuple[str, ...]] = ("sourcehaven.",)


class _RedactedSpan(ReadableSpan):
    """A redacted copy that keeps the original's dropped counts, which the constructor derives."""

    def __init__(self, original: ReadableSpan, *, attributes: Attributes) -> None:
        super().__init__(
            name=original.name,
            context=original.context,
            parent=original.parent,
            resource=original.resource,
            attributes=attributes,
            events=[_redact_event(event) for event in original.events],
            links=[_redact_link(link) for link in original.links],
            kind=original.kind,
            status=Status(original.status.status_code),
            start_time=original.start_time,
            end_time=original.end_time,
            instrumentation_scope=original.instrumentation_scope,
        )
        self._dropped: tuple[int, int, int] = (
            original.dropped_attributes,
            original.dropped_events,
            original.dropped_links,
        )

    @property
    def dropped_attributes(self) -> int:
        return self._dropped[0]

    @property
    def dropped_events(self) -> int:
        return self._dropped[1]

    @property
    def dropped_links(self) -> int:
        return self._dropped[2]


def _is_allowed(key: str) -> bool:
    return key in ALLOWED_SPAN_ATTRIBUTES or key.startswith(ALLOWED_SPAN_ATTRIBUTE_PREFIXES)


def _filtered(attributes: Attributes) -> Attributes:
    if not attributes:
        return None
    kept: dict[str, AnyValue] = {k: v for k, v in attributes.items() if _is_allowed(k)}
    return kept


def _redact_event(event: Event) -> Event:
    return Event(event.name, _filtered(event.attributes), event.timestamp)


def _redact_link(link: Link) -> Link:
    return Link(link.context, _filtered(link.attributes))


def redact_span(span: ReadableSpan) -> ReadableSpan:
    """Return a copy of the span that carries only allowlisted attributes.

    The allowlist applies to the span, to every event and to every link. The status keeps its
    code but loses its description, which holds the exception message. Everything else is
    carried over unchanged.
    """
    return _RedactedSpan(span, attributes=_filtered(span.attributes))


class RedactingSpanExporter(SpanExporter):
    """Redacts every span before handing it to the wrapped exporter."""

    def __init__(self, inner: SpanExporter) -> None:
        self._inner: SpanExporter = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([redact_span(span) for span in spans])

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def metric_views() -> list[View]:
    """Return the views that limit the HTTP duration metrics to a few fixed labels."""
    return [
        View(
            instrument_name="http.server.request.duration",
            attribute_keys={"http.route", "http.request.method", "http.response.status_code"},
            aggregation=ExplicitBucketHistogramAggregation(SECONDS_BUCKETS),
        ),
        View(
            instrument_name="http.client.request.duration",
            attribute_keys={"http.request.method", "http.response.status_code", "server.address"},
            aggregation=ExplicitBucketHistogramAggregation(SECONDS_BUCKETS),
        ),
    ]
