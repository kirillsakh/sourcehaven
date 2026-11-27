import asyncio
import logging
from dataclasses import dataclass

from opentelemetry.metrics import CallbackOptions, Meter, Observation
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from sourcehaven.composition import AppContainer
from sourcehaven.storage.db import system_session
from sourcehaven.worker.waiting import wait_or_stop

logger: logging.Logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueueSnapshot:
    """How many ingestion jobs wait or run, across all owners, and how long the oldest has lived."""

    queued: int
    running: int
    oldest_age_seconds: float


async def read_queue_snapshot(container: AppContainer) -> QueueSnapshot:
    """Count the waiting (queued or retrying) and running jobs through the stats function.

    The function returns counts and ages only, so no job id or owner reaches the caller.
    """
    session: AsyncSession
    async with system_session(container.sessions) as session:
        rows: list[Row[tuple[object, ...]]] = list(
            (
                await session.execute(
                    text(
                        "SELECT state, jobs, oldest_age_seconds"
                        " FROM sourcehaven_ingestion_queue_stats(:now)"
                    ),
                    {"now": container.clock()},
                )
            ).all()
        )
    jobs: dict[str, int] = {row.state: row.jobs for row in rows}
    return QueueSnapshot(
        queued=jobs.get("queued", 0),
        running=jobs.get("running", 0),
        oldest_age_seconds=max((row.oldest_age_seconds for row in rows), default=0.0),
    )


class QueueGauges:
    """Observable gauges that report the latest snapshot `sample_queue` stored.

    The callbacks run on the metric reader's thread, so they only read `latest` and never touch
    the database.
    """

    def __init__(self, meter: Meter) -> None:
        self.latest: QueueSnapshot | None = None
        meter.create_observable_gauge(
            "sourcehaven.ingestion.queue.depth", callbacks=[self._depth], unit="{job}"
        )
        meter.create_observable_gauge(
            "sourcehaven.ingestion.queue.oldest_age", callbacks=[self._oldest_age], unit="s"
        )

    def _depth(self, options: CallbackOptions) -> list[Observation]:
        snapshot: QueueSnapshot | None = self.latest
        if snapshot is None:
            return []
        return [
            Observation(snapshot.queued, {"state": "queued"}),
            Observation(snapshot.running, {"state": "running"}),
        ]

    def _oldest_age(self, options: CallbackOptions) -> list[Observation]:
        snapshot: QueueSnapshot | None = self.latest
        if snapshot is None:
            return []
        return [Observation(snapshot.oldest_age_seconds)]


async def sample_queue(
    container: AppContainer,
    gauges: QueueGauges,
    *,
    stop: asyncio.Event,
    interval_seconds: float = 15.0,
) -> None:
    """Refresh `gauges` every `interval_seconds` until `stop` is set.

    A failed read clears the gauges, so that a database outage shows as missing data instead of
    a stale number, and the loop continues. Only the exception class is logged. The gauges are
    cleared when the loop ends, whether through `stop` or cancellation.
    """
    try:
        while not stop.is_set():
            try:
                gauges.latest = await read_queue_snapshot(container)
            except Exception as error:
                gauges.latest = None
                logger.warning("reading the ingestion queue raised %s", type(error).__name__)
            await wait_or_stop(stop, interval_seconds)
    finally:
        # The final metric flush at shutdown runs after sampling has stopped; it must not export
        # a snapshot that is no longer being refreshed.
        gauges.latest = None
