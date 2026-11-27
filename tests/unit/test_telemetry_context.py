import logging
from collections.abc import AsyncGenerator, AsyncIterator

import pytest
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Span

from sourcehaven.telemetry.context import iterate_in_context
from tests.support.telemetry import CapturedTelemetry


async def _recording_steps(seen: list[Span], steps: int) -> AsyncIterator[int]:
    for step in range(steps):
        seen.append(trace.get_current_span())
        yield step


async def test_steps_run_inside_the_context_and_the_consumer_does_not(
    captured_telemetry: CapturedTelemetry,
) -> None:
    span: Span = captured_telemetry.telemetry.tracer.start_span("outer")
    context: Context = trace.set_span_in_context(span)
    seen: list[Span] = []
    consumer_spans: list[Span] = []

    async for _ in iterate_in_context(context, _recording_steps(seen, 3)):
        consumer_spans.append(trace.get_current_span())
    span.end()

    assert seen == [span, span, span]
    assert len(consumer_spans) == 3
    assert all(current is not span for current in consumer_spans)


async def test_closing_early_detaches_cleanly(
    captured_telemetry: CapturedTelemetry, caplog: pytest.LogCaptureFixture
) -> None:
    span: Span = captured_telemetry.telemetry.tracer.start_span("outer")
    seen: list[Span] = []
    stream: AsyncIterator[int] = iterate_in_context(
        trace.set_span_in_context(span), _recording_steps(seen, 3)
    )

    with caplog.at_level(logging.ERROR):
        async for _ in stream:
            break
        assert isinstance(stream, AsyncGenerator)
        await stream.aclose()
    span.end()

    assert seen == [span]
    assert trace.get_current_span() is not span
    assert not [record for record in caplog.records if "detach" in record.getMessage()]
