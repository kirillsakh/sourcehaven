from dataclasses import dataclass
from typing import Final

from opentelemetry.metrics import Counter, Histogram, Meter, UpDownCounter

# The SDK's default histogram buckets are made for milliseconds; every duration here is in seconds.
SECONDS_BUCKETS: Final[tuple[float, ...]] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    20.0,
    30.0,
    60.0,
    120.0,
    300.0,
)


@dataclass(frozen=True)
class Instruments:
    """The application's metric instruments; labels come only from small fixed sets."""

    answer_time_to_first_token: Histogram
    answer_duration: Histogram
    answers: Counter
    llm_tokens: Counter
    retrieval_duration: Histogram
    quote_selections: Counter
    embedding_duration: Histogram
    embedding_errors: Counter
    ingestion_jobs: Counter
    ingestion_stage_duration: Histogram
    streams_active: UpDownCounter


def _seconds_histogram(meter: Meter, name: str) -> Histogram:
    return meter.create_histogram(
        name, unit="s", explicit_bucket_boundaries_advisory=SECONDS_BUCKETS
    )


def create_instruments(meter: Meter) -> Instruments:
    return Instruments(
        answer_time_to_first_token=_seconds_histogram(
            meter, "sourcehaven.answer.time_to_first_token"
        ),
        answer_duration=_seconds_histogram(meter, "sourcehaven.answer.duration"),
        answers=meter.create_counter("sourcehaven.answers", unit="{answer}"),
        llm_tokens=meter.create_counter("sourcehaven.llm.tokens", unit="{token}"),
        retrieval_duration=_seconds_histogram(meter, "sourcehaven.retrieval.duration"),
        quote_selections=meter.create_counter("sourcehaven.quotes.selection", unit="{selection}"),
        embedding_duration=_seconds_histogram(meter, "sourcehaven.embedding.duration"),
        embedding_errors=meter.create_counter("sourcehaven.embedding.errors", unit="{error}"),
        ingestion_jobs=meter.create_counter("sourcehaven.ingestion.jobs", unit="{job}"),
        ingestion_stage_duration=_seconds_histogram(meter, "sourcehaven.ingestion.stage.duration"),
        streams_active=meter.create_up_down_counter("sourcehaven.streams.active", unit="{stream}"),
    )
