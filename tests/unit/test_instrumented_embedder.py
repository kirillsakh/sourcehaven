from collections.abc import Mapping

import httpx
import pytest
from opentelemetry.sdk.metrics.export import DataPointT, HistogramDataPoint, NumberDataPoint

from sourcehaven.embeddings.hashing import HashEmbedder
from sourcehaven.embeddings.instrumented import InstrumentedEmbedder
from sourcehaven.embeddings.protocol import EmbedderNotReady, EmbedderUnavailable
from tests.support.embeddings import (
    DocumentControlledEmbedder,
    NotReadyEmbedder,
    QueryFailingEmbedder,
    make_config,
    tei_with_response,
)
from tests.support.telemetry import CapturedTelemetry

DURATION: str = "sourcehaven.embedding.duration"
ERRORS: str = "sourcehaven.embedding.errors"


def _histogram_counts(points: list[DataPointT]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for point in points:
        assert isinstance(point, HistogramDataPoint) and point.attributes is not None
        counts[str(point.attributes["kind"])] = point.count
    return counts


def _error_counts(points: list[DataPointT]) -> dict[tuple[str, str], float]:
    counts: dict[tuple[str, str], float] = {}
    for point in points:
        assert isinstance(point, NumberDataPoint) and point.attributes is not None
        attributes: Mapping[str, object] = point.attributes
        counts[(str(attributes["kind"]), str(attributes["error"]))] = point.value
    return counts


async def test_embedding_duration_is_recorded_by_kind(
    captured_telemetry: CapturedTelemetry,
) -> None:
    embedder: InstrumentedEmbedder = InstrumentedEmbedder(
        HashEmbedder(), captured_telemetry.telemetry.instruments
    )

    await embedder.embed_query("q")
    await embedder.embed_queries(["q", "r"])
    await embedder.embed_documents(["a", "b"])

    assert _histogram_counts(captured_telemetry.points(DURATION)) == {"query": 2, "documents": 1}


async def test_unavailable_errors_are_counted_timed_and_reraised(
    captured_telemetry: CapturedTelemetry,
) -> None:
    inner: DocumentControlledEmbedder = DocumentControlledEmbedder()
    inner.fail_documents = True
    embedder: InstrumentedEmbedder = InstrumentedEmbedder(
        inner, captured_telemetry.telemetry.instruments
    )

    with pytest.raises(EmbedderUnavailable):
        await embedder.embed_documents(["a"])

    assert _error_counts(captured_telemetry.points(ERRORS)) == {("documents", "unavailable"): 1}
    assert _histogram_counts(captured_telemetry.points(DURATION)) == {"documents": 1}


async def test_failing_query_batches_are_counted_as_query_errors(
    captured_telemetry: CapturedTelemetry,
) -> None:
    embedder: InstrumentedEmbedder = InstrumentedEmbedder(
        QueryFailingEmbedder(), captured_telemetry.telemetry.instruments
    )

    with pytest.raises(EmbedderUnavailable):
        await embedder.embed_queries(["a"])
    with pytest.raises(EmbedderUnavailable):
        await embedder.embed_query("a")

    assert _error_counts(captured_telemetry.points(ERRORS)) == {("query", "unavailable"): 2}


async def test_rejected_requests_are_counted_and_reraised(
    captured_telemetry: CapturedTelemetry,
) -> None:
    embedder: InstrumentedEmbedder = InstrumentedEmbedder(
        tei_with_response(httpx.Response(422, request=httpx.Request("POST", "http://tei/embed"))),
        captured_telemetry.telemetry.instruments,
    )

    with pytest.raises(httpx.HTTPStatusError):
        await embedder.embed_query("a")

    assert _error_counts(captured_telemetry.points(ERRORS)) == {("query", "rejected"): 1}


async def test_config_and_readiness_are_delegated_without_metrics(
    captured_telemetry: CapturedTelemetry,
) -> None:
    instruments = captured_telemetry.telemetry.instruments
    not_ready: InstrumentedEmbedder = InstrumentedEmbedder(NotReadyEmbedder(), instruments)

    with pytest.raises(EmbedderNotReady):
        await not_ready.check_ready()

    assert not_ready.config == make_config()
    assert captured_telemetry.points(DURATION) == []
    assert captured_telemetry.points(ERRORS) == []
