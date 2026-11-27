# Observability Stage 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stage 1 of the observability design: the app emits privacy-safe OpenTelemetry traces and
metrics and JSON logs, and one Compose overlay starts Alloy and `otel-lgtm` with the shared
dashboards and alert rules, so the §7 demo path works locally. The production monitoring stack
is written and run once locally, but not deployed.

**Architecture:** A `sourcehaven.telemetry` package builds the providers, one per process, and
passes them explicitly. The composition root and the CLI start telemetry; `create_app`, the
container, `QAService`, the ingestion pipeline and the worker get it through `AppContainer`. The
global OpenTelemetry providers are never set, so tests inject in-memory exporters per app. Spans
leave the process only through an exporter wrapper that rebuilds each span from an attribute
allowlist. Metric views limit the attributes of the instrumentation library's HTTP metrics. Logs
are JSON on stdout; Alloy collects them from Docker. Everything under `deploy/observability/` is
configuration that a script validates with the tools' pinned images.

**Tech Stack:** OpenTelemetry Python API/SDK 1.45.2, OTLP/HTTP exporter, FastAPI and httpx
instrumentations 0.66b2. Grafana Alloy, `grafana/otel-lgtm`, Prometheus, Loki, Tempo and Grafana
(versions pinned in Task 10). Compose for Docker Engine 20.10 / Compose v2.10.

**Spec:** `docs/superpowers/specs/2026-11-21-observability-design.md` (approved 2026-11-27).
Read it before any task. Section references below (§) point into it. The parent design is
`docs/superpowers/specs/2026-11-19-sourcehaven-design.md`.

## Facts verified while planning (2026-11-27)

These change or settle points the spec marked [U]. Each was checked against the published
wheels, the project's `uv.lock` and `.venv`, and the upstream repositories.

- **Python 3.14:** `opentelemetry-api`, `-sdk` and `-exporter-otlp-proto-http` 1.45.2 and the
  `-instrumentation-fastapi`/`-httpx` 0.66b2 packages declare `>=3.10`, carry the 3.14
  classifier and are pure Python. The api, sdk, exporter, fastapi and httpx packages ship `py.typed`.
- **No SQLAlchemy instrumentation package.** `opentelemetry-instrumentation-sqlalchemy` 0.66b2
  declares `sqlalchemy >=1.0.0, <2.1.0`, and the lock has SQLAlchemy 2.1.9. Against an
  unsupported version, `instrument()` only logs an error and returns. Forcing it with
  `skip_dep_check=True` would run an untested combination. **Plan ruling:** a small
  statement-span listener of our own on SQLAlchemy's cursor events (Task 5) replaces the package.
  It records the statement with placeholders and no parameters, which is exactly what §5 allows.
- **openai uses `httpx2`.** `openai` 3.55.1 imports `httpx2` (`openai/_base_client.py:37`), so
  `HTTPXClientInstrumentor` alone would not see OpenAI calls. Task 4 also instruments with the
  httpx instrumentation's `HTTPX2ClientInstrumentor`, and Task 1 checks that it can be imported.
  TEI calls go through `httpx`.
- **HTTP semantic conventions:** without `OTEL_SEMCONV_STABILITY_OPT_IN=http` the
  instrumentations emit the old names (`http.server.duration` in ms, `http.url`, `net.peer.ip`).
  The app sets the opt-in itself before instrumenting (Task 1). With it, the server metric is
  `http.server.request.duration` in seconds, with `http.route`, `http.request.method`,
  `http.response.status_code`, `error.type`, `url.scheme` and `network.protocol.version`.
- **The FastAPI instrumentation cannot be told to stop recording** `client.address`,
  `user_agent.original`, `url.path` or `url.query`. It re-sets them after the span starts, so
  only an export-side filter works (Task 2). `instrument_app` accepts `tracer_provider`,
  `meter_provider`, `excluded_urls` (regexes) and `exclude_spans=["receive", "send"]`. The latter
  drops one span per streamed chunk. The server span stays open until the streamed body is sent.
- **Redaction:** `on_end` sees a frozen `ReadableSpan`. The supported way is to wrap the exporter
  and rebuild each span with the public `ReadableSpan(...)` constructor. `record_exception`
  writes `exception.message` and `exception.stacktrace`, and the status description becomes
  `"{Type}: {message}"`. Both are redacted.
- **GenAI conventions** (Development status, now in `open-telemetry/semantic-conventions-genai`):
  `gen_ai.provider.name` replaces `gen_ai.system`. The other names are `gen_ai.operation.name`,
  `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` and
  `gen_ai.response.finish_reasons`. Time to first chunk is the span attribute
  `gen_ai.response.time_to_first_chunk` (s), not an event. The Python constants sit in a private,
  deprecated module, so the app defines its own.
- **Exemplars:** the SDK's default exemplar filter is `trace_based` (since 1.28), so histogram
  points recorded inside a sampled span carry exemplars.
- **Logging:** a `logging.Formatter` that reads `trace.get_current_span()` is enough;
  `opentelemetry-instrumentation-logging` is not needed. Records are formatted on the emitting
  thread (no `QueueHandler`), so the context is still current.

## Global Constraints

- CPython 3.14 through `uv run`. Never downgrade Python or a locked dependency to make a package
  fit. If a needed package does not install on 3.14, stop and report (spec §6.1).
- New runtime dependencies are exactly: `opentelemetry-api`, `opentelemetry-sdk`,
  `opentelemetry-exporter-otlp-proto-http` (`>=1.45.2`), `opentelemetry-instrumentation-fastapi`
  and `opentelemetry-instrumentation-httpx` (`>=0.66b2`). Nothing else: no OpenLLMetry or
  Traceloop, no SQLAlchemy or logging instrumentation (spec §2, verified facts above).
- Absolute imports only (`from sourcehaven.telemetry.setup import Telemetry`). Every parameter,
  return value, attribute, module constant and first local assignment is annotated. mypy strict
  passes over `src`, `tests`, `scripts`, `evals`. Google-style docstrings only where a caller
  needs a contract.
- Tests are pytest functions with plain asserts, offline, and make no paid calls. Tests that need
  Postgres are `@pytest.mark.integration` under `tests/integration/`. Config checks that need
  Docker run in CI and through `scripts/check-observability.sh`, never in pre-commit (spec §8).
- `SOURCEHAVEN_TELEMETRY_ENABLED` defaults to `false`. When it is off, no exporter, processor,
  middleware or instrumentation is created, and logs are still JSON (spec §6.1, §6.4).
- **Privacy (spec §5), applied to every signal:**
  - Never exported: document, passage, question, answer, quote or prompt text; filenames and
    display names; IP addresses; user agents; cookies or headers; SQL parameters; exception
    messages and stack traces.
  - Metric labels come only from small fixed sets. Ids appear in spans and logs only.
- **Telemetry must never harm the app (spec §1.3):**
  - Export is batched with bounded queues: `max_queue_size=2048` and an export timeout of 5 s.
  - Metrics are exported every 15 s.
  - Flushing at shutdown is bounded by `SHUTDOWN_TIMEOUT_SECONDS = 5.0`.
- **Compose files** use only features Docker Engine 20.10 / Compose v2.10 support: no
  `include:`, and no `depends_on` options beyond `condition`. Every image is pinned by version tag.
- **Published ports:** only Grafana's UI, and only on `127.0.0.1:3001`. OTLP, Prometheus, Loki,
  Tempo, TEI-metrics and Caddy-metrics ports are never published.
- **Shared and per-environment files:** the dashboards, alert rules, data-source UIDs and Alloy's
  collection file are shared by both environments. Only `export.local.alloy` and
  `export.production.alloy` differ (spec §4.2).
