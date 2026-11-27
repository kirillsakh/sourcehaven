import asyncio
import logging
import time
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Coroutine,
    Iterator,
    Sequence,
)
from contextlib import asynccontextmanager, contextmanager
from contextvars import Token
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, Literal
from uuid import UUID, uuid7

import anyio
from langchain_core.messages import AIMessageChunk, BaseMessage
from langchain_core.messages.ai import UsageMetadata
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, Status, StatusCode, Tracer
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sourcehaven.api.schemas import QuestionRequest
from sourcehaven.composition import AppContainer
from sourcehaven.config import Settings
from sourcehaven.domain.models import Citation, Evidence, OwnerScope
from sourcehaven.generation.prompts import (
    LabelledEvidence,
    PromptBudget,
    assemble_answer_messages,
)
from sourcehaven.qa.citations import CitationResult, quote_snapshot, validate_citations
from sourcehaven.qa.events import (
    Delta,
    Done,
    Failed,
    Progress,
    SourcesFinal,
    TurnEvent,
    TurnStarted,
)
from sourcehaven.qa.quotes import (
    QUOTE_SELECTION_TIMEOUT_SECONDS,
    PassageSentences,
    embed_passage_sentences,
    select_quotes,
)
from sourcehaven.retrieval.search import search_evidence, select_evidence
from sourcehaven.storage.db import owner_session
from sourcehaven.storage.repositories.conversations import (
    NewTurn,
    TurnOutcome,
    add_generating_turn,
    conversation_exists,
    document_readiness,
    find_generating_turn,
    find_turn_by_request,
    finish_turn,
)
from sourcehaven.telemetry.context import iterate_in_context
from sourcehaven.telemetry.genai import (
    GEN_AI_OPERATION_NAME,
    GEN_AI_PROVIDER_NAME,
    GEN_AI_REQUEST_MODEL,
    GEN_AI_RESPONSE_FINISH_REASONS,
    GEN_AI_RESPONSE_TIME_TO_FIRST_CHUNK,
    GEN_AI_USAGE_INPUT_TOKENS,
    GEN_AI_USAGE_OUTPUT_TOKENS,
)
from sourcehaven.telemetry.instruments import Instruments
from sourcehaven.telemetry.setup import Telemetry

logger: logging.Logger = logging.getLogger(__name__)

NO_EVIDENCE_ANSWER: Final[str] = "I couldn't find information about this in the selected documents."
RETRY_MESSAGE: Final[str] = "The answer could not be completed. Please try again."
LENGTH_LIMIT_MESSAGE: Final[str] = (
    "This answer was cut off because it reached the length limit. Please try again."
)
# A conflicting insert whose competing turn has ended by the re-check is tried once more.
TURN_INSERT_ATTEMPTS: Final[int] = 2
# The model label and `gen_ai.request.model` of the offline fake provider, which has no model name.
FAKE_MODEL: Final[str] = "fake"

type AnswerOutcome = Literal["complete", "no_evidence", "failed", "interrupted"]
type QuoteOutcome = Literal["selected", "fallback", "timeout"]

# Strong references to interruption writes: a task the event loop only references weakly could
# be garbage-collected before it finishes.
_pending_writes: set[asyncio.Task[bool]] = set()


class NotReadyError(Exception):
    """Some selected documents have no ready current version yet."""

    def __init__(self, document_ids: Sequence[UUID]) -> None:
        super().__init__("Selected documents are not ready")
        self.document_ids: list[UUID] = list(document_ids)


class TurnConflictError(Exception):
    """The turn cannot start because of another turn in the same conversation.

    Attributes:
        code: `duplicate_request` when the client request id was already used in the
            conversation; `turn_in_progress` when another turn is still generating, or kept
            colliding with turns that ended before they could be identified.
        turn_id: The existing turn the conflict is with, when it is known.
    """

    def __init__(
        self, code: Literal["duplicate_request", "turn_in_progress"], turn_id: UUID | None
    ) -> None:
        super().__init__(code)
        self.code: Literal["duplicate_request", "turn_in_progress"] = code
        self.turn_id: UUID | None = turn_id


@dataclass(frozen=True)
class _StartedTurn:
    turn_id: UUID
    owner: OwnerScope
    conversation_id: UUID
    question: str
    document_ids: list[UUID]


def _mark_error(span: Span, error: Exception) -> None:
    # Only the class name: an exception message can quote a document or a question.
    span.set_attribute("error.type", type(error).__name__)
    span.set_status(Status(StatusCode.ERROR))


