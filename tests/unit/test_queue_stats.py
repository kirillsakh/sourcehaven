import asyncio
import logging
from collections.abc import Sequence
from typing import cast

import pytest
from opentelemetry.sdk.metrics.export import DataPointT, NumberDataPoint

from sourcehaven.composition import AppContainer
from sourcehaven.worker import queue_stats
from sourcehaven.worker.queue_stats import QueueGauges, QueueSnapshot, sample_queue
from tests.support.telemetry import CapturedTelemetry
from tests.support.waiting import eventually

DEPTH: str = "sourcehaven.ingestion.queue.depth"
OLDEST_AGE: str = "sourcehaven.ingestion.queue.oldest_age"


def _depths(captured: CapturedTelemetry) -> dict[str, float]:
    depths: dict[str, float] = {}
    for point in captured.points(DEPTH):
        assert isinstance(point, NumberDataPoint) and point.attributes is not None
        depths[str(point.attributes["state"])] = point.value
    return depths


def _values(points: Sequence[DataPointT]) -> list[float]:
    return [point.value for point in points if isinstance(point, NumberDataPoint)]


def _container() -> AppContainer:
    # The sampler only hands the container to `read_queue_snapshot`, which each test replaces.
    return cast(AppContainer, object())


def test_gauges_report_the_latest_snapshot(captured_telemetry: CapturedTelemetry) -> None:
    gauges: QueueGauges = QueueGauges(captured_telemetry.telemetry.meter)
    gauges.latest = QueueSnapshot(queued=2, running=1, oldest_age_seconds=42.0)
    assert _depths(captured_telemetry) == {"queued": 2, "running": 1}
    assert _values(captured_telemetry.points(OLDEST_AGE)) == [42.0]


def test_gauges_report_nothing_without_a_snapshot(captured_telemetry: CapturedTelemetry) -> None:
    gauges: QueueGauges = QueueGauges(captured_telemetry.telemetry.meter)
    assert gauges.latest is None
    assert captured_telemetry.points(DEPTH) == []
    assert captured_telemetry.points(OLDEST_AGE) == []


async def test_sampler_failure_clears_the_gauges(
    monkeypatch: pytest.MonkeyPatch,
    captured_telemetry: CapturedTelemetry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    snapshot: QueueSnapshot = QueueSnapshot(queued=1, running=0, oldest_age_seconds=3.0)
    reads: list[None] = []
    outage: asyncio.Event = asyncio.Event()

    async def fake_read(container: AppContainer) -> QueueSnapshot:
        reads.append(None)
        if len(reads) == 1:
            return snapshot
        await outage.wait()
        raise OSError("connection refused: secret-host")

    async def latest() -> QueueSnapshot | None:
        return gauges.latest

    monkeypatch.setattr(queue_stats, "read_queue_snapshot", fake_read)
    gauges: QueueGauges = QueueGauges(captured_telemetry.telemetry.meter)
    stop: asyncio.Event = asyncio.Event()
    caplog.set_level(logging.WARNING, logger=queue_stats.logger.name)
    task: asyncio.Task[None] = asyncio.create_task(
        sample_queue(_container(), gauges, stop=stop, interval_seconds=0.01)
    )
    try:
        assert await eventually(latest, until=lambda value: value is not None) == snapshot
        outage.set()
        await eventually(latest, until=lambda value: value is None)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=2)
    messages: list[str] = [record.getMessage() for record in caplog.records]
    assert any("OSError" in message for message in messages)
    assert not any("secret-host" in message for message in messages)


async def test_sampler_stops_with_the_worker(
    monkeypatch: pytest.MonkeyPatch, captured_telemetry: CapturedTelemetry
) -> None:
    async def fake_read(container: AppContainer) -> QueueSnapshot:
        return QueueSnapshot(queued=0, running=0, oldest_age_seconds=0.0)

    monkeypatch.setattr(queue_stats, "read_queue_snapshot", fake_read)
    gauges: QueueGauges = QueueGauges(captured_telemetry.telemetry.meter)
    stop: asyncio.Event = asyncio.Event()
    task: asyncio.Task[None] = asyncio.create_task(
        sample_queue(_container(), gauges, stop=stop, interval_seconds=60)
    )
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=0.5)


async def test_gauges_report_nothing_after_the_sampler_stops(
    monkeypatch: pytest.MonkeyPatch, captured_telemetry: CapturedTelemetry
) -> None:
    async def fake_read(container: AppContainer) -> QueueSnapshot:
        return QueueSnapshot(queued=2, running=1, oldest_age_seconds=9.0)

    async def latest() -> QueueSnapshot | None:
        return gauges.latest

    monkeypatch.setattr(queue_stats, "read_queue_snapshot", fake_read)
    gauges: QueueGauges = QueueGauges(captured_telemetry.telemetry.meter)
    stop: asyncio.Event = asyncio.Event()
    task: asyncio.Task[None] = asyncio.create_task(
        sample_queue(_container(), gauges, stop=stop, interval_seconds=60)
    )
    await eventually(latest, until=lambda value: value is not None)
    assert _depths(captured_telemetry) == {"queued": 2, "running": 1}
    stop.set()
    await asyncio.wait_for(task, timeout=0.5)
    assert gauges.latest is None
    assert captured_telemetry.points(DEPTH) == []
    assert captured_telemetry.points(OLDEST_AGE) == []


async def test_gauges_report_nothing_after_the_sampler_is_cancelled(
    monkeypatch: pytest.MonkeyPatch, captured_telemetry: CapturedTelemetry
) -> None:
    async def fake_read(container: AppContainer) -> QueueSnapshot:
        return QueueSnapshot(queued=2, running=1, oldest_age_seconds=9.0)

    async def latest() -> QueueSnapshot | None:
        return gauges.latest

    monkeypatch.setattr(queue_stats, "read_queue_snapshot", fake_read)
    gauges: QueueGauges = QueueGauges(captured_telemetry.telemetry.meter)
    task: asyncio.Task[None] = asyncio.create_task(
        sample_queue(_container(), gauges, stop=asyncio.Event(), interval_seconds=60)
    )
    await eventually(latest, until=lambda value: value is not None)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gauges.latest is None
    assert captured_telemetry.points(DEPTH) == []