- **Before every commit:**
  - `uv run pre-commit run --all-files` passes. It needs the sandbox disabled.
  - Commit with the hook active. Never use `--no-verify`.
  - Messages are short imperative sentences in the style of the history ("Add batch query
    embedding"), with no AI attribution.
- **Branch and pushes:** work on branch `observability/stage-1`, created from
  `observability/design`. Ask the owner before any push, and never rent servers or contact paid
  services.
- **Running things locally:**
  - The sandbox must be disabled for Docker, local port binding and `uv run pytest -m integration`.
  - Integration tests need `docker compose -f compose.yaml -f compose.dev.yaml up -d db`.
  - Never prune Docker. Check the Docker VM's free disk before pulling the observability images.

## Review Focus

1. **The collector or monitoring server is unreachable or slow.** The answer streams as fast as
   without telemetry, and shutdown waits at most `SHUTDOWN_TIMEOUT_SECONDS` per provider. Pinned
   in Task 4 (`test_unreachable_collector_does_not_delay_the_answer`) and Task 1
   (`test_shutdown_is_bounded_when_the_collector_is_unreachable`).
2. **A stream that ends abnormally:**
   - Cases: the client disconnects mid-answer, the stream is closed before it is iterated, or the
     provider fails.
   - Expected: `qa.answer` still ends with the right outcome, `sourcehaven.streams.active`
     returns to 0, and no OpenTelemetry context leaks or fails to detach across a `yield`.
   - Pinned in Task 6 (`test_disconnect_ends_the_answer_span_as_interrupted`,
     `test_closing_an_unstarted_stream_ends_the_answer_span`) and in the unit test of
     `iterate_in_context`.
3. **Content inside exception messages:**
   - Cases: a parser or provider error whose message quotes the document or question.
   - Expected: it reaches no span attribute, event, status description or log line. Only the
     class name survives.
   - Pinned in Task 2 (exception events and status) and Task 3 (log `exc_info`). Task 8 drives it
     end to end with a failing adapter and a failing model.
4. **Requests that carry identifying data:**
   - Cases: a query string, an unknown path, a non-loopback client address, a user agent and the
     session cookie.
   - Expected: none of them appears in spans, metric labels or logs. An unmatched path creates no
     `http.route` label value.
   - Pinned in Task 2 (span allowlist and metric views) and Task 8 (end to end, with
     `client_address=("203.0.113.77", 4711)`).
5. **The queue sampler and a sick database:**
   - Cases: the queue-statistics query fails, or the worker is stopping.
   - Expected: the worker keeps processing jobs, the gauges report no value rather than a stale
     one, and the sampler stops with the worker's `stop` event without delaying shutdown.
   - Pinned in Task 7 (`test_sampler_failure_clears_the_gauges`,
     `test_sampler_stops_with_the_worker`).

---

## File structure

| File | Responsibility |
|---|---|
| `src/sourcehaven/telemetry/__init__.py` | Empty package marker |
| `src/sourcehaven/telemetry/setup.py` | `Telemetry`, `build_telemetry`, `disabled_telemetry`, resource, processors, readers, shutdown |
| `src/sourcehaven/telemetry/instruments.py` | `Instruments`: every metric instrument of spec §6.3, with names, units and buckets |
| `src/sourcehaven/telemetry/redaction.py` | `RedactingSpanExporter`, the attribute allowlist, `metric_views()` |
| `src/sourcehaven/telemetry/logs.py` | `JsonFormatter`, `configure_logging` |
| `src/sourcehaven/telemetry/database.py` | `instrument_engine`: statement spans from SQLAlchemy cursor events |
| `src/sourcehaven/telemetry/context.py` | `iterate_in_context`: run each step of an async iterator inside a span context |
| `src/sourcehaven/telemetry/genai.py` | GenAI attribute-name constants |
| `src/sourcehaven/embeddings/instrumented.py` | `InstrumentedEmbedder`: embedding duration and error metrics around any `Embedder` |
| `src/sourcehaven/api/request_context.py` | Pure-ASGI middleware: `X-Request-ID` header and one log line per request |
| `src/sourcehaven/worker/queue_stats.py` | Queue snapshot query, observable gauges, sampler loop |
| `src/sourcehaven/migrations/versions/0003_ingestion_queue_stats.py` | `sourcehaven_ingestion_queue_stats(timestamptz)` |
| `src/sourcehaven/migrations/versions/0004_monitor_role.py` | `sourcehaven_monitor` role with `pg_monitor` |
| `tests/support/telemetry.py` | `CapturedTelemetry`, `capture_telemetry()`, the `captured_telemetry` fixture |
| `compose.observability.yaml` | Local overlay: `alloy`, `otel-lgtm`, telemetry settings for `api`/`worker`, Caddy and TEI metrics |
| `deploy/Caddyfile.dev` | Gains an internal metrics listener |
| `deploy/observability/alloy/app-server/collect.alloy` | Shared app-server collection: OTLP, Docker logs, host, containers, Postgres, TEI, Caddy |
| `deploy/observability/alloy/app-server/export.local.alloy` | Local export: everything as OTLP to `otel-lgtm` |
| `deploy/observability/alloy/app-server/export.production.alloy` | Production export: remote write, Loki push, OTLP to Tempo |
| `deploy/observability/alloy/monitoring/monitoring.alloy` | Monitoring server: blackbox probes and self-monitoring |
| `deploy/observability/grafana/provisioning/{datasources,dashboards,alerting}/` | Data sources with fixed UIDs, dashboard provider, alert rules |
| `deploy/observability/grafana/dashboards/*.json` | The five dashboards of spec §7 |
| `deploy/observability/{prometheus,loki,tempo}/` | Production-only configuration |
| `deploy/observability/compose.monitoring.yaml` | Monitoring server stack (deployed in M7) |
| `deploy/observability/README.md` | Monitoring-server runbook |
| `scripts/check-observability.sh` | Validates every observability config with pinned images |

---

### Task 1: Telemetry core and dependencies

**Files:**
- Modify: `pyproject.toml`, `uv.lock`, `src/sourcehaven/config.py`, `.env.example`
- Create: `src/sourcehaven/telemetry/__init__.py`, `src/sourcehaven/telemetry/setup.py`,
  `src/sourcehaven/telemetry/instruments.py`, `tests/support/telemetry.py`
- Test: `tests/unit/test_telemetry_setup.py`

**Interfaces:**
- Produces:
  - `Settings.telemetry_enabled: bool = False`, read from `SOURCEHAVEN_TELEMETRY_ENABLED`.
  - `ServiceName = Literal["sourcehaven-api", "sourcehaven-worker"]`
  - `SHUTDOWN_TIMEOUT_SECONDS: Final[float] = 5.0`
  - `@dataclass(frozen=True) class Telemetry` with these fields:
    - `enabled: bool`
    - `tracer_provider: opentelemetry.trace.TracerProvider`
    - `meter_provider: opentelemetry.metrics.MeterProvider`
    - `tracer: Tracer`, `meter: Meter`, `instruments: Instruments`
    - and `def shutdown(self) -> None`, which flushes and then shuts down both providers, each
      bounded by the timeout.
  - `def disabled_telemetry() -> Telemetry`, built on the API's no-op providers.
  - `def build_telemetry(settings: Settings, service: ServiceName, *, span_exporter: SpanExporter
    | None = None, metric_reader: MetricReader | None = None, synchronous_export: bool = False)
    -> Telemetry`
    - It returns `disabled_telemetry()` when `settings.telemetry_enabled` is false.
    - Otherwise the defaults are `OTLPSpanExporter(timeout=5)`, a
      `PeriodicExportingMetricReader(OTLPMetricExporter(timeout=5), export_interval_millis=15000)`
      and a `BatchSpanProcessor(max_queue_size=2048, export_timeout_millis=5000)`.
      `synchronous_export=True` uses a `SimpleSpanProcessor`, for tests.
    - Task 2 wraps the span exporter here.
  - `Instruments` (`instruments.py`), created by `def create_instruments(meter: Meter) ->
    Instruments`. Its fields and instrument names are below.

| Field | Name | Kind, unit |
|---|---|---|
| `answer_time_to_first_token` | `sourcehaven.answer.time_to_first_token` | histogram, `s` |
| `answer_duration` | `sourcehaven.answer.duration` | histogram, `s` |
| `answers` | `sourcehaven.answers` | counter, `{answer}` |
| `llm_tokens` | `sourcehaven.llm.tokens` | counter, `{token}` |
| `retrieval_duration` | `sourcehaven.retrieval.duration` | histogram, `s` |
| `quote_selections` | `sourcehaven.quotes.selection` | counter, `{selection}` |
| `embedding_duration` | `sourcehaven.embedding.duration` | histogram, `s` |
| `embedding_errors` | `sourcehaven.embedding.errors` | counter, `{error}` |
| `ingestion_jobs` | `sourcehaven.ingestion.jobs` | counter, `{job}` |
| `ingestion_stage_duration` | `sourcehaven.ingestion.stage.duration` | histogram, `s` |
| `streams_active` | `sourcehaven.streams.active` | up-down counter, `{stream}` |

  - Every histogram passes `explicit_bucket_boundaries_advisory=SECONDS_BUCKETS`, with
    `SECONDS_BUCKETS: Final[tuple[float, ...]] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0,
    2.5, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0, 300.0)`. The SDK's default buckets are made for
    milliseconds.
  - The resource has three attributes:
    - `service.name` is the service.
    - `service.version` is `importlib.metadata.version("sourcehaven")`.
    - `deployment.environment.name` is `settings.environment`. This is the current name for the
      spec's `deployment.environment`.
  - Test support (`tests/support/telemetry.py`):
    - `@dataclass(frozen=True) class CapturedTelemetry` with the fields `telemetry`,
      `spans: InMemorySpanExporter` and `metrics: InMemoryMetricReader`.
    - Its methods: `finished(name: str) -> list[ReadableSpan]`, `one(name: str) ->
      ReadableSpan` (asserts exactly one) and `points(metric: str) -> list[DataPointT]`, which
      flattens every resource, scope and metric.
    - `def capture_telemetry(service: ServiceName = "sourcehaven-api") -> CapturedTelemetry`
      builds enabled telemetry with synchronous export.
    - The fixture `captured_telemetry` yields one and shuts it down. Register the module in
      `tests/conftest.py`'s `pytest_plugins`.

- [ ] **Step 1: Add the dependencies and check them on 3.14**

Run: `uv add 'opentelemetry-api>=1.45.2' 'opentelemetry-sdk>=1.45.2' 'opentelemetry-exporter-otlp-proto-http>=1.45.2' 'opentelemetry-instrumentation-fastapi>=0.66b2' 'opentelemetry-instrumentation-httpx>=0.66b2'`
Then run: `uv run python -c "from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor, HTTPX2ClientInstrumentor; import opentelemetry.sdk, opentelemetry.exporter.otlp.proto.http"`
Expected: it exits 0, and `uv.lock` changes no previously locked version except for new
transitive packages. If `protobuf` or any package lacks a 3.14-compatible build, or
`HTTPX2ClientInstrumentor` does not exist, stop and report to the owner.

- [ ] **Step 2: Write the failing tests** in `tests/unit/test_telemetry_setup.py`

```python
def test_disabled_settings_build_no_exporter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup, "OTLPSpanExporter", _explode)  # constructing one fails the test
    telemetry: Telemetry = build_telemetry(Settings(embedding_provider="hash"), "sourcehaven-api")
    assert telemetry.enabled is False
    with telemetry.tracer.start_as_current_span("x") as span:
        assert not span.is_recording()

def test_enabled_telemetry_exports_spans_with_the_resource(captured_telemetry: CapturedTelemetry) -> None:
    with captured_telemetry.telemetry.tracer.start_as_current_span("probe"):
        pass
    resource: Mapping[str, object] = captured_telemetry.one("probe").resource.attributes
    assert resource["service.name"] == "sourcehaven-api"
    assert resource["service.version"] == importlib.metadata.version("sourcehaven")
    assert resource["deployment.environment.name"] == "test"

def test_every_instrument_has_its_spec_name(captured_telemetry: CapturedTelemetry) -> None:
    # record each instrument once with a valid label set, then collect
    assert exported_metric_names(captured_telemetry) == EXPECTED_NAMES  # the 11 names in the table

def test_histograms_use_second_buckets(captured_telemetry: CapturedTelemetry) -> None:
    captured_telemetry.telemetry.instruments.answer_duration.record(1.5, {"model": "m", "outcome": "complete"})
    point = captured_telemetry.points("sourcehaven.answer.duration")[0]
    assert tuple(point.explicit_bounds) == SECONDS_BUCKETS

def test_shutdown_is_bounded_when_the_collector_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    telemetry: Telemetry = build_telemetry(_enabled_settings(), "sourcehaven-worker")
    with telemetry.tracer.start_as_current_span("lost"):
        pass
    started: float = time.monotonic()
    telemetry.shutdown()
    assert time.monotonic() - started < 4 * SHUTDOWN_TIMEOUT_SECONDS

def test_semconv_opt_in_is_set_before_instrumentation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTEL_SEMCONV_STABILITY_OPT_IN", raising=False)
    build_telemetry(_enabled_settings(), "sourcehaven-api").shutdown()
    assert os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] == "http"
```

The `Settings` objects these tests build use `environment="test"`, `embedding_provider="hash"`
and `generation_provider="fake"`.

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_telemetry_setup.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'sourcehaven.telemetry'`

- [ ] **Step 4: Implement `config.py`, `telemetry/setup.py` and `telemetry/instruments.py` as in
  Interfaces**
  - When enabled, `build_telemetry` calls `os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN",
    "http")` before building anything. Add a one-line comment: the instrumentations read it once,
    at first use.
  - Endpoints, sampler and resource overrides come from the standard `OTEL_*` variables that the
    SDK constructors read. Never call `trace.set_tracer_provider` or
    `metrics.set_meter_provider`.
  - Add `SOURCEHAVEN_TELEMETRY_ENABLED=false` to `.env.example` with a comment pointing to
    `compose.observability.yaml`. Add `SOURCEHAVEN_TELEMETRY_ENABLED: ${SOURCEHAVEN_TELEMETRY_ENABLED:-}`
    to `x-app-settings` in `compose.yaml`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_telemetry_setup.py tests/unit/test_config.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock src/sourcehaven/config.py src/sourcehaven/telemetry tests/support/telemetry.py tests/conftest.py tests/unit/test_telemetry_setup.py .env.example compose.yaml
git commit -m "Add the telemetry core with OpenTelemetry providers and instruments"
```

---

### Task 2: Export-side redaction

**Files:**
- Create: `src/sourcehaven/telemetry/redaction.py`
- Modify: `src/sourcehaven/telemetry/setup.py`, which wraps every span exporter and passes
  `views=metric_views()` to the `MeterProvider`
- Test: `tests/unit/test_telemetry_redaction.py`