def _describe_retrieval(
    span: Span, candidates: Sequence[Evidence], selected: Sequence[Evidence]
) -> None:
    span.set_attribute("sourcehaven.retrieval.candidates", len(candidates))
    span.set_attribute("sourcehaven.retrieval.selected", len(selected))
    if candidates:
        top: float = max(candidate.similarity for candidate in candidates)
        span.set_attribute("sourcehaven.retrieval.top_similarity", top)


class _Generation:
    """The `qa.generate` span of one model call, and what is measured while the answer streams."""

    def __init__(
        self, span: Span, instruments: Instruments, *, model: str, answer_started: float
    ) -> None:
        self._span: Span = span
        self._instruments: Instruments = instruments
        self._model: str = model
        self._answer_started: float = answer_started
        self._started: float = time.monotonic()
        self._first_piece_seen: bool = False
        self.context: Context = trace.set_span_in_context(span)

    def piece_streamed(self) -> None:
        """Note a non-empty piece of the answer; only the first one is measured."""
        if self._first_piece_seen:
            return
        self._first_piece_seen = True
        now: float = time.monotonic()
        self._span.set_attribute(GEN_AI_RESPONSE_TIME_TO_FIRST_CHUNK, now - self._started)
        self._instruments.answer_time_to_first_token.record(
            now - self._answer_started, {"model": self._model}
        )

    def completed(self, usage: UsageMetadata | None, finish_reason: str | None) -> None:
        if finish_reason is not None:
            self._span.set_attribute(GEN_AI_RESPONSE_FINISH_REASONS, [finish_reason])
        if usage is None:
            return
        self._span.set_attribute(GEN_AI_USAGE_INPUT_TOKENS, usage["input_tokens"])
        self._span.set_attribute(GEN_AI_USAGE_OUTPUT_TOKENS, usage["output_tokens"])
        self._instruments.llm_tokens.add(
            usage["input_tokens"], {"model": self._model, "direction": "input"}
        )
        self._instruments.llm_tokens.add(
            usage["output_tokens"], {"model": self._model, "direction": "output"}
        )


class _AnswerTelemetry:
    """The `qa.answer` span of one turn, its children, and the answer metrics.

    Creating it starts the span and counts an active stream. The span is never made current, so
    it cannot stay attached across a `yield` of the answer stream: children name it as their
    parent through `context`, and `child` spans must not enclose a `yield` either. Call `finish`
    exactly once, when the stream ends for any reason.
    """

    def __init__(
        self, telemetry: Telemetry, turn: _StartedTurn, *, provider: str, model: str
    ) -> None:
        self._tracer: Tracer = telemetry.tracer
        self._instruments: Instruments = telemetry.instruments
        self._provider: str = provider
        self._model: str = model
        self._started: float = time.monotonic()
        self._outcome: AnswerOutcome | None = None
        self._error_code: str | None = None
        self._span: Span = self._tracer.start_span(
            "qa.answer",
            attributes={
                "sourcehaven.turn.id": str(turn.turn_id),
                "sourcehaven.conversation.id": str(turn.conversation_id),
                "sourcehaven.owner.id": str(turn.owner.owner_id),
                "sourcehaven.documents.selected": len(turn.document_ids),
            },
        )
        self.context: Context = trace.set_span_in_context(self._span)
        self._instruments.streams_active.add(1)

    @contextmanager
    def child(self, name: str) -> Iterator[Span]:
        with self._tracer.start_as_current_span(
            name, context=self.context, record_exception=False, set_status_on_exception=False
        ) as span:
            try:
                yield span
            except Exception as error:
                _mark_error(span, error)
                raise

    @contextmanager
    def retrieval(self) -> Iterator[Span]:
        """The `qa.retrieve` child; the duration of a retrieval that succeeds is recorded."""
        started: float = time.monotonic()
        with self.child("qa.retrieve") as span:
            yield span
        self._instruments.retrieval_duration.record(time.monotonic() - started)

    @contextmanager
    def generation(self) -> Iterator[_Generation]:
        """The `qa.generate` child, which, unlike other children, may enclose a `yield`.

        It is not made current; iterate the model stream with `iterate_in_context` and the
        generation's `context`, so the provider's client spans become its children.
        """
        span: Span = self._tracer.start_span(
            "qa.generate",
            context=self.context,
            attributes={
                GEN_AI_OPERATION_NAME: "chat",
                GEN_AI_PROVIDER_NAME: self._provider,
                GEN_AI_REQUEST_MODEL: self._model,
            },
        )
        try:
            yield _Generation(
                span, self._instruments, model=self._model, answer_started=self._started
            )
        except Exception as error:
            _mark_error(span, error)
            raise
        finally:
            span.end()

    def quotes_selected(self, span: Span, outcome: QuoteOutcome) -> None:
        span.set_attribute("sourcehaven.quotes.outcome", outcome)
        self._instruments.quote_selections.add(1, {"outcome": outcome})

    def create_task[T](self, coroutine: Coroutine[object, object, T]) -> asyncio.Task[T]:
        """Start a task whose spans become children of `qa.answer`."""
        token: Token[Context] = otel_context.attach(self.context)
        try:
            return asyncio.create_task(coroutine)
        finally:
            otel_context.detach(token)

    def ended(self, outcome: AnswerOutcome, error_code: str | None = None) -> None:
        """Record how the turn ended; a stream finished without this was `interrupted`."""
        self._outcome = outcome
        self._error_code = error_code

    def finish(self) -> None:
        outcome: AnswerOutcome = self._outcome or "interrupted"
        self._span.set_attribute("sourcehaven.answer.outcome", outcome)
        if self._error_code is not None:
            self._span.set_attribute("sourcehaven.error.code", self._error_code)
        if outcome == "failed":
            self._span.set_status(Status(StatusCode.ERROR))
        self._span.end()
        self._instruments.answers.add(1, {"outcome": outcome})
        self._instruments.answer_duration.record(
            time.monotonic() - self._started, {"model": self._model, "outcome": outcome}
        )
        self._instruments.streams_active.add(-1)


