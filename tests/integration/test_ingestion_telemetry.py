import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from opentelemetry.sdk.metrics.export import HistogramDataPoint, NumberDataPoint
from opentelemetry.sdk.trace import ReadableSpan
from sqlalchemy import Result, Row, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sourcehaven.composition import ContainerOverrides, build_ingestion_pipeline
from sourcehaven.ingestion.pipeline import JOB_LEASE, ClaimedJob
from sourcehaven.storage.db import system_session
from sourcehaven.worker.queue_stats import QueueSnapshot, read_queue_snapshot
from sourcehaven.worker.runner import claim_job, run_once, run_worker
from tests.support.clock import FakeClock
from tests.support.db import TestDatabaseUrls
from tests.support.embeddings import FailingEmbedder
from tests.support.jobs import retire_all_jobs
from tests.support.telemetry import CapturedTelemetry
from tests.support.visitors import Visitor, VisitorFactory
from tests.support.waiting import eventually

pytestmark = pytest.mark.integration

JOBS: str = "sourcehaven.ingestion.jobs"
STAGE_DURATION: str = "sourcehaven.ingestion.stage.duration"
STAGE_SPANS: tuple[str, ...] = (
    "ingest.parse",
    "ingest.split",
    "ingest.embed",
    "ingest.publish",
)


@pytest.fixture(autouse=True)
async def no_leftover_jobs(database_urls: TestDatabaseUrls) -> None:
    await retire_all_jobs(database_urls.maintenance)


def _job_counts(captured: CapturedTelemetry) -> dict[tuple[str, str], float]:
    counts: dict[tuple[str, str], float] = {}
    for point in captured.points(JOBS):
        assert isinstance(point, NumberDataPoint) and point.attributes is not None
        counts[(str(point.attributes["outcome"]), str(point.attributes["error_code"]))] = (
            point.value
        )
    return counts


def _stages_with_points(captured: CapturedTelemetry) -> set[str]:
    stages: set[str] = set()
    for point in captured.points(STAGE_DURATION):
        assert isinstance(point, HistogramDataPoint) and point.attributes is not None
        assert point.count > 0
        stages.add(str(point.attributes["stage"]))
    return stages


def _positive_int(span: ReadableSpan, key: str) -> bool:
    value: object = (span.attributes or {})[key]
    return isinstance(value, int) and value > 0


async def _visitor(
    make_visitor: VisitorFactory,
    captured: CapturedTelemetry,
    overrides: ContainerOverrides | None = None,
) -> Visitor:
    return await make_visitor(overrides=overrides, telemetry=captured.telemetry)