**Interfaces:**
- Consumes: `build_telemetry`, `capture_telemetry` (Task 1).
- Produces:
  - `ALLOWED_SPAN_ATTRIBUTES: Final[frozenset[str]]`. Its keys are exactly:
    - HTTP and network: `http.request.method`, `http.response.status_code`, `http.route`,
      `error.type`, `url.scheme`, `network.protocol.version`, `server.address`, `server.port`;
    - database: `db.system.name`, `db.query.text`, `db.operation.name`;
    - GenAI: `gen_ai.provider.name`, `gen_ai.operation.name`, `gen_ai.request.model`,
      `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`,
      `gen_ai.response.finish_reasons`, `gen_ai.response.time_to_first_chunk`;
    - exceptions: `exception.type`.
  - `ALLOWED_SPAN_ATTRIBUTE_PREFIXES: Final[tuple[str, ...]] = ("sourcehaven.",)`
  - `def redact_span(span: ReadableSpan) -> ReadableSpan`:
    - rebuilds the span with only allowed attributes, on the span and on each event;
    - keeps an `exception` event with only `exception.type`;
    - keeps `Status(status.status_code)` without a description;
    - leaves the name, context, parent, kind, times, links, resource and scope unchanged.
  - `class RedactingSpanExporter(SpanExporter)`:
    - `__init__(self, inner: SpanExporter) -> None`;
    - `export` redacts every span and then delegates; `shutdown` and `force_flush` delegate.
  - `def metric_views() -> list[View]`:
    - `http.server.request.duration` keeps `http.route`, `http.request.method` and
      `http.response.status_code`;
    - `http.client.request.duration` keeps `http.request.method`, `http.response.status_code`
      and `server.address`;
    - both use `SECONDS_BUCKETS`.

- [ ] **Step 1: Write the failing tests**

```python
FORBIDDEN: dict[str, str] = {
    "client.address": "203.0.113.77", "user_agent.original": "Agent/1", "url.full": "https://x/?q=1",
    "url.path": "/api/conversations/abc", "url.query": "q=secret", "http.target": "/p?q=1",
    "http.url": "https://x/p?q=1", "net.peer.ip": "203.0.113.77", "question": "secret",
}

def test_forbidden_attributes_are_removed(captured_telemetry: CapturedTelemetry) -> None:
    with captured_telemetry.telemetry.tracer.start_as_current_span(
        "r", attributes={**FORBIDDEN, "http.route": "/api/x/{id}", "sourcehaven.turn.id": "t"}
    ):
        pass
    assert dict(captured_telemetry.one("r").attributes or {}) == {
        "http.route": "/api/x/{id}", "sourcehaven.turn.id": "t"
    }

def test_exception_keeps_only_its_type(captured_telemetry: CapturedTelemetry) -> None:
    with pytest.raises(ValueError), captured_telemetry.telemetry.tracer.start_as_current_span("e"):
        raise ValueError("quote from the document")
    span: ReadableSpan = captured_telemetry.one("e")
    assert [dict(e.attributes or {}) for e in span.events] == [{"exception.type": "ValueError"}]
    assert span.status.status_code is StatusCode.ERROR and span.status.description is None
    assert "quote from the document" not in repr(span.to_json())

def test_server_metric_keeps_only_route_method_and_status(captured_telemetry: CapturedTelemetry) -> None:
    histogram = captured_telemetry.telemetry.meter.create_histogram("http.server.request.duration", unit="s")
    histogram.record(0.1, {"http.route": "/r", "http.request.method": "GET",
                           "http.response.status_code": 200, "client.address": "203.0.113.77",
                           "url.scheme": "https"})
    assert set(captured_telemetry.points("http.server.request.duration")[0].attributes) == {
        "http.route", "http.request.method", "http.response.status_code"}
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_telemetry_redaction.py -v`
Expected: FAIL, because the forbidden attributes are still present and the module is missing.

- [ ] **Step 3: Implement `redaction.py` and wire it in `build_telemetry`**

Wrap the exporter for both the batch and the simple processor, so tests exercise the production
path.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_telemetry_redaction.py tests/unit/test_telemetry_setup.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/sourcehaven/telemetry tests/unit/test_telemetry_redaction.py
git commit -m "Redact spans and limit HTTP metric attributes before export"
```

---

### Task 3: JSON logging

**Files:**
- Create: `src/sourcehaven/telemetry/logs.py`
- Test: `tests/unit/test_json_logs.py`

**Interfaces:**
- Consumes: `ServiceName` (Task 1).
- Produces:
  - `REQUEST_LOG_FIELDS: Final[tuple[str, ...]] = ("method", "route", "status", "duration_ms")`
  - `class JsonFormatter(logging.Formatter)` with `__init__(self, *, service: ServiceName,
    environment: str) -> None`. It emits one line of JSON per record with these keys:
    - always: `timestamp` (UTC ISO 8601 with milliseconds and `Z`), `level`, `logger`, `message`
      (the formatted message), `service` and `environment`;
    - `trace_id` and `span_id` (32 and 16 lowercase hex characters) only when the current span
      context is valid;
    - each `REQUEST_LOG_FIELDS` key present on the record (set through `extra=`);
    - `error_type` and `stack` (frames from `traceback.format_tb`) when `exc_info` is set. The
      exception message is never emitted.
    - Any other `extra` key is ignored.
  - `def configure_logging(*, service: ServiceName, environment: str, stream: TextIO | None =
    None) -> None`:
    - replaces the root logger's handlers with one `StreamHandler` (stdout by default) that uses
      `JsonFormatter`;
    - sets the root level to INFO and `httpx`, `httpx2` and `httpcore` to WARNING (they log
      request URLs at INFO);
    - is idempotent.

- [ ] **Step 1: Write the failing tests**

```python
def test_line_has_the_fixed_fields() -> None:
    line: dict[str, object] = json.loads(_format(logging.INFO, "turn %s started", "t1"))
    assert line.keys() >= {"timestamp", "level", "logger", "message", "service", "environment"}
    assert line["message"] == "turn t1 started" and "trace_id" not in line

def test_line_inside_a_span_carries_its_ids(captured_telemetry: CapturedTelemetry) -> None:
    with captured_telemetry.telemetry.tracer.start_as_current_span("s") as span:
        line = json.loads(_format(logging.INFO, "x"))
    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert line["span_id"] == format(span.get_span_context().span_id, "016x")

def test_exception_message_is_never_logged() -> None:
    try:
        raise ValueError("SECRET-PASSAGE-TEXT")
    except ValueError:
        text: str = _format(logging.WARNING, "failed", exc_info=sys.exc_info())
    assert "SECRET-PASSAGE-TEXT" not in text and json.loads(text)["error_type"] == "ValueError"

def test_only_request_fields_pass_through_extra() -> None:
    line = json.loads(_format(logging.INFO, "request", extra={"route": "/r", "status": 200, "question": "q"}))
    assert line["route"] == "/r" and line["status"] == 200 and "question" not in line

def test_configure_logging_is_idempotent() -> None:
    configure_logging(service="sourcehaven-api", environment="test", stream=io.StringIO())
    configure_logging(service="sourcehaven-api", environment="test", stream=io.StringIO())
    assert len(logging.getLogger().handlers) == 1
```

Restore the root logger's handlers and level in a fixture, so other tests keep pytest's caplog
handler.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_json_logs.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `telemetry/logs.py`**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/test_json_logs.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/sourcehaven/telemetry/logs.py tests/unit/test_json_logs.py
git commit -m "Add the JSON log formatter with trace ids and no exception messages"
```

---

### Task 4: Process wiring: CLI, API instrumentation, request ids

**Files:**
- Modify:
  - `src/sourcehaven/composition.py`: `AppContainer.telemetry`, `build_container(...,
    telemetry=)`, `start_observability`, `stop_observability`;
  - `src/sourcehaven/cli.py`, `src/sourcehaven/api/app.py`;
  - `tests/support/app.py`, `tests/support/visitors.py`.
- Create: `src/sourcehaven/api/request_context.py`
- Test: `tests/unit/test_cli.py` (extend), `tests/integration/test_telemetry.py`

**Interfaces:**
- Consumes: `Telemetry`, `build_telemetry`, `disabled_telemetry`, `ServiceName`,
  `SHUTDOWN_TIMEOUT_SECONDS` (Task 1); `configure_logging` (Task 3).
- Produces:
  - `AppContainer.telemetry: Telemetry`.
  - `build_container(settings, overrides=None, *, telemetry: Telemetry | None = None)`. `None`
    means `disabled_telemetry()`.
  - `def start_observability(settings: Settings, service: ServiceName) -> Telemetry` in
    `composition.py`:
    - calls `configure_logging(service=..., environment=settings.environment)` and then
      `build_telemetry`;
    - when telemetry is enabled, also calls `HTTPXClientInstrumentor().instrument(...)` and
      `HTTPX2ClientInstrumentor().instrument(...)` with the telemetry's providers.
  - `def stop_observability(telemetry: Telemetry) -> None`: uninstruments both clients when
    telemetry is enabled, then calls `telemetry.shutdown()`.
  - `create_app(settings, overrides=None, *, telemetry: Telemetry | None = None) -> FastAPI`:
    - When telemetry is enabled, it calls `FastAPIInstrumentor.instrument_app(app,
      tracer_provider=..., meter_provider=..., excluded_urls=HEALTH_URLS,
      exclude_spans=["receive", "send"])` with `HEALTH_URLS: Final[str] = "/api/health/"`.
    - It always adds `RequestContextMiddleware`.
    - The lifespan passes `telemetry` to `build_container`.
  - `class RequestContextMiddleware` (pure ASGI, `__init__(self, app: ASGIApp) -> None`):
    - For HTTP scopes, it adds `x-request-id: <trace id hex>` to `http.response.start` when the
      current span context is valid.
    - After the app returns or raises, it logs `logger.info("request", extra={"method",
      "route", "status", "duration_ms"})`, except for paths under `/api/health/`. `route` is
      `scope["route"].path`, or `"unmatched"` when routing found no route. `status` is the sent
      status, or 500 if none was sent.
    - It must not buffer the body: SSE passes straight through.
  - CLI changes:
    - `serve` calls `start_observability(settings, "sourcehaven-api")`, then
      `uvicorn.run(create_app(settings, telemetry=telemetry), ..., log_config=None)`, and calls
      `stop_observability` in a `finally`. With `log_config=None`, uvicorn's loggers propagate to
      the JSON root handler.
    - `worker` does the same with `"sourcehaven-worker"` and passes the telemetry to
      `build_container`.
  - Test support:
    - `make_api_client(*, overrides=None, settings_overrides=None, telemetry: Telemetry | None =
      None, client_address: tuple[str, int] = ("127.0.0.1", 123))`.
    - When `telemetry` is None and the environment has `SOURCEHAVEN_TEST_TELEMETRY=on`, it uses
      `capture_telemetry()`. This runs the whole suite with telemetry on (Task 8 adds it to CI).
    - `make_visitor` and `ready_visitor` forward `telemetry` and `client_address`.

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_cli.py`:

```python
def test_serve_leaves_logging_to_the_json_root_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    # extend the existing uvicorn.run fake: assert kwargs["log_config"] is None, and that
    # stop_observability was called once after run returned
```

`tests/integration/test_telemetry.py`:

```python
async def test_request_span_uses_the_route_template_and_returns_the_request_id(
    make_api_client: ApiClientFactory, captured_telemetry: CapturedTelemetry) -> None:
    # create a session and a conversation, then GET /api/conversations/{id}
    span: ReadableSpan = captured_telemetry.one("GET /api/conversations/{conversation_id}")
    assert span.attributes["http.route"] == "/api/conversations/{conversation_id}"
    assert response.headers["x-request-id"] == format(span.context.trace_id, "032x")