class TurnStream:
    """The events of one started turn.

    Iterate it to drive the answer. Close it with `aclose()` once it will not be consumed to the
    end, including when it was never iterated: closing stores a turn that is still generating as
    `interrupted`.
    """

    def __init__(self, first: TurnEvent, rest: AsyncGenerator[TurnEvent]) -> None:
        self._first: TurnEvent | None = first
        self._rest: AsyncGenerator[TurnEvent] = rest

    def __aiter__(self) -> TurnStream:
        return self

    async def __anext__(self) -> TurnEvent:
        if self._first is not None:
            first: TurnEvent = self._first
            self._first = None
            return first
        return await anext(self._rest)

    async def aclose(self) -> None:
        await self._rest.aclose()


@asynccontextmanager
async def _closing[T](stream: AsyncIterator[T]) -> AsyncIterator[AsyncIterator[T]]:
    # Closing the model stream promptly releases the upstream provider connection.
    try:
        yield stream
    finally:
        if isinstance(stream, AsyncGenerator):
            await stream.aclose()


def _ignore_unawaited_failure(task: asyncio.Task[dict[str, PassageSentences]]) -> None:
    """Mark a failure as seen, so asyncio does not warn when the task is garbage-collected."""
    if not task.cancelled():
        task.exception()


def _unvalidated(supplied: Sequence[LabelledEvidence]) -> list[Citation]:
    """The supplied passages of an incomplete answer, none of them marked cited."""
    return [
        Citation(
            label=item.label,
            evidence=item.evidence,
            cited=False,
            quote=quote_snapshot(item.evidence.text),
        )
        for item in supplied
    ]


