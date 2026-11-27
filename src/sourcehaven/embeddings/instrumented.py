import time
from collections.abc import Sequence
from typing import Literal

import httpx

from sourcehaven.embeddings.config import EmbeddingConfig
from sourcehaven.embeddings.protocol import Embedder, EmbedderUnavailable
from sourcehaven.telemetry.instruments import Instruments

type EmbeddingKind = Literal["query", "documents"]


class InstrumentedEmbedder:
    """Embedder that measures every call and counts failures, then delegates to `inner`.

    Errors are re-raised unchanged. `config` and `check_ready` are delegated without metrics.
    """

    def __init__(self, inner: Embedder, instruments: Instruments) -> None:
        self._inner: Embedder = inner
        self._instruments: Instruments = instruments

    @property
    def config(self) -> EmbeddingConfig:
        return self._inner.config

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        started: float = time.perf_counter()
        try:
            return await self._inner.embed_documents(texts)
        except Exception as error:
            self._count_error("documents", error)
            raise
        finally:
            self._record_duration("documents", started)

    async def embed_query(self, text: str) -> list[float]:
        started: float = time.perf_counter()
        try:
            return await self._inner.embed_query(text)
        except Exception as error:
            self._count_error("query", error)
            raise
        finally:
            self._record_duration("query", started)

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        started: float = time.perf_counter()
        try:
            return await self._inner.embed_queries(texts)
        except Exception as error:
            self._count_error("query", error)
            raise
        finally:
            self._record_duration("query", started)

    async def check_ready(self) -> None:
        await self._inner.check_ready()

    def _record_duration(self, kind: EmbeddingKind, started: float) -> None:
        self._instruments.embedding_duration.record(time.perf_counter() - started, {"kind": kind})

    def _count_error(self, kind: EmbeddingKind, error: Exception) -> None:
        if isinstance(error, EmbedderUnavailable):
            self._instruments.embedding_errors.add(1, {"kind": kind, "error": "unavailable"})
        elif isinstance(error, httpx.HTTPStatusError):
            self._instruments.embedding_errors.add(1, {"kind": kind, "error": "rejected"})