async def test_health_checks_are_neither_traced_nor_logged(..., caplog: pytest.LogCaptureFixture) -> None:
    # GET /api/health/live → no server span, no "request" record

async def test_each_request_logs_one_line_with_route_status_and_duration(..., caplog) -> None:
    # one "request" record whose route is the template, status 200, duration_ms > 0

async def test_disabled_telemetry_sends_no_request_id(api_client: ApiClient) -> None:
    # only when SOURCEHAVEN_TEST_TELEMETRY is not "on": skip otherwise with pytest.skip
    # (this test is about the off path)

async def test_unreachable_collector_does_not_delay_the_answer(
    ready_visitor: ReadyVisitorFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    telemetry: Telemetry = build_telemetry(_enabled_test_settings(), "sourcehaven-api")
    # ask through the real batch processor; the whole answer (done event) arrives within 2 s
    # stop_observability(telemetry) in a finally
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_cli.py -v` and `uv run pytest -m integration tests/integration/test_telemetry.py -v`
Expected: FAIL, because `create_app` has no `telemetry` argument and the CLI has no
`log_config`.

- [ ] **Step 3: Implement as in Interfaces**

- [ ] **Step 4: Run the tests to verify they pass, then run the whole suite with telemetry off
  and on**

Run:
- `uv run pytest -v`
- `uv run pytest -m integration`
- `SOURCEHAVEN_TEST_TELEMETRY=on uv run pytest -m integration`

Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/sourcehaven/composition.py src/sourcehaven/cli.py src/sourcehaven/api tests/support tests/unit/test_cli.py tests/integration/test_telemetry.py
git commit -m "Start telemetry in the serve and worker commands and trace API requests"
```

---

### Task 5: Database statement spans and embedding metrics

**Files:**
- Create: `src/sourcehaven/telemetry/database.py`, `src/sourcehaven/embeddings/instrumented.py`
- Modify: `src/sourcehaven/composition.py`:
  - `build_container` calls `instrument_engine` when telemetry is enabled;
  - it always wraps the chosen embedder in `InstrumentedEmbedder`.
- Test: `tests/unit/test_instrumented_embedder.py`, `tests/integration/test_telemetry.py`
  (extend)

**Interfaces:**
- Consumes: `Telemetry`, `Instruments.embedding_duration` and `.embedding_errors` (Task 1).
- Produces:
  - `def instrument_engine(engine: AsyncEngine, tracer: Tracer) -> None`:
    - registers `before_cursor_execute`, `after_cursor_execute` and `handle_error` listeners on
      `engine.sync_engine`;
    - creates one CLIENT span per statement in the current context;
    - names the span with the statement's first keyword in upper case (`SELECT`, `INSERT`,
      `UPDATE`, `DELETE`, or otherwise the keyword);
    - sets `db.system.name="postgresql"`, `db.operation.name` (the same keyword) and
      `db.query.text`. That is the driver-level statement with placeholders; never read the
      `parameters` argument.
    - Keep the open span in `conn.info` under a private key. A connection runs one statement at a
      time.
    - `handle_error` sets ERROR with `error.type` set to the exception class name and ends the
      span.
  - `class InstrumentedEmbedder` (satisfies `Embedder`): `__init__(self, inner: Embedder,
    instruments: Instruments) -> None`.
    - `embed_query` and `embed_queries` record `kind="query"`; `embed_documents` records
      `kind="documents"`.
    - Duration is recorded on success and failure.
    - On `EmbedderUnavailable` it adds 1 to `embedding_errors` with `error="unavailable"`. On
      `httpx.HTTPStatusError` it uses `error="rejected"`. Then it re-raises.
    - `config` and `check_ready` delegate without metrics.

- [ ] **Step 1: Write the failing tests**

```python
async def test_embedding_duration_is_recorded_by_kind(captured_telemetry: CapturedTelemetry) -> None:
    embedder = InstrumentedEmbedder(HashEmbedder(), captured_telemetry.telemetry.instruments)
    await embedder.embed_query("q"); await embedder.embed_documents(["a", "b"])
    kinds = {p.attributes["kind"]: p.count for p in captured_telemetry.points("sourcehaven.embedding.duration")}
    assert kinds == {"query": 1, "documents": 1}

async def test_unavailable_and_rejected_errors_are_counted_and_reraised(captured_telemetry) -> None:
    # FailingEmbedder (raises EmbedderUnavailable) → error="unavailable", kind="documents"
    # tei_with_response(httpx.Response(422)) → error="rejected"

async def test_statements_are_traced_inside_the_request_without_parameters(
    ready_visitor: ReadyVisitorFactory, captured_telemetry: CapturedTelemetry) -> None:
    # ask a question; there is an INSERT span whose parent chain reaches the POST server span,
    # whose db.query.text contains "INSERT INTO turns", and no db span contains the question text
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_instrumented_embedder.py -v` and `uv run pytest -m integration tests/integration/test_telemetry.py -v`
Expected: FAIL (`ModuleNotFoundError`; no `INSERT` span)

- [ ] **Step 3: Implement as in Interfaces**

- [ ] **Step 4: Run the tests to verify they pass**

Run the same two commands, then `SOURCEHAVEN_TEST_TELEMETRY=on uv run pytest -m integration`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/sourcehaven/telemetry/database.py src/sourcehaven/embeddings/instrumented.py src/sourcehaven/composition.py tests
git commit -m "Trace database statements and measure embedding calls"
```

---

### Task 6: Question spans and metrics

**Files:**
- Create: `src/sourcehaven/telemetry/context.py`, `src/sourcehaven/telemetry/genai.py`
- Modify: `src/sourcehaven/qa/service.py`
- Test: `tests/unit/test_telemetry_context.py`, `tests/integration/test_question_telemetry.py`

**Interfaces:**
- Consumes: `AppContainer.telemetry` (Task 4); `Instruments` (Task 1); `CapturedTelemetry` and
  `ready_visitor(..., telemetry=)` (Tasks 1 and 4).
- Produces:
  - `genai.py` holds the GenAI attribute names as `Final[str]` constants. These are the GenAI
    names listed in Task 2.
  - `async def iterate_in_context[T](ctx: Context, stream: AsyncIterator[T]) -> AsyncIterator[T]`
    is the one place a span context may follow an async iterator. A context attached in an async
    generator must never stay attached across a `yield`: the consumer resumes in its own context,
    and a later `detach` would fail or leak. Implement exactly this algorithm:

```python
async def iterate_in_context[T](ctx: Context, stream: AsyncIterator[T]) -> AsyncIterator[T]:
    while True:
        token: object = otel_context.attach(ctx)
        try:
            item: T = await anext(stream)
        except StopAsyncIteration:
            return
        finally:
            otel_context.detach(token)
        yield item
```

- Changes to `QAService`:
  - **`qa.answer`:** started with `tracer.start_span("qa.answer")` at the top of `_events`, so
    rejected requests (404, 409) create none. It is never made current across a `yield`.
    - Attributes: `sourcehaven.turn.id`, `sourcehaven.conversation.id`, `sourcehaven.owner.id`,
      `sourcehaven.documents.selected` (a count).
    - At the end it gets `sourcehaven.answer.outcome`: `complete`, `no_evidence`, `failed` or
      `interrupted`. When the turn failed it also gets `sourcehaven.error.code`.
    - It is ended in the generator's outer `finally`, after `_store_interrupted`.
  - **Children of `qa.answer`.** Each is `with tracer.start_as_current_span(name, context=answer_ctx)`
    around awaits that contain no `yield`:
    - `qa.embed_query`;
    - `qa.retrieve`, with `sourcehaven.retrieval.candidates`, `sourcehaven.retrieval.selected`
      and `sourcehaven.retrieval.top_similarity` (omitted when there are no candidates);
    - `qa.select_quotes`, with `sourcehaven.quotes.outcome`: `selected`, `fallback` (any
      exception) or `timeout` (`TimeoutError`);
    - `qa.store_turn`, one around each `_finish` and `_store_interrupted` write.
  - **`qa.generate`:** a child of `qa.answer`, started with `start_span` and ended in a `finally`
    around the streaming loop.
    - The model stream is iterated as `iterate_in_context(generate_ctx, stream)`, so the
      OpenAI/httpx2 span nests under it.
    - Attributes:
      - `gen_ai.operation.name="chat"`;
      - `gen_ai.provider.name`, which is `settings.generation_provider` (`openai` or `fake`);
      - `gen_ai.request.model`, which is `_model_name()` or `"fake"`;
      - `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` when known;
      - `gen_ai.response.finish_reasons=[finish_reason]` when known;
      - `gen_ai.response.time_to_first_chunk` (seconds from the start of generation to the
        first non-empty piece).
  - **The passage-sentence task** is created while `answer_ctx` is attached (attach, then
    `create_task`, then detach), so its embedding calls nest under `qa.answer`.
  - **Metrics.** The `model` label is the same value as `gen_ai.request.model`.
    - `streams_active`: +1 when `_events` starts and −1 in its `finally`.
    - `answers`: +1 per outcome.
    - `answer_duration`: recorded with model and outcome, measured from the start of `_events`.
    - `answer_time_to_first_token`: recorded with model once, measured from the start of
      `_events` to the first model `Delta`. It is not recorded for `no_evidence`.
    - `llm_tokens`: input and output, labelled `direction`, when usage is known.
    - `retrieval_duration`: measured around `qa.retrieve`.
    - `quote_selections`: +1 per outcome.
  - Use `time.monotonic()` for durations and the container clock for nothing new.

- [ ] **Step 1: Write the failing tests**

`tests/unit/test_telemetry_context.py`:

```python
async def test_steps_run_inside_the_context_and_the_consumer_does_not(captured_telemetry) -> None:
    # an async generator that records trace.get_current_span() on each step; consume it through
    # iterate_in_context(ctx_with_span_S, gen): every recorded span is S, and between steps the
    # consumer's current span is not S

async def test_closing_early_detaches_cleanly(captured_telemetry) -> None:
    # break after the first item, aclose(); no "Failed to detach context" log record (caplog)
```

`tests/integration/test_question_telemetry.py` (each test passes `telemetry=captured_telemetry`
to `ready_visitor`):

```python
async def test_complete_answer_is_one_trace_with_the_question_spans(...) -> None:
    # names of spans sharing the POST server span's trace id ⊇
    # {"qa.answer", "qa.embed_query", "qa.retrieve", "qa.generate", "qa.select_quotes", "qa.store_turn"}
    # qa.answer's parent is the server span; the others' parent is qa.answer
    # qa.answer.attributes["sourcehaven.answer.outcome"] == "complete"
    # qa.answer.end_time >= max(child.end_time for child in its children)

async def test_generation_span_follows_the_genai_conventions(...) -> None:
    # gen_ai.provider.name == "fake", gen_ai.request.model == "fake", usage tokens are ints > 0,
    # gen_ai.response.time_to_first_chunk >= 0

async def test_answer_metrics_for_a_complete_answer(...) -> None:
    # answers{outcome=complete} == 1; answer.time_to_first_token count == 1 with model="fake";
    # llm.tokens has direction input and output; quotes.selection{outcome=selected} == 1;
    # streams.active sums to 0

