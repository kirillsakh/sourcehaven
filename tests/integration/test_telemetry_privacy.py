import logging
from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from pathlib import Path

import httpx
import pytest
from langchain_core.language_models import BaseChatModel

from sourcehaven.api.deps import SESSION_COOKIE
from sourcehaven.composition import ContainerOverrides
from sourcehaven.domain.models import ExtractedSource
from sourcehaven.generation.fake import ScriptedChatModel
from sourcehaven.ingestion.pdf import PdfAdapter
from sourcehaven.telemetry.logs import QUIET_HTTP_LOGGERS, JsonFormatter
from sourcehaven.worker.runner import run_once
from tests.support.app import ApiClient, ApiClientFactory
from tests.support.db import TestDatabaseUrls
from tests.support.jobs import retire_all_jobs
from tests.support.streaming import SseEvent
from tests.support.telemetry import CapturedTelemetry
from tests.support.visitors import FIXTURE_DOCUMENTS, Visitor

pytestmark = pytest.mark.integration

MARKERS: dict[str, str] = {
    "question": "PRIVACY-QUESTION-5d1e",
    "answer": "PRIVACY-ANSWER-8c2f",
    "filename": "PRIVACY-FILENAME-3a7b",
    "document": "warranty period is 24 months",
    "second_document": "ALPHA-7731",
    "client_ip": "203.0.113.77",
    "user_agent": "PRIVACY-AGENT-61b0",
    "parser": "PRIVACY-PARSER-0f4c",
    "provider": "scripted failure",
}
QUERY_MARKER: str = "PRIVACY-QUERY-91aa"
CLIENT_ADDRESS: tuple[str, int] = (MARKERS["client_ip"], 4711)

# Names that must appear in the collected signals. They prove that every step was captured, so a
# collection that silently stopped gathering something cannot make the privacy check pass.
EXPECTED_IN_EXPORT: tuple[str, ...] = (
    "POST /api/documents",
    "POST /api/conversations/{conversation_id}/turns",
    "GET /api/conversations/{conversation_id}",
    "ingest.job",
    "ingest.parse",
    "ingest.embed",
    "qa.answer",
    "qa.generate",
    "sourcehaven.answers",
    "sourcehaven.ingestion.jobs",
    "http.server.request.duration",
    "sourcehaven-api",
    '"message": "request"',
    "raised ValueError",
    '"trace_id"',
)


class SwitchableAdapter:
    """Parses PDFs like the real adapter until told to fail with a marked message."""

    def __init__(self) -> None:
        self.failure: str | None = None
        self._real: PdfAdapter = PdfAdapter()

    def extract(self, path: Path, *, max_pages: int) -> ExtractedSource:
        if self.failure is not None:
            raise ValueError(self.failure)
        return self._real.extract(path, max_pages=max_pages)


class LogCollector(logging.Handler):
    """Formats every record as the application does, on the emitting thread inside its span."""

    def __init__(self, formatter: logging.Formatter) -> None:
        super().__init__(level=logging.DEBUG)
        self.setFormatter(formatter)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@contextmanager
def _collected_logs(environment: str) -> Iterator[LogCollector]:
    collector: LogCollector = LogCollector(
        JsonFormatter(service="sourcehaven-api", environment=environment)
    )
    root: logging.Logger = logging.getLogger()
    previous_levels: dict[logging.Logger, int] = {
        logger: logger.level
        for logger in [root, *(logging.getLogger(name) for name in QUIET_HTTP_LOGGERS)]
    }
    root.addHandler(collector)
    # What `configure_logging` sets in the running application. It also quiets the HTTP clients,
    # whose INFO lines would otherwise log this test client's own requests, query string included.
    root.setLevel(logging.INFO)
    for name in QUIET_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        yield collector
    finally:
        root.removeHandler(collector)
        for logger, level in previous_levels.items():
            logger.setLevel(level)


