import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from opentelemetry.sdk.metrics.export import DataPointT, HistogramDataPoint, NumberDataPoint
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanKind

from sourcehaven.api.schemas import QuestionRequest
from sourcehaven.composition import ContainerOverrides
from sourcehaven.generation.fake import ScriptedChatModel
from sourcehaven.qa import service as qa_service
from sourcehaven.qa.service import QAService, TurnStream
from tests.support.embeddings import DocumentControlledEmbedder
from tests.support.streaming import SseEvent
from tests.support.telemetry import CapturedTelemetry
from tests.support.visitors import ReadyVisitorFactory, Visitor
from tests.support.waiting import eventually

pytestmark = pytest.mark.integration

TURNS_ROUTE_SPAN: str = "POST /api/conversations/{conversation_id}/turns"
QUESTION_CHILD_SPANS: frozenset[str] = frozenset(
    {"qa.embed_query", "qa.retrieve", "qa.generate", "qa.select_quotes", "qa.store_turn"}
)
OUTCOME: str = "sourcehaven.answer.outcome"
ANSWERS: str = "sourcehaven.answers"
TIME_TO_FIRST_TOKEN: str = "sourcehaven.answer.time_to_first_token"
STREAMS_ACTIVE: str = "sourcehaven.streams.active"
QUOTE_SELECTIONS: str = "sourcehaven.quotes.selection"
SUPPORT_ANSWER: str = "Support requests are answered within 3 business days [S1]."


async def _ready(
    ready_visitor: ReadyVisitorFactory,
    captured: CapturedTelemetry,
    overrides: ContainerOverrides | None = None,
    settings_overrides: dict[str, object] | None = None,
) -> tuple[Visitor, str]:
    """A visitor with `facts_small_en.pdf` ready; the ingestion's spans are discarded."""
    visitor, (document,) = await ready_visitor(
        "facts_small_en.pdf",
        overrides=overrides,
        settings_overrides=settings_overrides,
        telemetry=captured.telemetry,
    )
    captured.spans.clear()
    return visitor, document


def _attributes(span: ReadableSpan) -> dict[str, object]:
    return dict(span.attributes or {})


def _counts(captured: CapturedTelemetry, metric: str, label: str) -> dict[str, float]:
    counts: dict[str, float] = {}
    for point in captured.points(metric):
        assert isinstance(point, NumberDataPoint) and point.attributes is not None
        counts[str(point.attributes[label])] = point.value
    return counts


def _total(captured: CapturedTelemetry, metric: str) -> float:
    points: list[DataPointT] = captured.points(metric)
    return sum(point.value for point in points if isinstance(point, NumberDataPoint))


def _histogram_points(captured: CapturedTelemetry, metric: str) -> list[HistogramDataPoint]:
    points: list[HistogramDataPoint] = []
    for point in captured.points(metric):
        assert isinstance(point, HistogramDataPoint)
        points.append(point)
    return points


async def _finished_answer(captured: CapturedTelemetry) -> ReadableSpan:
    async def answers() -> list[ReadableSpan]:
        return captured.finished("qa.answer")

    (span,) = await eventually(answers, until=lambda spans: len(spans) == 1)
    return span