async def test_no_evidence_answer_is_counted_without_a_generation_span(...) -> None:
    # reuse the no-evidence setup of test_insufficient_evidence_makes_no_llm_call;
    # outcome no_evidence, no qa.generate, no time_to_first_token point

async def test_provider_failure_is_failed_with_its_code(...) -> None:
    # ScriptedChatModel(fail_after=1): outcome failed, sourcehaven.error.code == "provider_error"

async def test_disconnect_ends_the_answer_span_as_interrupted(...) -> None:
    # reuse the disconnect flow of test_disconnect_mid_stream_marks_turn_interrupted;
    # eventually qa.answer is finished with outcome interrupted and streams.active sums to 0

async def test_closing_an_unstarted_stream_ends_the_answer_span(...) -> None:
    # QAService.answer(...) then TurnStream.aclose() without iterating: qa.answer finished, interrupted

async def test_quote_timeout_is_counted(...) -> None:
    # reuse the slow-quote setup of test_quote_selection_timeout_keeps_the_passage_start_and_completes;
    # quotes.selection{outcome=timeout} == 1
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_telemetry_context.py -v` and `uv run pytest -m integration tests/integration/test_question_telemetry.py -v`
Expected: FAIL (`ModuleNotFoundError`; no `qa.answer` span)

- [ ] **Step 3: Implement `context.py`, `genai.py` and the `QAService` changes**

Keep `_events` readable: move span and metric bookkeeping into a small private helper class
(for example `_AnswerTelemetry`, with `started`, `first_delta`, `finished(outcome, code)`)
rather than threading timers through the method.

- [ ] **Step 4: Run the tests to verify they pass, including the existing question tests in both
  modes**

Run: `uv run pytest -m integration tests/integration/test_question_answering.py tests/integration/test_question_telemetry.py` and the same command with `SOURCEHAVEN_TEST_TELEMETRY=on`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/sourcehaven/telemetry/context.py src/sourcehaven/telemetry/genai.py src/sourcehaven/qa/service.py tests
git commit -m "Trace and measure each answer from retrieval to the stored turn"
```

---

### Task 7: Ingestion spans, metrics and queue gauges

**Files:**
- Create: `src/sourcehaven/migrations/versions/0003_ingestion_queue_stats.py`,
  `src/sourcehaven/worker/queue_stats.py`
- Modify: `src/sourcehaven/ingestion/pipeline.py`, `src/sourcehaven/composition.py`
  (`build_ingestion_pipeline` passes the telemetry), `src/sourcehaven/worker/runner.py`,
  `scripts/check-package.sh` (add `0003_ingestion_queue_stats.py` to `REQUIRED_PATHS`)
- Test: `tests/integration/test_ingestion_telemetry.py`, `tests/unit/test_queue_stats.py`

**Interfaces:**
- Consumes: `Telemetry`, `Instruments.ingestion_jobs` and `.ingestion_stage_duration` (Task 1).
- Produces:
  - **The migration.** Revision `0003` has `down_revision="0002"`. It creates:
    ```sql
    CREATE FUNCTION sourcehaven_ingestion_queue_stats(p_now timestamptz)
    RETURNS TABLE(state text, jobs bigint, oldest_age_seconds double precision)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public
    ```
    - It returns exactly two rows, `queued` (status `queued` or `retry`) and `running`. Each has
      a count and the age of its oldest job's `created_at` (0 when there are none).
    - It never returns ids. Revoke from PUBLIC and grant EXECUTE to `sourcehaven_app`, following
      the baseline's pattern. `downgrade` drops the function.
  - `@dataclass(frozen=True) class QueueSnapshot` with `queued: int`, `running: int` and
    `oldest_age_seconds: float`.
  - `async def read_queue_snapshot(container: AppContainer) -> QueueSnapshot`. It uses
    `system_session` with `container.clock()` as `p_now`; `oldest_age_seconds` is the larger of
    the two rows.
  - `class QueueGauges` with `__init__(self, meter: Meter) -> None`:
    - It registers `sourcehaven.ingestion.queue.depth` (`{job}`, label `state`) and
      `sourcehaven.ingestion.queue.oldest_age` (`s`) as observable gauges.
    - The callbacks read `self.latest: QueueSnapshot | None` and yield nothing when it is None.
      They run on the export thread and must not touch the database.
  - `async def sample_queue(container: AppContainer, gauges: QueueGauges, *, stop:
    asyncio.Event, interval_seconds: float = 15.0) -> None` loops until `stop` is set:
    - It reads a snapshot and sets `gauges.latest`.
    - On any exception it logs the class, sets `latest = None` and continues.
    - It waits with the `_wait(stop, ...)` pattern of `runner.py`.
  - `run_worker` starts `sample_queue` as a task in its task group when
    `container.telemetry.enabled`.
  - **Spans in `IngestionPipeline`**, which takes a new constructor argument `telemetry:
    Telemetry`:
    - `ingest.job` is a new root trace (`context=otel_context.Context()`) that wraps all of
      `process`. Attributes: `sourcehaven.job.id`, `sourcehaven.owner.id`,
      `sourcehaven.version.id`, `sourcehaven.document.id` (once known), `sourcehaven.job.attempt`,
      `sourcehaven.job.outcome` and `sourcehaven.error.code`.
    - `ingest.parse` wraps `adapter.extract` and records `sourcehaven.pages`. `ingest.split` wraps
      `chunk_pages` and records `sourcehaven.passages`. Both run inside `_prepare`, in the worker
      thread; `asyncio.to_thread` copies the context.
    - `ingest.embed` has one span per batch, with `sourcehaven.batch.size`.
    - `ingest.publish` wraps `_publish`.
  - **Metrics:**
    - `ingestion_stage_duration` with `stage`: `parse`, `split`, `embed` (the sum of a job's
      batches) or `publish`.
    - `ingestion_jobs` +1 with `outcome` and `error_code`:
      - `succeeded`, with `error_code="none"`;
      - `retry`;
      - `failed`, including the case where attempts were exceeded in `_begin` (`internal`);
      - `lease_lost`, with `error_code="none"`.
    - A job that `_begin` skips because it is not running counts nothing.

- [ ] **Step 1: Write the failing tests**

`tests/integration/test_ingestion_telemetry.py` (visitors with `telemetry=captured_telemetry`;
ingestion runs through `run_once(visitor.container)` as in `tests/support/visitors.py`):

```python
async def test_successful_job_is_one_trace_with_its_stages(...) -> None:
    # spans ingest.job (root: parent is None), ingest.parse, ingest.split, ≥1 ingest.embed,
    # ingest.publish in one trace; ingest.parse has sourcehaven.pages > 0;
    # ingestion.jobs{outcome=succeeded,error_code=none} == 1;
    # stage.duration has points for parse, split, embed, publish

async def test_empty_pdf_counts_as_failed_empty(...) -> None:
    # outcome failed, error_code empty; ingest.job attribute sourcehaven.error.code == "empty"

async def test_embedding_outage_counts_as_retry(...) -> None:
    # FailingEmbedder override (as in test_embedding_outage_retries_then_fails, first attempt only):
    # outcome retry, error_code embedding_unavailable

async def test_queue_snapshot_counts_waiting_jobs_without_ids(visitor: Visitor) -> None:
    # upload without running the worker: read_queue_snapshot → queued == 1, running == 0,
    # oldest_age_seconds >= 0; after run_once: queued == 0

async def test_queue_stats_function_returns_only_counts(app_sessions) -> None:
    # columns of sourcehaven_ingestion_queue_stats(now()) are exactly (state, jobs, oldest_age_seconds)
```

`tests/unit/test_queue_stats.py` (with a fake container whose sessions raise, or a patched
`read_queue_snapshot`):

```python
def test_gauges_report_the_latest_snapshot(captured_telemetry) -> None:
    # latest = QueueSnapshot(2, 1, 42.0) → depth{state=queued}=2, {state=running}=1, oldest_age=42.0

def test_gauges_report_nothing_without_a_snapshot(captured_telemetry) -> None: ...

async def test_sampler_failure_clears_the_gauges(monkeypatch, captured_telemetry) -> None:
    # first read succeeds, second raises OSError → latest is None and a warning names OSError

async def test_sampler_stops_with_the_worker() -> None:
    # stop.set() → sample_queue returns within 0.5 s even with interval_seconds=60
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_queue_stats.py -v` and `uv run pytest -m integration tests/integration/test_ingestion_telemetry.py -v`
Expected: FAIL (`ModuleNotFoundError`; no `ingest.job` span; the function does not exist)

- [ ] **Step 3: Implement the migration, `queue_stats.py`, the pipeline and the runner changes**

- [ ] **Step 4: Run the tests to verify they pass, plus the existing ingestion and schema suites
  in both modes**

Run: `uv run pytest -m integration tests/integration/test_ingestion.py tests/integration/test_ingestion_telemetry.py tests/integration/test_schema_and_rls.py`, the same command with `SOURCEHAVEN_TEST_TELEMETRY=on`, and `bash scripts/check-package.sh`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/sourcehaven/migrations/versions/0003_ingestion_queue_stats.py src/sourcehaven/worker src/sourcehaven/ingestion/pipeline.py src/sourcehaven/composition.py scripts/check-package.sh tests
git commit -m "Trace ingestion jobs and report the queue depth and oldest job age"
```

---

### Task 8: End-to-end privacy test and telemetry-on CI run

**Files:**
- Create: `tests/integration/test_telemetry_privacy.py`
- Modify: `.github/workflows/ci.yml`. The `integration` job gets
  `strategy.matrix.telemetry: [off, on]` and `env: SOURCEHAVEN_TEST_TELEMETRY: ${{ matrix.telemetry }}`.

**Interfaces:**
- Consumes: everything from Tasks 1–7; `make_visitor(..., telemetry=, client_address=)` (Task 4);
  `JsonFormatter` (Task 3); `ScriptedChatModel`; a test-only failing `SourceAdapter`.
- Produces: no production code. If this test finds a leak, fix it in the owning module (usually
  `redaction.py` or the span attributes of Tasks 6–7) and name the fix in the commit.

- [ ] **Step 1: Write the test**

```python
MARKERS: dict[str, str] = {
    "question": "PRIVACY-QUESTION-5d1e",       # in the question text
    "answer": "PRIVACY-ANSWER-8c2f",           # in the scripted answer: "PRIVACY-ANSWER-8c2f [S1]"
    "filename": "PRIVACY-FILENAME-3a7b",       # upload name "PRIVACY-FILENAME-3a7b.pdf"
    "document": "<a phrase from facts_small_en.pdf's text>",
    "client_ip": "203.0.113.77",
    "user_agent": "PRIVACY-AGENT-61b0",        # sent as User-Agent on every request
    "parser": "PRIVACY-PARSER-0f4c",           # message of the failing adapter's exception
    "provider": "scripted failure",            # message ScriptedChatModel raises
}

async def test_no_content_or_identity_reaches_any_signal(make_visitor, captured_telemetry, caplog) -> None:
    # One visitor (client_address=("203.0.113.77", 4711), the user agent header), with telemetry:
    # 1. upload facts_small_en.pdf as PRIVACY-FILENAME-3a7b.pdf, run_once → ready
    # 2. ask the question with the scripted answer → complete
    # 3. ask again with ScriptedChatModel(fail_after=1) → failed
    # 4. upload a second PDF with the adapter override raising ValueError(MARKERS["parser"]), run_once
    # 5. also send GET /api/conversations/{id}?q=PRIVACY-QUERY-91aa
    # Then collect:
    # every span's name, attributes, event attributes and status description;
    # every metric point's attributes;
    # every log record formatted with JsonFormatter
    blob: str = _everything_exported(captured_telemetry, caplog)
    for kind, marker in MARKERS.items():
        assert marker not in blob, kind
    assert "PRIVACY-QUERY-91aa" not in blob
    assert session_cookie_value not in blob