class QAService:
    """Answers questions about an owner's selected documents with validated citations."""

    def __init__(self, container: AppContainer) -> None:
        self._container: AppContainer = container

    async def answer(
        self, owner: OwnerScope, conversation_id: UUID, request: QuestionRequest
    ) -> TurnStream:
        """Start a question turn and return the stream of its events.

        Awaiting this runs every check that can reject the request and inserts the turn row,
        so rejections are raised before any event exists and can be ordinary HTTP errors.
        Iterating the returned stream then yields `TurnStarted`, `Progress("retrieving")`,
        `Delta`s, and finally `SourcesFinal` and `Done`, or `Failed`. Every ending is stored on
        the turn before its final event is produced.

        Client disconnects (verified against the installed FastAPI 0.165.0 and Starlette 1.10.0
        source, since the FastAPI SSE tutorial does not describe disconnects): an
        `EventSourceResponse` route's generator is iterated by a producer task inside an anyio
        task group entered on the request-scoped exit stack (`fastapi/routing.py`,
        `_sse_producer_cm`). Starlette's `StreamingResponse` notices the disconnect by receiving
        `http.disconnect` (uvicorn's HTTP protocols declare ASGI spec 2.3; for spec >= 2.4 a
        failing `send` raises `OSError` instead) and cancels its streaming task group
        (`starlette/responses.py`, `StreamingResponse.__call__`). The handler then returns, the
        exit stack unwinds, and `_sse_producer_cm` cancels the producer's task group, so this
        stream receives `asyncio.CancelledError` at whatever it awaits; if it is suspended at a
        `yield` instead, `TurnStream.aclose()` (called by the route's dependency during the same
        unwinding) raises `GeneratorExit` there. Either way the `finally` block stores the
        partial text as `interrupted`. That write runs in a fresh owner transaction inside an
        anyio shielded cancel scope, because anyio re-delivers the cancellation at every await
        in the cancelled task group, and awaits it through `asyncio.shield`, so a plain asyncio
        cancellation of the request task cannot abandon the write either.

        Args:
            owner: The visitor's owner scope.
            conversation_id: The conversation to add the turn to.
            request: The validated question.

        Returns:
            The turn's events; the turn is already stored as `generating`.

        Raises:
            LookupError: If the conversation or any selected document does not exist for this
                owner; another owner's ids are reported identically to unknown ones.
            NotReadyError: If a selected document has no ready current version.
            TurnConflictError: If the client request id was already used in the conversation,
                or another turn in it is still generating (or, twice in a row, was generating
                when the turn was inserted but had ended by the re-check).
        """
        started: _StartedTurn = await self._start(owner, conversation_id, request)
        events: AsyncGenerator[TurnEvent] = self._events(started)
        # Running to the first event enters the generator's try block, so closing the stream
        # from now on always reaches the clean-up that ends the turn.
        first: TurnEvent = await anext(events)
        return TurnStream(first, events)

    async def _start(
        self, owner: OwnerScope, conversation_id: UUID, request: QuestionRequest
    ) -> _StartedTurn:
        document_ids: list[UUID] = list(dict.fromkeys(request.document_ids))
        new: NewTurn = NewTurn(
            id=uuid7(),
            owner=owner,
            conversation_id=conversation_id,
            client_request_id=request.client_request_id,
            question=request.question,
            selected_document_ids=document_ids,
            model=self._model_name(),
            created_at=self._container.clock(),
        )
        for _attempt in range(TURN_INSERT_ATTEMPTS):
            try:
                async with owner_session(self._container.sessions, owner) as session:
                    await self._check_scope(session, owner, conversation_id, document_ids)
                    await self._raise_if_conflicting(session, owner, conversation_id, request)
                    await add_generating_turn(session, new)
                break
            except IntegrityError:
                # A concurrent request inserted its turn between the checks and the insert.
                async with owner_session(self._container.sessions, owner) as session:
                    await self._raise_if_conflicting(session, owner, conversation_id, request)
                logger.warning(
                    "turn insert in conversation %s collided with a turn that has since ended",
                    conversation_id,
                )
        else:
            raise TurnConflictError("turn_in_progress", None)
        logger.info("turn %s started in conversation %s", new.id, conversation_id)
        return _StartedTurn(
            turn_id=new.id,
            owner=owner,
            conversation_id=conversation_id,
            question=request.question,
            document_ids=document_ids,
        )

    @staticmethod
    async def _check_scope(
        session: AsyncSession,
        owner: OwnerScope,
        conversation_id: UUID,
        document_ids: Sequence[UUID],
    ) -> None:
        if not await conversation_exists(session, owner, conversation_id):
            raise LookupError("conversation")
        readiness: dict[UUID, bool] = await document_readiness(
            session, owner, document_ids, lock=True
        )
        if len(readiness) != len(document_ids):
            raise LookupError("document")
        not_ready: list[UUID] = [key for key in document_ids if not readiness[key]]
        if not_ready:
            raise NotReadyError(not_ready)

    @staticmethod
    async def _raise_if_conflicting(
        session: AsyncSession, owner: OwnerScope, conversation_id: UUID, request: QuestionRequest
    ) -> None:
        existing: UUID | None = await find_turn_by_request(
            session, owner, conversation_id, request.client_request_id
        )
        if existing is not None:
            raise TurnConflictError("duplicate_request", existing)
        generating: UUID | None = await find_generating_turn(session, owner, conversation_id)
        if generating is not None:
            raise TurnConflictError("turn_in_progress", generating)

    def _model_name(self) -> str | None:
        settings: Settings = self._container.settings
        return settings.openai_model if settings.generation_provider == "openai" else None

    async def _events(self, turn: _StartedTurn) -> AsyncGenerator[TurnEvent]:
        answer: _AnswerTelemetry = _AnswerTelemetry(
            self._container.telemetry,
            turn,
            provider=self._container.settings.generation_provider,
            model=self._model_name() or FAKE_MODEL,
        )
        parts: list[str] = []
        # Passages sent to the model are stored with every ending, so deleting a document can
        # find each turn that used it; only a completed turn's citation flags are validated.
        supplied: list[LabelledEvidence] = []
        passage_sentences: asyncio.Task[dict[str, PassageSentences]] | None = None
        ended: bool = False
        try:
            yield TurnStarted(turn.turn_id)
            yield Progress("retrieving")
            question_vector: list[float]
            evidence: list[Evidence]
            question_vector, evidence = await self._retrieve(turn, answer)
            if not evidence:
                parts.append(NO_EVIDENCE_ANSWER)
                yield Delta(NO_EVIDENCE_ANSWER)
                await self._finish(
                    turn, TurnOutcome("complete", NO_EVIDENCE_ANSWER, self._now()), answer
                )
                ended = True
                answer.ended("no_evidence")
                yield SourcesFinal(CitationResult(sources=[], invalid_labels=[]))
                yield Done(None, None)
                return
            messages: list[BaseMessage]
            labelled: list[LabelledEvidence]
            messages, labelled = assemble_answer_messages(
                turn.question,
                evidence,
                budget=PromptBudget(),
                count_tokens=self._container.count_prompt_tokens,
            )
            usage: UsageMetadata | None = None
            finish_reason: str | None = None
            supplied = labelled
            # Embedding the passages' sentences for quotes takes about as long as a short answer,
            # so it runs while the answer streams; only a complete answer waits for it.
            passage_sentences = answer.create_task(
                embed_passage_sentences(labelled, self._container.embedder)
            )
            passage_sentences.add_done_callback(_ignore_unawaited_failure)
            try:
                with answer.generation() as generation:
                    async with (
                        _closing(self._container.chat_model.astream(messages)) as model_stream,
                        _closing(iterate_in_context(generation.context, model_stream)) as stream,
                    ):
                        async for chunk in stream:
                            if isinstance(chunk, AIMessageChunk) and chunk.usage_metadata:
                                usage = chunk.usage_metadata
                            reason: object = chunk.response_metadata.get("finish_reason")
                            if isinstance(reason, str):
                                finish_reason = reason
                            piece: str = str(chunk.text)
                            if piece:
                                generation.piece_streamed()
                                parts.append(piece)
                                yield Delta(piece)
                    generation.completed(usage, finish_reason)
            except Exception as error:
                logger.warning("turn %s generation failed: %s", turn.turn_id, type(error).__name__)
                await self._finish(
                    turn,
                    TurnOutcome(
                        "failed",
                        "".join(parts),
                        self._now(),
                        error_code="provider_error",
                        sources=_unvalidated(supplied),
                    ),
                    answer,
                )
                ended = True
                answer.ended("failed", "provider_error")
                yield Failed("failed", "provider_error", RETRY_MESSAGE, True)
                return
            text: str = "".join(parts)
            input_tokens: int | None = None if usage is None else usage["input_tokens"]
            output_tokens: int | None = None if usage is None else usage["output_tokens"]
            # A reasoning model can spend its whole output budget before writing anything, and
            # an answer cut off by the limit may lack its citations: neither is a complete answer.
            unfinished: Failed | None = None
            if not text.strip():
                unfinished = Failed("failed", "empty_answer", RETRY_MESSAGE, True)
            elif finish_reason == "length":
                unfinished = Failed("interrupted", "length_limit", LENGTH_LIMIT_MESSAGE, True)
            if unfinished is not None:
                await self._finish(
                    turn,
                    TurnOutcome(
                        unfinished.status,
                        text,
                        self._now(),
                        error_code=unfinished.code,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        sources=_unvalidated(supplied),
                    ),
                    answer,
                )
                ended = True
                answer.ended(unfinished.status, unfinished.code)
                logger.warning(
                    "turn %s ended without a complete answer: %s", turn.turn_id, unfinished.code
                )
                yield unfinished
                return
            result: CitationResult = await self._with_selected_quotes(
                turn,
                text,
                validate_citations(text, labelled),
                passage_sentences,
                question_vector,
                answer,
            )
            await self._finish(
                turn,
                TurnOutcome(
                    "complete",
                    text,
                    self._now(),
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    sources=result.sources,
                ),
                answer,
            )
            ended = True
            answer.ended("complete")
            logger.info(
                "turn %s complete with %d sources and %d invalid citation labels",
                turn.turn_id,
                len(result.sources),
                len(result.invalid_labels),
            )
            yield SourcesFinal(result)
            yield Done(input_tokens, output_tokens)
        except Exception as error:
            if ended:
                raise
            logger.warning("turn %s failed: %s", turn.turn_id, type(error).__name__)
            await self._finish(
                turn,
                TurnOutcome(
                    "failed",
                    "".join(parts),
                    self._now(),
                    error_code="internal_error",
                    sources=_unvalidated(supplied),
                ),
                answer,
            )
            ended = True
            answer.ended("failed", "internal_error")
            yield Failed("failed", "internal_error", RETRY_MESSAGE, True)
        finally:
            try:
                if passage_sentences is not None:
                    passage_sentences.cancel()
                if not ended:
                    await self._store_interrupted(
                        turn, "".join(parts), _unvalidated(supplied), answer
                    )
            finally:
                answer.finish()

    async def _with_selected_quotes(
        self,
        turn: _StartedTurn,
        text: str,
        result: CitationResult,
        passage_sentences: Awaitable[dict[str, PassageSentences]],
        question_vector: list[float],
        answer: _AnswerTelemetry,
    ) -> CitationResult:
        with answer.child("qa.select_quotes") as span:
            try:
                sources: list[Citation] = await select_quotes(
                    text,
                    result.sources,
                    passage_sentences=passage_sentences,
                    question_vector=question_vector,
                    embedder=self._container.embedder,
                    timeout_seconds=QUOTE_SELECTION_TIMEOUT_SECONDS,
                )
            except Exception as error:
                # Quotes are a convenience: the answer completes with passage-start quotes.
                answer.quotes_selected(
                    span, "timeout" if isinstance(error, TimeoutError) else "fallback"
                )
                logger.warning(
                    "turn %s kept passage-start quotes: %s", turn.turn_id, type(error).__name__
                )
                return result
            answer.quotes_selected(span, "selected")
        return replace(result, sources=sources)

    async def _retrieve(
        self, turn: _StartedTurn, answer: _AnswerTelemetry
    ) -> tuple[list[float], list[Evidence]]:
        with answer.child("qa.embed_query"):
            query_vector: list[float] = await self._container.embedder.embed_query(turn.question)
        with answer.retrieval() as span:
            async with owner_session(self._container.sessions, turn.owner) as session:
                candidates: list[Evidence] = await search_evidence(
                    session,
                    owner=turn.owner,
                    document_ids=turn.document_ids,
                    query_vector=query_vector,
                    embedding_config_id=self._container.embedding_config_id,
                )
            selected: list[Evidence] = select_evidence(
                candidates, threshold=self._container.settings.evidence_threshold
            )
            _describe_retrieval(span, candidates, selected)
        return query_vector, selected

    def _now(self) -> datetime:
        return self._container.clock()

    async def _finish(
        self, turn: _StartedTurn, outcome: TurnOutcome, answer: _AnswerTelemetry
    ) -> bool:
        with answer.child("qa.store_turn"):
            async with owner_session(self._container.sessions, turn.owner) as session:
                return await finish_turn(session, turn.owner, turn.turn_id, outcome)

    async def _store_interrupted(
        self,
        turn: _StartedTurn,
        text: str,
        sources: Sequence[Citation],
        answer: _AnswerTelemetry,
    ) -> None:
        outcome: TurnOutcome = TurnOutcome("interrupted", text, self._now(), sources=sources)
        write: asyncio.Task[bool] = asyncio.ensure_future(self._finish(turn, outcome, answer))
        _pending_writes.add(write)
        write.add_done_callback(_pending_writes.discard)
        try:
            with anyio.CancelScope(shield=True):
                stored: bool = await asyncio.shield(write)
        except Exception as error:
            logger.error(
                "turn %s could not be stored as interrupted: %s",
                turn.turn_id,
                type(error).__name__,
            )
            return
        if stored:
            logger.info("turn %s interrupted", turn.turn_id)