async def test_complete_answer_is_one_trace_with_the_question_spans(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor, document = await _ready(ready_visitor, captured_telemetry)
    question: str = "When was the bridge completed?"

    events: list[SseEvent] = await visitor.ask(question, [document])

    assert events[-1].name == "done"
    server: ReadableSpan = captured_telemetry.one(TURNS_ROUTE_SPAN)
    answer: ReadableSpan = captured_telemetry.one("qa.answer")
    assert server.kind == SpanKind.SERVER and server.context is not None
    assert answer.context is not None and answer.parent is not None
    assert answer.parent.span_id == server.context.span_id
    in_trace: list[ReadableSpan] = [
        span
        for span in captured_telemetry.spans.get_finished_spans()
        if span.context is not None and span.context.trace_id == server.context.trace_id
    ]
    assert {span.name for span in in_trace} >= QUESTION_CHILD_SPANS | {"qa.answer"}
    children: list[ReadableSpan] = [
        span
        for span in in_trace
        if span.parent is not None and span.parent.span_id == answer.context.span_id
    ]
    assert {span.name for span in children} == QUESTION_CHILD_SPANS
    assert _attributes(answer)[OUTCOME] == "complete"
    assert _attributes(answer)["sourcehaven.documents.selected"] == 1
    assert answer.end_time is not None
    assert answer.end_time >= max(child.end_time or 0 for child in children)
    retrieve: dict[str, object] = _attributes(captured_telemetry.one("qa.retrieve"))
    assert isinstance(retrieve["sourcehaven.retrieval.candidates"], int)
    assert isinstance(retrieve["sourcehaven.retrieval.top_similarity"], float)
    for span in in_trace:
        assert question not in str(_attributes(span))


async def test_generation_span_follows_the_genai_conventions(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor, document = await _ready(ready_visitor, captured_telemetry)

    await visitor.ask("When was the bridge completed?", [document])

    generate: dict[str, object] = _attributes(captured_telemetry.one("qa.generate"))
    assert generate["gen_ai.operation.name"] == "chat"
    assert generate["gen_ai.provider.name"] == "fake"
    assert generate["gen_ai.request.model"] == "fake"
    for tokens in ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"):
        value: object = generate[tokens]
        assert isinstance(value, int) and value > 0
    first_chunk: object = generate["gen_ai.response.time_to_first_chunk"]
    assert isinstance(first_chunk, float) and first_chunk >= 0


async def test_answer_metrics_for_a_complete_answer(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    model: ScriptedChatModel = ScriptedChatModel(script=[SUPPORT_ANSWER])
    visitor, document = await _ready(
        ready_visitor, captured_telemetry, ContainerOverrides(chat_model=model)
    )

    await visitor.ask("How fast is support?", [document])

    assert _counts(captured_telemetry, ANSWERS, "outcome") == {"complete": 1}
    (first_token,) = _histogram_points(captured_telemetry, TIME_TO_FIRST_TOKEN)
    assert first_token.count == 1 and first_token.attributes == {"model": "fake"}
    (duration,) = _histogram_points(captured_telemetry, "sourcehaven.answer.duration")
    assert duration.attributes == {"model": "fake", "outcome": "complete"}
    assert set(_counts(captured_telemetry, "sourcehaven.llm.tokens", "direction")) == {
        "input",
        "output",
    }
    assert len(_histogram_points(captured_telemetry, "sourcehaven.retrieval.duration")) == 1
    assert _counts(captured_telemetry, QUOTE_SELECTIONS, "outcome") == {"selected": 1}
    assert _total(captured_telemetry, STREAMS_ACTIVE) == 0


async def test_no_evidence_answer_is_counted_without_a_generation_span(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    model: ScriptedChatModel = ScriptedChatModel()
    visitor, document = await _ready(
        ready_visitor,
        captured_telemetry,
        ContainerOverrides(chat_model=model),
        {"evidence_threshold": 0.99},
    )

    events: list[SseEvent] = await visitor.ask("Who painted the Mona Lisa?", [document])

    assert events[-1].name == "done" and model.calls == []
    assert _attributes(captured_telemetry.one("qa.answer"))[OUTCOME] == "no_evidence"
    assert captured_telemetry.finished("qa.generate") == []
    assert _histogram_points(captured_telemetry, TIME_TO_FIRST_TOKEN) == []
    assert _counts(captured_telemetry, ANSWERS, "outcome") == {"no_evidence": 1}


async def test_provider_failure_is_failed_with_its_code(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    model: ScriptedChatModel = ScriptedChatModel(script=["Partial ", "more"], fail_after=1)
    visitor, document = await _ready(
        ready_visitor, captured_telemetry, ContainerOverrides(chat_model=model)
    )

    events: list[SseEvent] = await visitor.ask("warranty?", [document])

    assert events[-1].name == "error"
    answer: dict[str, object] = _attributes(captured_telemetry.one("qa.answer"))
    assert answer[OUTCOME] == "failed"
    assert answer["sourcehaven.error.code"] == "provider_error"
    assert _attributes(captured_telemetry.one("qa.generate"))["error.type"] == "RuntimeError"
    assert _counts(captured_telemetry, ANSWERS, "outcome") == {"failed": 1}


async def test_disconnect_ends_the_answer_span_as_interrupted(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    gate: asyncio.Event = asyncio.Event()
    model: ScriptedChatModel = ScriptedChatModel(script=["Started ", "never sent"], gate=gate)
    visitor, document = await _ready(
        ready_visitor, captured_telemetry, ContainerOverrides(chat_model=model)
    )

    async with visitor.stream_question("warranty?", [document]) as stream:
        await stream.read_until("delta")
    answer: ReadableSpan = await _finished_answer(captured_telemetry)
    gate.set()

    assert _attributes(answer)[OUTCOME] == "interrupted"
    assert captured_telemetry.finished("qa.generate") != []
    assert _counts(captured_telemetry, ANSWERS, "outcome") == {"interrupted": 1}
    assert _total(captured_telemetry, STREAMS_ACTIVE) == 0


async def test_closing_an_unstarted_stream_ends_the_answer_span(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor, document = await _ready(ready_visitor, captured_telemetry)
    assert visitor.conversation_id is not None
    request: QuestionRequest = QuestionRequest(
        client_request_id=uuid4(),
        kind="question",
        question="warranty?",
        document_ids=[UUID(document)],
    )
    stream: TurnStream = await QAService(visitor.container).answer(
        await visitor.owner(), UUID(visitor.conversation_id), request
    )

    await stream.aclose()

    assert _attributes(captured_telemetry.one("qa.answer"))[OUTCOME] == "interrupted"
    assert captured_telemetry.finished("qa.store_turn") != []
    assert _total(captured_telemetry, STREAMS_ACTIVE) == 0


async def test_rejected_question_creates_no_answer_span(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor, _ = await _ready(ready_visitor, captured_telemetry)

    response: httpx.Response = await visitor.post_turn(
        {"question": "warranty?", "document_ids": [str(uuid4())]}
    )

    assert response.status_code == 404
    assert captured_telemetry.finished("qa.answer") == []
    assert captured_telemetry.points(STREAMS_ACTIVE) == []


async def test_quote_timeout_is_counted(
    ready_visitor: ReadyVisitorFactory,
    captured_telemetry: CapturedTelemetry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(qa_service, "QUOTE_SELECTION_TIMEOUT_SECONDS", 0.1)
    embedder: DocumentControlledEmbedder = DocumentControlledEmbedder()
    model: ScriptedChatModel = ScriptedChatModel(script=["The warranty is 24 months [S1]."])
    visitor, document = await _ready(
        ready_visitor, captured_telemetry, ContainerOverrides(chat_model=model, embedder=embedder)
    )
    embedder.block_documents = True

    events: list[SseEvent] = await visitor.ask("How long is the warranty period?", [document])

    assert events[-1].name == "done"
    assert _counts(captured_telemetry, QUOTE_SELECTIONS, "outcome") == {"timeout": 1}
    quotes: dict[str, object] = _attributes(captured_telemetry.one("qa.select_quotes"))
    assert quotes["sourcehaven.quotes.outcome"] == "timeout"