```

- [ ] **Step 2: Run it**

Run: `uv run pytest -m integration tests/integration/test_telemetry_privacy.py -v`
Expected: PASS. If it fails, the assertion names the leaking marker. Fix it at the source, then
rerun.

- [ ] **Step 3: Add the CI matrix and check the workflow syntax**

Run: `uv run pre-commit run check-yaml --all-files`
Expected: PASS

- [ ] **Step 4: Run both modes of the whole integration suite**

Run: `uv run pytest -m integration` and `SOURCEHAVEN_TEST_TELEMETRY=on uv run pytest -m integration`
Expected: both PASS

- [ ] **Step 5: Commit**

```bash
git add tests/integration/test_telemetry_privacy.py .github/workflows/ci.yml
git commit -m "Prove no content or visitor identity reaches telemetry and run CI with telemetry on"
```

---

## Infrastructure facts and rulings for Tasks 9–13

These facts were checked against upstream sources on 2026-11-27.

- **Images.** Each tag was at least two weeks old on 2026-11-27 and has an amd64 build:

| Image | Tag |
|---|---|
| `grafana/otel-lgtm` | `0.41.0` |
| `grafana/alloy` | `v1.21.3` |
| `prom/prometheus` | `v3.16.0` |
| `grafana/loki` | `3.7.10` |
| `grafana/tempo` | `3.1.1` |
| `grafana/grafana` | `13.3.1` (`grafana-oss` stopped at 13.0.2) |

  - `otel-lgtm` 0.41.0 bundles Grafana 13.3.0, Prometheus 3.16.0, Tempo 3.1.1 and Loki 3.7.9.
  - For Alloy, v1.21.3 was chosen over v1.22.0, which was only 14 days old.
- **`otel-lgtm` 0.41.0:**
  - Its metrics backend is Prometheus. It runs Prometheus with
    `--web.enable-remote-write-receiver --web.enable-otlp-receiver
    --enable-feature=exemplar-storage`, and Tempo's metrics-generator is on.
  - Its Grafana provisioning is under `/otel-lgtm/grafana/conf/provisioning/{datasources,dashboards,alerting}`.
    Extra mounted files are kept, and its data sources file is
    `datasources/grafana-datasources.yaml`.
  - Its data-source UIDs are `prometheus`, `loki` and `tempo`.
  - It takes extra arguments through `PROMETHEUS_EXTRA_ARGS` and `LOKI_EXTRA_ARGS`.
  - Inside its container it listens on Loki 3100, Prometheus 9090 and OTLP 4317/4318.
  - Anonymous Admin access is on by default.
- **Prometheus OTLP names** (`UnderscoreEscapingWithSuffixes`): unit `s` becomes `_seconds` and
  counters gain `_total`. So the app's metrics appear as:
  - `sourcehaven_answer_time_to_first_token_seconds_bucket`;
  - `sourcehaven_answers_total`;
  - `sourcehaven_ingestion_queue_oldest_age_seconds`;
  - `sourcehaven_ingestion_queue_depth`;
  - `http_server_request_duration_seconds_bucket`.

  `service.name` becomes `job`. Prometheus 3.16 still needs
  `--enable-feature=exemplar-storage`, and the retention flag is deprecated in favour of
  `storage.tsdb.retention.time` in the config file.
- **Alloy:**
  - `alloy validate <dir>` exists since v1.9.0. `alloy run <dir>` loads every `*.alloy` file in a
    directory as one configuration.
  - The Docker client negotiates down to API 1.41. This was read from the source but not tested;
    Task 10 tests it.
  - Containers on Docker Desktop for Mac see the Linux VM, not the Mac.
- **Loki 3.7:** `-verify-config`; `tsdb` + `v13` schema. Retention needs
  `limits_config.retention_period`, `compactor.retention_enabled: true` and
  `compactor.delete_request_store`.
- **Tempo 3.x:**
  - The `compactor` block is removed and config parsing is strict.
  - Retention is `backend_worker.compaction.block_retention`.
  - OTLP receivers are configured under `distributor.receivers`.
  - Verify a config with `-config.file=… -config.verify`.
- **TEI 1.9:** `/metrics` is served on the **API port** (`embeddings:80/metrics`), not a separate
  Prometheus port.
- **Caddy 2.11:** metrics need the global `metrics` option. The admin endpoint must stay
  private, so a separate unpublished site `:2020 { metrics }` serves them on the Compose network.
- **Grafana 13:** errors in data-source and alerting provisioning stop startup, but an invalid
  dashboard is only logged. The configuration check therefore queries the API for every expected
  dashboard UID.
- **Postgres exporter:** `pg_monitor` is enough, and CONNECT is granted explicitly.

**Plan rulings on the spec's [P]/[B] points.** The owner reviews these with the plan; Task 13
writes them into the observability design.

1. **One environment-driven export file instead of two** (`alloy/app-server/export.alloy`,
   spec §4.2/§9).
   - Both environments now use the same protocols:
     - app metrics as OTLP to Prometheus's OTLP receiver;
     - scraped metrics by remote write;
     - logs by Loki push;
     - traces as OTLP.
   - Only the URLs differ, so they come from environment variables.
   - Locally the targets are `otel-lgtm`'s internal endpoints. Traces go through its collector,
     because its Tempo receives OTLP only on loopback.
   - The result: metric names, labels and log labels are identical in both environments, so one
     set of dashboards and alert rules works in both.
2. **The data-source UIDs are `otel-lgtm`'s own** (`prometheus`, `loki`, `tempo`). One shared
   `datasources.yaml`, with URLs from environment variables, replaces the image's file locally
   and is used as-is in production.
3. **TEI is scraped on its API port**, which corrects spec §6.5.
4. **There is no SQLAlchemy instrumentation package** (see the verified facts above). Task 5 has
   its own listener instead.
5. **Locally, host and container metrics are those of Docker Desktop's VM.** Production mounts
   the host's `/proc`, `/sys` and `/` (M7). If cAdvisor cannot read container statistics on
   Docker Desktop, the README says so. This is the same kind of limitation spec §4.2 already
   accepts for host metrics.
6. **Logs locally:** Alloy pushes them to `otel-lgtm`'s Loki at `http://otel-lgtm:3100`. The port
   is reachable on the Compose network but not published.

---

### Task 9: `sourcehaven_monitor` role

**Files:**
- Create: `src/sourcehaven/migrations/versions/0004_monitor_role.py`
- Modify:
  - `src/sourcehaven/migrations/__init__.py`
  - `src/sourcehaven/config.py`
  - `src/sourcehaven/cli.py`
  - `compose.yaml`: the `migrate` service gets `SOURCEHAVEN_MONITOR_ROLE_PASSWORD:
    ${SOURCEHAVEN_MONITOR_ROLE_PASSWORD:-}`
  - `.env.example`
  - `scripts/check-package.sh`: add the migration to `REQUIRED_PATHS`
  - `tests/integration/conftest.py`: pass the monitor password
- Test: `tests/integration/test_schema_and_rls.py` (extend), `tests/unit/test_cli.py` (extend)

**Interfaces:**
- Produces:
  - **The migration.** Revision `0004`:
    - `CREATE ROLE sourcehaven_monitor NOLOGIN` if it is missing;
    - `GRANT pg_monitor TO sourcehaven_monitor`;
    - `GRANT CONNECT ON DATABASE <current_database()> TO sourcehaven_monitor`, through a `DO`
      block with `format('%I', ...)`.
    - It grants nothing on any table. `downgrade` revokes both grants and leaves the role:
      roles are cluster-wide, so another database may use it.
  - `MONITOR_ROLE: str = "sourcehaven_monitor"`
  - `upgrade_database(*, admin_url, app_role_password, maintenance_role_password,
    monitor_role_password: SecretStr | None = None)`, and the same keyword on
    `upgrade_on_connection`. When a password is given, it runs `_enable_login(connection,
    MONITOR_ROLE, password, bypass_rls=False)`. When none is given, the role stays NOLOGIN.
  - `Settings.monitor_role_password: SecretStr | None = None`. The production placeholder check
    covers it.
  - `migrate` passes the password and does not require it.

- [ ] **Step 1: Write the failing tests**

```python
async def test_monitor_role_reads_statistics_but_no_visitor_table(database_urls: TestDatabaseUrls) -> None:
    # connect as sourcehaven_monitor with the test password: SELECT count(*) FROM pg_stat_database works;
    # SELECT 1 FROM documents raises InsufficientPrivilege; the role has neither rolsuper nor rolbypassrls

def test_migrate_passes_the_optional_monitor_password(monkeypatch: pytest.MonkeyPatch) -> None:
    # with SOURCEHAVEN_MONITOR_ROLE_PASSWORD set, upgrade_database receives it; without it, migrate still succeeds
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/test_cli.py -v` and `uv run pytest -m integration tests/integration/test_schema_and_rls.py -v`
Expected: FAIL (an unexpected keyword argument; the role does not exist)

- [ ] **Step 3: Implement as in Interfaces**

Add `SOURCEHAVEN_MONITOR_ROLE_PASSWORD=replace-me` to `.env.example`, explaining that Alloy's
Postgres exporter logs in with it and that leaving it empty keeps the role unable to log in.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest -v`, `uv run pytest -m integration` and `bash scripts/check-package.sh`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/sourcehaven/migrations src/sourcehaven/config.py src/sourcehaven/cli.py compose.yaml .env.example scripts/check-package.sh tests
git commit -m "Add the sourcehaven_monitor role for the Postgres exporter"
```

---

### Task 10: Local overlay, Alloy collection and the configuration check

**Files:**
- Create:
  - `compose.observability.yaml`
  - `deploy/observability/app-telemetry.env`
  - `deploy/observability/alloy/app-server/collect.alloy`
  - `deploy/observability/alloy/app-server/export.alloy`
  - `deploy/observability/alloy/probe/probe.alloy`
  - `scripts/check-observability.sh`
- Modify: `deploy/Caddyfile.dev`, `.github/workflows/ci.yml` (new job `observability-config`),
  `.env.example`

**Interfaces:**
- Consumes:
  - the app's OTLP export and JSON logs (Tasks 1–7);
  - the queue gauges (Task 7);
  - `SOURCEHAVEN_MONITOR_ROLE_PASSWORD` (Task 9).