async def test_successful_job_is_one_trace_with_its_stages(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor: Visitor = await _visitor(make_visitor, captured_telemetry)
    document_id: str = (await visitor.upload("facts_small_en.pdf")).json()["id"]
    captured_telemetry.spans.clear()
    assert await run_once(visitor.container) is True

    job: ReadableSpan = captured_telemetry.one("ingest.job")
    assert job.parent is None
    assert job.context is not None
    attributes: dict[str, object] = dict(job.attributes or {})
    assert attributes["sourcehaven.document.id"] == document_id
    assert attributes["sourcehaven.job.attempt"] == 1
    assert attributes["sourcehaven.job.outcome"] == "succeeded"
    assert "sourcehaven.error.code" not in attributes
    for name in STAGE_SPANS:
        spans: list[ReadableSpan] = captured_telemetry.finished(name)
        assert spans, name
        for span in spans:
            assert span.context is not None
            assert span.context.trace_id == job.context.trace_id
            assert span.parent is not None
            assert span.parent.span_id == job.context.span_id
    assert _positive_int(captured_telemetry.one("ingest.parse"), "sourcehaven.pages")
    assert _positive_int(captured_telemetry.one("ingest.split"), "sourcehaven.passages")
    for span in captured_telemetry.finished("ingest.embed"):
        assert _positive_int(span, "sourcehaven.batch.size")
    assert _job_counts(captured_telemetry) == {("succeeded", "none"): 1}
    assert _stages_with_points(captured_telemetry) == {"parse", "split", "embed", "publish"}
    statements: list[ReadableSpan] = [
        span
        for span in captured_telemetry.spans.get_finished_spans()
        if span.context is not None
        and span.context.trace_id == job.context.trace_id
        and span.name not in {"ingest.job", *STAGE_SPANS}
    ]
    assert statements, "the job's database statements should nest under it"


async def test_empty_pdf_counts_as_failed_empty(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor: Visitor = await _visitor(make_visitor, captured_telemetry)
    await visitor.upload("blank_pages.pdf")
    await run_once(visitor.container)

    attributes: dict[str, object] = dict(captured_telemetry.one("ingest.job").attributes or {})
    assert attributes["sourcehaven.job.outcome"] == "failed"
    assert attributes["sourcehaven.error.code"] == "empty"
    assert _job_counts(captured_telemetry) == {("failed", "empty"): 1}


async def test_embedding_outage_counts_as_retry(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    clock: FakeClock = FakeClock(datetime(2026, 11, 20, tzinfo=UTC))
    visitor: Visitor = await _visitor(
        make_visitor,
        captured_telemetry,
        ContainerOverrides(embedder=FailingEmbedder(), clock=clock),
    )
    await visitor.upload("facts_small_en.pdf")
    clock.advance(timedelta(0))
    assert await run_once(visitor.container) is True

    attributes: dict[str, object] = dict(captured_telemetry.one("ingest.job").attributes or {})
    assert attributes["sourcehaven.job.outcome"] == "retry"
    assert attributes["sourcehaven.error.code"] == "embedding_unavailable"
    assert _job_counts(captured_telemetry) == {("retry", "embedding_unavailable"): 1}


async def test_job_claimed_too_often_counts_as_failed_internal(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    clock: FakeClock = FakeClock(datetime(2026, 11, 20, tzinfo=UTC))
    visitor: Visitor = await _visitor(
        make_visitor, captured_telemetry, ContainerOverrides(clock=clock)
    )
    await visitor.upload("facts_small_en.pdf")
    for _ in range(3):  # each claim stands for a worker that crashed while holding the job
        assert await claim_job(visitor.container) is not None
        clock.advance(JOB_LEASE + timedelta(seconds=1))
    assert await run_once(visitor.container) is True

    assert _job_counts(captured_telemetry) == {("failed", "internal"): 1}
    assert captured_telemetry.finished("ingest.parse") == []


async def test_job_that_is_not_running_counts_nothing(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor: Visitor = await _visitor(make_visitor, captured_telemetry)
    await visitor.upload("facts_small_en.pdf")
    job: ClaimedJob | None = await claim_job(visitor.container)
    assert job is not None
    await build_ingestion_pipeline(visitor.container).process(job)
    await build_ingestion_pipeline(visitor.container).process(job)

    assert _job_counts(captured_telemetry) == {("succeeded", "none"): 1}


async def test_worker_samples_the_queue_while_it_runs(
    make_visitor: VisitorFactory, captured_telemetry: CapturedTelemetry
) -> None:
    visitor: Visitor = await _visitor(make_visitor, captured_telemetry)
    stop: asyncio.Event = asyncio.Event()
    worker: asyncio.Task[None] = asyncio.create_task(
        run_worker(visitor.container, poll_seconds=0.01, stop=stop)
    )

    async def depth_states() -> set[str]:
        states: set[str] = set()
        for point in captured_telemetry.points("sourcehaven.ingestion.queue.depth"):
            assert isinstance(point, NumberDataPoint) and point.attributes is not None
            states.add(str(point.attributes["state"]))
        return states

    try:
        assert await eventually(depth_states, until=bool) == {"queued", "running"}
    finally:
        stop.set()
        async with asyncio.timeout(5):
            await worker


async def test_queue_snapshot_counts_waiting_jobs_without_ids(visitor: Visitor) -> None:
    await visitor.upload("facts_small_en.pdf")
    waiting: QueueSnapshot = await read_queue_snapshot(visitor.container)
    assert waiting.queued == 1 and waiting.running == 0
    assert waiting.oldest_age_seconds >= 0

    await run_once(visitor.container)
    done: QueueSnapshot = await read_queue_snapshot(visitor.container)
    assert done.queued == 0 and done.running == 0


async def test_queue_stats_function_returns_only_counts(
    app_sessions: async_sessionmaker[AsyncSession],
) -> None:
    session: AsyncSession
    async with system_session(app_sessions) as session:
        result: Result[Any] = await session.execute(
            text("SELECT * FROM sourcehaven_ingestion_queue_stats(now())")
        )
        rows: Sequence[Row[Any]] = result.all()
        columns: list[str] = list(result.keys())
    assert columns == ["state", "jobs", "oldest_age_seconds"]
    assert sorted(row.state for row in rows) == ["queued", "running"]