def _everything_exported(captured: CapturedTelemetry, logs: LogCollector) -> str:
    """Every span, metric and log line as text: names, attributes, events, links, resources."""
    spans: list[str] = [span.to_json(indent=None) for span in captured.spans.get_finished_spans()]
    metrics: str = (
        data.to_json(indent=None) if (data := captured.metrics.get_metrics_data()) else ""
    )
    return "\n".join([*spans, metrics, *logs.lines])


def _document_text(name: str) -> str:
    source: ExtractedSource = PdfAdapter().extract(FIXTURE_DOCUMENTS / name, max_pages=300)
    return " ".join(page.text for page in source.pages)


async def _upload_and_run_worker(visitor: Visitor, data: bytes, name: str) -> str:
    response: httpx.Response = await visitor.upload_bytes(name, data)
    assert response.status_code in (200, 202), response.text
    while await run_once(visitor.container):
        pass
    document_id: str = response.json()["id"]
    return document_id


async def test_no_content_or_identity_reaches_any_signal(
    make_api_client: ApiClientFactory,
    database_urls: TestDatabaseUrls,
    captured_telemetry: CapturedTelemetry,
) -> None:
    assert MARKERS["document"] in _document_text("facts_small_en.pdf")
    assert MARKERS["second_document"] in _document_text("visitor_x_en.pdf")
    await retire_all_jobs(database_urls.maintenance)
    adapter: SwitchableAdapter = SwitchableAdapter()
    model: ScriptedChatModel = ScriptedChatModel(script=[f"{MARKERS['answer']} ", "[S1]"])
    chat_model: BaseChatModel = model
    question: str = f"{MARKERS['question']} How long is the guarantee?"

    async with AsyncExitStack() as stack:
        logs: LogCollector = stack.enter_context(_collected_logs("test"))
        client: ApiClient = await stack.enter_async_context(
            make_api_client(
                overrides=ContainerOverrides(source_adapter=adapter, chat_model=chat_model),
                telemetry=captured_telemetry.telemetry,
                client_address=CLIENT_ADDRESS,
            )
        )
        client.headers["user-agent"] = MARKERS["user_agent"]
        assert (await client.post("/api/session", json={})).status_code == 200
        visitor: Visitor = Visitor(client)
        session_cookie: str = client.cookies[SESSION_COOKIE]
        assert session_cookie

        data: bytes = (FIXTURE_DOCUMENTS / "facts_small_en.pdf").read_bytes()
        document_id: str = await _upload_and_run_worker(visitor, data, f"{MARKERS['filename']}.pdf")
        assert (await visitor.document(document_id))["state"] == "ready"

        await visitor.start_conversation()
        complete: list[SseEvent] = await visitor.ask(question, [document_id])
        assert complete[-1].name == "done"
        assert MARKERS["answer"] in str(complete)

        model.fail_after = 1
        failed: list[SseEvent] = await visitor.ask(question, [document_id])
        assert failed[-1].name == "error"
        model.fail_after = None

        adapter.failure = MARKERS["parser"]
        second: bytes = (FIXTURE_DOCUMENTS / "visitor_x_en.pdf").read_bytes()
        second_id: str = await _upload_and_run_worker(
            visitor, second, f"{MARKERS['filename']}-second.pdf"
        )
        assert (await visitor.document(second_id))["state"] != "ready"

        conversation_id: str | None = visitor.conversation_id
        assert conversation_id is not None
        query_response: httpx.Response = await client.get(
            f"/api/conversations/{conversation_id}", params={"q": QUERY_MARKER}
        )
        assert query_response.status_code == 200
        assert (await client.get("/api/documents")).status_code == 200

    blob: str = _everything_exported(captured_telemetry, logs)
    for expected in EXPECTED_IN_EXPORT:
        assert expected in blob, f"collection is missing {expected!r}"
    for kind, marker in MARKERS.items():
        assert marker not in blob, kind
    assert QUERY_MARKER not in blob
    assert session_cookie not in blob