- Produces:
  - **`app-telemetry.env`.** Both the overlay and the M7 production file load it with `env_file:`
    for `api` and `worker`. It holds:
    - `SOURCEHAVEN_TELEMETRY_ENABLED=true`
    - `OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4318`
    - `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`
    - `OTEL_TRACES_SAMPLER=parentbased_traceidratio`
    - `OTEL_TRACES_SAMPLER_ARG=1.0`
  - **`collect.alloy`** is shared by both environments. Its environment variables are listed
    below.
    - `otelcol.receiver.otlp` listens on `0.0.0.0:4318` (HTTP) and feeds
      `otelcol.processor.batch`. That sends metrics to `otelcol.exporter.otlphttp.metrics` and
      traces to `otelcol.exporter.otlphttp.traces`; both are defined in `export.alloy`.
    - **Logs:**
      - `discovery.docker` uses `unix:///var/run/docker.sock`.
      - `discovery.relabel` keeps only containers whose `com.docker.compose.service` is `api`,
        `worker` or `alloy` (spec §6.4).
      - It sets the label `service` to `sourcehaven-api`, `sourcehaven-worker` or `alloy`. That
        matches the traces' `service.name`.
      - The logs then pass through `loki.source.docker` and `loki.process`. The latter's
        `stage.json` extracts `level` and `trace_id`, and `stage.labels` adds `level` only.
      - Finally `loki.write.default`, defined in `export.alloy`, sends them.
      - The labels are exactly `service`, `level` and `environment`. `environment` comes from
        `DEPLOYMENT_ENVIRONMENT` as a static label.
    - **Scrapes**, every 15 s:
      - `prometheus.exporter.unix`, reading `procfs_path`, `sysfs_path` and `rootfs_path` from
        `HOST_PROC`, `HOST_SYS` and `HOST_ROOT` with the defaults `/proc`, `/sys` and `/`;
      - `prometheus.exporter.cadvisor` (`docker_only = true`);
      - `prometheus.exporter.postgres`, with a DSN built from `POSTGRES_MONITOR_DSN`;
      - TEI at `embeddings:80/metrics` (job `tei`);
      - Caddy at `caddy:2020/metrics` (job `caddy`);
      - `prometheus.exporter.self` (job `alloy`).

      All of them forward to `prometheus.remote_write.default`, which is defined in `export.alloy`.
  - **`export.alloy`** reads these variables:
    - `PROMETHEUS_REMOTE_WRITE_URL` for `prometheus.remote_write.default`, which has
      `send_exemplars = true` and `external_labels = { host = sys.env("ALLOY_HOST") }`;
    - `PROMETHEUS_OTLP_URL` for `otelcol.exporter.otlphttp.metrics`;
    - `TRACES_OTLP_URL` for `otelcol.exporter.otlphttp.traces`;
    - `LOKI_PUSH_URL` for `loki.write.default`.
  - **`probe.alloy`:**
    - `prometheus.exporter.blackbox` with an `http_2xx` module probes `PROBE_URL` and
      `PROBE_URL` + `api/health/ready` every 30 s.
    - It also checks TLS expiry when the URL is HTTPS.
    - It forwards to `prometheus.remote_write.default`.
  - **The local overlay** (`compose.observability.yaml`):
    - `api` and `worker` get `env_file: deploy/observability/app-telemetry.env`.
    - **`alloy`** runs `grafana/alloy:v1.21.3` with `run --storage.path=/var/lib/alloy/data
      /etc/alloy`.
      - It mounts `collect.alloy`, `export.alloy` and `probe.alloy` into `/etc/alloy/` and
        `/var/run/docker.sock` read-only.
      - Its environment points the export variables at `otel-lgtm`:
        - `http://otel-lgtm:9090/api/v1/write`
        - `http://otel-lgtm:9090/api/v1/otlp`
        - `http://otel-lgtm:4318`
        - `http://otel-lgtm:3100/loki/api/v1/push`
      - The rest of its environment:
        - `ALLOY_HOST=app-server`
        - `DEPLOYMENT_ENVIRONMENT=development`
        - `PROBE_URL=http://caddy:8080/`
        - `POSTGRES_MONITOR_DSN=postgresql://sourcehaven_monitor:${SOURCEHAVEN_MONITOR_ROLE_PASSWORD:-}@db:5432/${POSTGRES_DB}?sslmode=disable`
      - It has a named data volume and no ports.
    - **`otel-lgtm`** runs `grafana/otel-lgtm:0.41.0`. It publishes only `127.0.0.1:3001:3000`
      and has a named volume at `/data`.
      - `PROMETHEUS_EXTRA_ARGS=--storage.tsdb.retention.time=3d`.
      - `LOKI_EXTRA_ARGS=-store.retention=72h -compactor.retention-enabled=true
        -compactor.delete-request-store=filesystem`.
      - Tempo keeps its default retention locally unless the pinned image's `tempo -help` lists
        a block-retention flag. Record which in the checkpoint.
      - The Grafana mounts come in Task 11.
    - Both new services get a `mem_limit`. Start with `alloy: 512m` and `otel-lgtm: 2g`, then
      set the final values from `docker stats` after Step 5 (spec §4.3).
    - `restart: unless-stopped`.
  - **`deploy/Caddyfile.dev`** gains the global `{ metrics }` option and an unpublished site
    `:2020 { metrics }`. Compose publishes only 8080.
  - **`scripts/check-observability.sh`** (bash, `set -euo pipefail`):
    - Image tags are variables at the top of the script.
    - First it checks that every tag also appears in the Compose files.
    - It then runs `alloy validate` on the app-server set (`collect`, `export` and `probe`, copied
      into a temporary directory), with the export variables set to dummy URLs.
    - It runs `docker compose -f compose.yaml -f compose.dev.yaml -f compose.observability.yaml
      config -q`, with placeholder variables in its environment.
    - Tasks 11 and 12 append their checks. It exits non-zero on the first failure.
  - **The `observability-config` job** in `ci.yml` runs `bash scripts/check-observability.sh` on
    `ubuntu-latest`.

- [ ] **Step 1: Write the check script and run it before the configs exist**

Run: `bash scripts/check-observability.sh`
Expected: FAIL naming the missing `deploy/observability/alloy/app-server/collect.alloy`

- [ ] **Step 2: Write the overlay, the env file, the three Alloy files and the Caddy change**

- [ ] **Step 3: Run the check to verify it passes**

Run: `bash scripts/check-observability.sh` (sandbox disabled: it needs Docker)
Expected: `observability config check passed`

- [ ] **Step 4: Start the stack and verify each signal arrives**

Run these with the sandbox disabled. Check the Docker VM's free disk first, and leave the owner's
`.env` unchanged: shell variables override it.

```bash
SOURCEHAVEN_MONITOR_ROLE_PASSWORD=devpassword docker compose -f compose.yaml -f compose.dev.yaml -f compose.observability.yaml up -d --build
```

Then ask one question and upload one PDF through `http://127.0.0.1:8080`. Query through
Grafana's data-source proxy:

```bash
curl -s -u admin:admin "http://127.0.0.1:3001/api/datasources/proxy/uid/prometheus/api/v1/query?query=..."
```

Expected:
- **Prometheus** returns non-empty results for:
  - `up{job="tei"}`, `up{job="caddy"}`, `pg_up`, `node_memory_MemTotal_bytes` and
    `probe_success`, all with `host="app-server"`;
  - `sourcehaven_answers_total`;
  - `http_server_request_duration_seconds_count{http_route!=""}`;
  - `sourcehaven_ingestion_queue_depth`.
- **Loki:** `{service="sourcehaven-api"} | json | trace_id != ""` returns lines.
- **Tempo:** a TraceQL search `{ name = "qa.answer" }` returns the question's trace.
- `docker compose ... logs alloy` shows no Docker API version error. This is the test of the
  API 1.41 negotiation.
- **cAdvisor:** `container_memory_working_set_bytes` has series per container. If not, record it
  as a local limitation in the checkpoint notes (ruling 5) and move on.
- `docker stats --no-stream` shows memory use, and the `mem_limit` values are set with about 50 %
  headroom.

- [ ] **Step 5: Commit**

```bash
git add compose.observability.yaml deploy/observability deploy/Caddyfile.dev scripts/check-observability.sh .github/workflows/ci.yml .env.example
git commit -m "Add the local observability overlay with Alloy and otel-lgtm"
```

---

### Task 11: Grafana provisioning, dashboards, alert rules and the demo path

**Files:**
- Create:
  - `deploy/observability/grafana/provisioning/datasources/datasources.yaml`
  - `deploy/observability/grafana/provisioning/dashboards/sourcehaven.yaml`
  - `deploy/observability/grafana/provisioning/alerting/rules.yaml`
  - `deploy/observability/grafana/dashboards/{overview,answers,ingestion,infrastructure,monitoring}.json`
- Modify:
  - `compose.observability.yaml`: the `otel-lgtm` mounts and data-source URL variables
  - `scripts/check-observability.sh`: a Grafana check

**Interfaces:**
- Consumes: the metric, label and log names produced by Tasks 1–10, as listed in the
  infrastructure facts.
- Produces:
  - **`datasources.yaml`** defines three data sources:
    - `prometheus` at `$PROMETHEUS_URL`, with exemplar trace-id destinations pointing at `tempo`;
    - `loki` at `$LOKI_URL`, with a derived field from `trace_id` that links to `tempo`;
    - `tempo` at `$TEMPO_URL`, with `tracesToLogsV2` set to data source `loki` and the custom
      query `{service=~"sourcehaven-.+"} |= "${__trace.traceId}"`, and `serviceMap` on
      `prometheus`.

    Locally it is mounted over
    `/otel-lgtm/grafana/conf/provisioning/datasources/grafana-datasources.yaml`, with the URLs
    `http://localhost:9090`, `http://localhost:3100` and `http://localhost:3200`.
  - **The dashboard provider** loads `/etc/sourcehaven/dashboards` into the folder `Sourcehaven`.
    Dashboards are mounted at that path in both environments.
  - **The dashboards**:
    - UIDs: `sh-overview`, `sh-answers`, `sh-ingestion`, `sh-infrastructure`, `sh-monitoring`.
    - Contents as in spec §7. They exclude cost panels, which come with M3.
    - Every query uses data-source UIDs, not names.
    - Overview has a time-to-first-token p95 panel with exemplars on, next to a table of the
      slowest `qa.answer` traces from TraceQL (`{ name = "qa.answer" } | select(duration)`). The
      table is the fallback route into the demo (spec §7).
  - **`rules.yaml`** holds one group, `sourcehaven`, with a 1 m evaluation interval. Each rule's
    query uses `datasourceUid`, and each is labelled `severity: page` or `severity: ticket`:

| Rule | Query (PromQL) | For |
|---|---|---|
| Site down | `min(probe_success) < 1` | 2m |
| No telemetry from the app server | `absent_over_time(up{host="app-server"}[5m])` | 0s |
| API errors | `sum(rate(http_server_request_duration_seconds_count{job="sourcehaven-api",http_response_status_code=~"5.."}[5m])) / sum(rate(http_server_request_duration_seconds_count{job="sourcehaven-api"}[5m])) > 0.05` | 10m |
| Slow answers | `histogram_quantile(0.95, sum by (le) (rate(sourcehaven_answer_time_to_first_token_seconds_bucket[5m]))) > 10` | 15m |
| Ingestion stuck | `max(sourcehaven_ingestion_queue_oldest_age_seconds) > 900` | 1m |
| TEI not ready | `max(up{job="tei"}) < 1` | 5m |
| Disk | `max(1 - node_filesystem_avail_bytes{fstype!~"tmpfs\|overlay"} / node_filesystem_size_bytes) > 0.85` | 10m |
| Container OOM | `sum(increase(container_oom_events_total[10m])) > 0` | 0s |
| Host memory | `max(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) > 0.9` | 10m |
| Certificate | `min(probe_ssl_earliest_cert_expiry) - time() < 14 * 86400` | 1h |
| Watchdog | `vector(1)` (always firing; M7 routes it to the dead-man's switch) | 0s |

  - Rule behaviour when data is missing:
    - "No telemetry" sets `noDataState: Alerting`.
    - Every other rule sets `noDataState: OK`, so a local stack without a TLS probe or OOM events
      stays quiet.
    - The LLM-cost rule is not written now; it comes with M3.
  - The Grafana check in `check-observability.sh`:
    - It validates every dashboard's JSON with `python3 -I -m json.tool`.
    - It starts `grafana/grafana:13.3.1` with the provisioning directories and dashboards mounted
      and the three URL variables set to unreachable hosts.
    - It waits for `/api/health`, then asserts:
      - each data-source UID exists (`/api/datasources/uid/<uid>`);
      - `/api/search?type=dash-db` contains all five dashboard UIDs;
      - `/api/v1/provisioning/alert-rules` returns all eleven rule titles.
    - It always removes the container.

- [ ] **Step 1: Extend the check script and run it before the files exist**

Run: `bash scripts/check-observability.sh`
Expected: FAIL naming the missing provisioning file

- [ ] **Step 2: Write the provisioning files and dashboards, and mount them in the overlay**

Build the dashboards in the local Grafana against live data, then export the JSON with
`"id": null` and fixed UIDs. Keep each one free of environment-specific values.

- [ ] **Step 3: Run the check to verify it passes**

Run: `bash scripts/check-observability.sh`
Expected: `observability config check passed`

- [ ] **Step 4: Walk the demo path locally (the acceptance gate of spec §10)**

Recreate `otel-lgtm` and ask a question with a slow scripted or real answer.
- **Path:**
  - On Overview, the time-to-first-token p95 panel shows exemplars.
  - Clicking one opens the trace in Tempo, where `qa.generate` shows its duration.
  - "Logs for this span" opens the turn's Loki lines, which carry the same `trace_id`.
- **If exemplars do not reach Prometheus** over the OTLP path, confirm the path starts from the
  slowest-traces table instead (spec §7 fallback), and record which one works.
- **Alerts:**
  - Stop `embeddings` for 6 minutes: "TEI not ready" fires in Grafana's alert list.
  - Restart it: the alert resolves.
  - "Ingestion stuck" stays quiet.

- [ ] **Step 5: Commit**

```bash
git add deploy/observability/grafana compose.observability.yaml scripts/check-observability.sh
git commit -m "Provision the Sourcehaven dashboards, data sources and alert rules"
```

---

### Task 12: Production monitoring stack, run once locally

**Files:**
- Create:
  - `deploy/observability/compose.monitoring.yaml`
  - `deploy/observability/prometheus/prometheus.yml`
  - `deploy/observability/loki/loki.yaml`
  - `deploy/observability/tempo/tempo.yaml`
  - `deploy/observability/alloy/monitoring/monitoring.alloy`
  - `deploy/observability/monitoring.env.example`
- Modify: `scripts/check-observability.sh` (production checks)

**Interfaces:**
- Consumes: `collect.alloy`, `export.alloy` and `probe.alloy` (Task 10); the Grafana
  provisioning and dashboards (Task 11).
- Produces:
  - **`compose.monitoring.yaml`** (Compose v2.10-compatible):
    - **`prometheus`** runs `prom/prometheus:v3.16.0` with `--config.file`,
      `--web.enable-remote-write-receiver`, `--web.enable-otlp-receiver` and
      `--enable-feature=exemplar-storage`.
      - Retention is `storage.tsdb.retention.time: 30d` in `prometheus.yml`.
      - Its `otlp:` block copies `otel-lgtm` 0.41.0's `promote_resource_attributes` and
        `keep_identifying_resource_attributes: true`, so labels match the local stack.
      - It scrapes `loki`, `tempo`, `grafana` and itself.
    - **`loki`** runs `grafana/loki:3.7.10`. It uses filesystem storage, the `tsdb`/`v13` schema,
      `retention_period: 336h`, `compactor.retention_enabled: true` and `delete_request_store:
      filesystem`.
    - **`tempo`** runs `grafana/tempo:3.1.1` with `-target=all`.
      - It uses local storage and receives OTLP over HTTP and gRPC under `distributor.receivers`.
      - `backend_worker.compaction.block_retention: 168h`.
      - The metrics-generator has `service-graphs` and `span-metrics` and remote-writes to
        `prometheus` with exemplars.
    - **`grafana`** runs `grafana/grafana:13.3.1` with the shared provisioning, data-source URLs
      `http://prometheus:9090`, `http://loki:3100` and `http://tempo:3200`, and dashboards at
      `/etc/sourcehaven/dashboards`.
      - `GF_AUTH_ANONYMOUS_ENABLED=false`, `GF_USERS_ALLOW_SIGN_UP=false`.
      - `GF_SECURITY_ADMIN_PASSWORD=${GRAFANA_ADMIN_PASSWORD:?…}`.
    - **`alloy`** runs `grafana/alloy:v1.21.3` with `monitoring.alloy` and `probe.alloy`.
      `PROBE_URL=${SOURCEHAVEN_PUBLIC_URL:?…}`.
    - **Published ports:** Grafana `${MONITORING_BIND_ADDRESS:?…}:3000`, Prometheus
      `${MONITORING_BIND_ADDRESS}:9090`, Loki `${MONITORING_BIND_ADDRESS}:3100` and Tempo OTLP
      HTTP `${MONITORING_BIND_ADDRESS}:4318`.
      - In production `MONITORING_BIND_ADDRESS` is the server's Tailscale IP. It is never
        `0.0.0.0`; state that in the comment at the top of the file.
    - Each service has named volumes, a `mem_limit` and `restart: unless-stopped`.
  - **`monitoring.alloy`** defines `prometheus.remote_write.default`, which writes to
    `http://prometheus:9090/api/v1/write` with `external_labels = { host = "monitoring" }`. It
    also runs:
    - `prometheus.exporter.unix`, with the host mounts;
    - `prometheus.exporter.self`;
    - Docker log collection for its own stack's containers, with labels `service` (the Compose
      service name), `level` and `environment`, sent to `http://loki:3100`.
  - **`monitoring.env.example`** holds placeholders for `MONITORING_BIND_ADDRESS`,
    `GRAFANA_ADMIN_PASSWORD` and `SOURCEHAVEN_PUBLIC_URL`, with a comment saying the real file is
    never committed.
  - **New checks in `check-observability.sh`:**
    - `promtool check config` (the prometheus image's entrypoint overridden to `promtool`);
    - `loki -config.file=… -verify-config`;
    - `tempo -config.file=… -config.verify`;
    - `alloy validate` on the monitoring set (`monitoring` + `probe`);
    - `docker compose -f deploy/observability/compose.monitoring.yaml --env-file
      deploy/observability/monitoring.env.example config -q`.

- [ ] **Step 1: Extend the check script and run it before the files exist**

Run: `bash scripts/check-observability.sh`
Expected: FAIL naming the missing `prometheus.yml`

- [ ] **Step 2: Write the production files**

- [ ] **Step 3: Run the check to verify it passes**

Run: `bash scripts/check-observability.sh`
Expected: `observability config check passed`

- [ ] **Step 4: Run the production stack once next to the app (a manual check, spec §10)**

- Start `compose.monitoring.yaml` with `MONITORING_BIND_ADDRESS=127.0.0.1` and Grafana on host
  port 3002.
- Restart the overlay's `alloy` with its four export variables pointed at
  `http://host.docker.internal:{9090,9090,4318,3100}/…`.
- Ask a question and upload a PDF.
- **Expected:**
  - In the production Grafana (`127.0.0.1:3002`), each of the five dashboards shows data.
  - The demo path of Task 11 Step 4 works.
  - `probe_success` is present, and the alert rules are listed without errors.
  - Stopping the monitoring stack for 2 minutes and restarting it loses no app-side metrics,
    because Alloy retries their export from memory for about five minutes. Check with a
    `sourcehaven_answers_total` range query.
    - *Correction after the run:* the write-ahead log replays only scraped metrics (remote write).
      App metrics, traces and logs are retried from memory for about five minutes. The 2-minute
      outage lost nothing, but a longer one or an Alloy restart would. See the design's §4.1.
- Record the results and memory figures for the checkpoint. Then stop the monitoring stack and
  restore the overlay's `alloy`.

- [ ] **Step 5: Commit**

```bash
git add deploy/observability scripts/check-observability.sh
git commit -m "Add the production monitoring stack and validate its configuration"
```

---

### Task 13: Documentation, design updates and checkpoint

**Files:**
- Create:
  - `deploy/observability/README.md` (the runbook)
  - `docs/superpowers/checkpoints/<date>-observability-stage-1-complete.md`
- Modify:
  - `README.md`: an "Observability" section
  - `docs/superpowers/specs/2026-11-21-observability-design.md`: the rulings, and status
    "stage 1 built"
  - `docs/superpowers/specs/2026-11-19-sourcehaven-design.md`: §12 and §15 M7

**Interfaces:**
- Consumes: the results recorded in Tasks 10–12.
- Produces: documentation only.

- [ ] **Step 1: Write the README section**
  - Write it in plain terms: what is collected and what never is (§5).
  - Add a Mermaid diagram of the local flow.
  - Give the start command, which includes `SOURCEHAVEN_MONITOR_ROLE_PASSWORD` in `.env`, and the
    Grafana URL `http://127.0.0.1:3001`.
  - Write the demo walkthrough as a numbered click path taken from Task 11 Step 4.
  - List the local limitations (ruling 5, Tempo retention).
  - Leave a placeholder sentence for screenshots, which are added later.

- [ ] **Step 2: Write the runbook** (`deploy/observability/README.md`)
  - Tailscale setup on both servers, and which addresses go into `MONITORING_BIND_ADDRESS` and
    the app server's export variables.
  - The Hetzner firewall: no inbound rule for the monitoring server.
  - The production Caddyfile's `:2020 { metrics }` site.
  - Backups: Hetzner backups protect the data volumes; Grafana's state is provisioned from the
    repository.
  - Upgrades: bump the tags in the Compose files and in `check-observability.sh` together, then
    run the check.
  - The M7 steps from spec §10.2, including the dead-man's switch decision and verifying each
    alert once.

- [ ] **Step 3: Update the designs**

- In the observability design:
  - Resolve each [U] with the verified fact, and record rulings 1–6 and the SQLAlchemy and
    httpx2 findings.
  - Correct §6.5 (TEI port) and §9 (one export file).
  - Set the status to "stage 1 built; M7 pending".
- In the parent design: §12 gets a line on JSON logging and the telemetry switch, and §15 M7
  includes the monitoring deployment of spec §10.2.

- [ ] **Step 4: Write the checkpoint**
  - Record what was built, the test and check commands that were run and their results, and the
    memory limits chosen.
  - Record which demo route works (exemplars or the TraceQL table), the cAdvisor and Tempo
    retention findings, deferred items (cost metrics with M3, the job trace link, Pyroscope) and
    the exact continuation step (M2 piece 3).

- [ ] **Step 5: Run every check and commit**

Run:
- `uv run pre-commit run --all-files`
- `uv run pytest`
- `uv run pytest -m integration`
- `SOURCEHAVEN_TEST_TELEMETRY=on uv run pytest -m integration`
- `bash scripts/check-package.sh`
- `bash scripts/check-observability.sh`

Expected: all PASS. Report any skip or failure in the checkpoint.

```bash
git add README.md deploy/observability/README.md docs/superpowers
git commit -m "Document the observability stack and record the stage 1 checkpoint"
```
