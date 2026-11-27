# Observability — design

- **Status:** approved by the owner on 2026-11-27; **stage 1 built; M7 pending** (§12 records what
  the build settled and corrected)
- **Date:** 2026-11-21
- **Parent:** [`2026-11-19-sourcehaven-design.md`](2026-11-19-sourcehaven-design.md) §12 (operations:
  logging, health; "advanced observability deferred"), §12.1 (hosting), §15 (M7), §16 (roadmap
  row "Advanced observability")
- **Size:** a project: app instrumentation, structured logging, a local observability stack,
  dashboards and alerts as code, and the production layout that M7 deploys

Tags as in the parent design: **[A]** agreed with the owner, **[P]** the designer's call, open to
correction, **[U]** to verify against current official sources during planning, **[B]** left to
the builder within the stated constraints.

## 1. Intent

The owner wants production-grade observability for Sourcehaven: metrics, logs and traces,
dashboards and alerting, on a stack the owner runs themselves [A]. It is private. Nobody on the
internet can reach it, and only the web app is public [A]. The owner will show it to potential
employers by screen-sharing during calls, so it should look and work like a real production setup
and make a clear, explainable story [A].

Sourcehaven will live in the cloud on **two servers** [A]: the app server (Caddy, web, api, worker,
Postgres, TEI) and a separate monitoring server. The monitoring survives the app server failing, so
it can tell you why the app is down [A]. For demos the same stack starts locally with Compose [A].

### 1.1 Goals

- **Traces:**
  - One trace per question: HTTP request, query embedding, retrieval, streamed generation, quote
    selection, storing the turn.
  - One trace per ingestion job: claim, parse, split, embed batches, publish.
- **Metrics:**
  - The API's request rate, errors and duration (RED).
  - LLM-specific numbers: time to first token, answer duration, tokens and cost, answer outcomes.
  - Ingestion: jobs, stage durations, queue depth and age, failures by code.
  - Embedding latency and errors.
  - Infrastructure: host, containers, Postgres, TEI, Caddy.
- **Logs:** the structured JSON logs that parent §12 specifies but that are not built yet; each
  line carries the trace id so a log line links to its trace.
- **Dashboards and alerts as code**, provisioned from files in the repository.
- **An outside view:** the monitoring server probes the public site, so "the app server is down" is
  detected even when the app cannot report it.
- **A local Compose overlay** that starts the whole stack on one machine with one command. The app
  and Alloy are configured exactly as in production; only the storage backend is the all-in-one
  `grafana/otel-lgtm` image instead of separate services (§4.2).
- **The production layout** (two servers, private transport, no public ports on monitoring) is
  specified now and deployed in M7.

### 1.2 Non-goals

- Renting servers or deploying them now. That is M7, and it needs the owner's go-ahead at the time.
- **Continuous profiling.** Optional later, as Pyroscope fed by Alloy, to be added if it adds
  something to a demo [A]. The layout leaves room for it (§9).
- Public or shared dashboards.
- Tracing or logging LLM prompts and answers, or tools that do (Langfuse and similar).
- A third-party error tracker (Sentry and similar).
- Formal SLO tooling beyond a few alert rules with clear thresholds.
- Horizontal scaling of the monitoring backends (Mimir, a Loki cluster); one node each is enough.

### 1.3 Anti-goals

- **Telemetry that leaks what parent §12 forbids logging:** document text, questions, answers,
  filenames, raw IP addresses, cookies or keys. Traces, span attributes, metric labels and logs all
  fall under the same rule (§5).
- **Monitoring reachable from the internet,** even behind a login.
- **Observability that harms the app.** A slow or missing collector or monitoring server must never
  block a request, delay a stream or fail ingestion. Export is asynchronous, bounded and
  drops data when it cannot deliver.
- **Metric labels that explode in number** (owner, document, turn or job ids as labels). Ids belong
  in traces and logs, not in metric labels.
- **A local demo setup that differs from production where it matters.** The app's telemetry
  settings, Alloy's collection configuration, the dashboards and the alert rules are the same files
  in both. Only Alloy's export targets and the backend container differ (§4.2).

## 2. Decisions so far

- Self-hosted Grafana stack on a separate monitoring server [A]:
  - **Prometheus** for metrics;
  - **Loki** for logs;
  - **Tempo** for traces;
  - **Grafana** for dashboards and alerting.
- **Grafana Alloy** as the collector on the app server. It receives OpenTelemetry data from the
  API and worker, collects host and container metrics and Docker logs, and scrapes TEI, Caddy and
  Postgres. Promtail is out: it reached end of life on 2026-03-02 and Alloy replaces it [A, verified
  2026-11-21].
- **OpenTelemetry** as the instrumentation standard in the app, for traces and metrics [A]. Switching
  later to a managed backend would then only change the collector's configuration.
- **Blackbox probing** of the public site from the monitoring server [A].
- **Tailscale** for private access to Grafana [A].
- **Hosting:**
  - Hetzner Cloud, as in parent §12.1; the owner agreed to two servers there [A].
  - The monitoring server is about 2 vCPU / 4 GB, at a few euros a month [P]. Prices are checked
    when renting.
- **Local backend:** the all-in-one `grafana/otel-lgtm` image (OpenTelemetry Collector, Prometheus,
  Loki, Tempo, Grafana in one container), with Alloy in front of it [A, 2026-11-27].
- **Production metrics store:** Prometheus on the monitoring server's local disk, with Loki and Tempo
  also on local disk and the server backed up [A, 2026-11-27]. `otel-lgtm` uses Prometheus too, so
  metric names and behaviour match between the demo and production. Mimir with object storage is
  the documented upgrade (§4.4).
- **No LLM auto-instrumentation** (OpenLLMetry/Traceloop and similar). It records prompts and answers
  by default, which the privacy rules forbid. The app's own spans follow OpenTelemetry's GenAI
  semantic conventions instead [A, 2026-11-27].
- Optional later: continuous profiling with Pyroscope [A].

## 3. Approaches considered

**Where the stack runs** [A, owner chose the first]:

- **Self-hosted Grafana stack on a separate server (chosen).** The monitoring survives an app
  server failure, everything stays on the owner's infrastructure, and the owner runs the whole stack,
  which is the point of the demo. Cost: a small second server and its upkeep.
- **Grafana Cloud.** The least to run, and a free tier fits this size. But telemetry leaves the
  owner's servers for a third party, the privacy page would have to say so, and it shows less of the
  owner's own operations skill.
- **The same stack on the app server.** No second server, but the monitoring goes down with the
  server it watches, and it takes about 1–1.5 GB of RAM from TEI and Postgres on an 8 GB machine.

**Components** [A, the owner accepted the picks]. Alternatives that were weighed and dropped:

- **Collector:** the OpenTelemetry Collector (contrib distribution) is vendor-neutral, but host,
  container and log collection would need extra pieces.
- **Metrics:** Mimir is built to scale out, which is overkill on one node. VictoriaMetrics is
  lighter, but less standard to show.
- **Logs:** VictoriaLogs is lighter but newer and less known. OpenSearch or ELK is too heavy for a
  4 GB server.
- **Traces:** Jaeger v2 is solid, but adds a second UI.
- **Alerting:** Prometheus Alertmanager is the classic choice, but it does not cover log-based alerts.
- **Private access:** WireGuard configured by hand means more setup; an SSH tunnel is clumsy during
  calls.
- **Metrics store, Prometheus or Mimir** (compared with the owner on 2026-11-27):
  - Mimir is built for many clusters, long retention on object storage, high availability and
    multi-tenancy.
  - Its docs present single-process ("monolithic") mode for getting started and development, and
    recommend the multi-component mode for production. Its local-filesystem storage works only on a
    single node.
  - At Sourcehaven's size (one app server, a few thousand series, 30 days) Prometheus is the
    standard fit, and Mimir solves problems the project does not have yet. Mimir stays the upgrade
    path (§4.4).
- **Object storage:**
  - Loki, Tempo and Mimir can all use an S3-compatible store.
  - A store in a container on the monitoring server (Garage or SeaweedFS) gives the S3 interface but
    still writes to that server's disk, so it adds no durability.
  - MinIO is ruled out: official community images stopped in late 2025 and the repository was then
    archived.
  - Real durability would come from Hetzner Object Storage, part of the Mimir upgrade (§4.4).
- **Local backend:**
  - Separate Prometheus, Loki, Tempo and Grafana containers would mirror production exactly, but use
    several gigabytes of memory next to TEI and Postgres on a laptop.
  - `grafana/otel-lgtm` runs them in one container in seconds; Grafana documents it for
    development, demos and testing, not production.
  - Keeping Alloy in front of it preserves parity where it matters.
- **Vendors:** Datadog and New Relic are paid and lock you in. SigNoz and OpenObserve are
  all-in-one but less standard.

## 4. Architecture

### 4.1 Production (two servers, deployed in M7)

```mermaid
flowchart LR
    subgraph app["App server (public: Caddy :443 only)"]
        api["api (FastAPI)"] -- "OTLP" --> alloyA["Alloy"]
        worker["worker"] -- "OTLP" --> alloyA
        alloyA -. "scrape" .-> tei["TEI"]
        alloyA -. "scrape" .-> caddy["Caddy"]
        alloyA -. "query" .-> pg[("Postgres")]
        alloyA -. "Docker logs, host and container metrics" .-> docker["Docker / host"]
    end
    subgraph mon["Monitoring server (no public ports)"]
        prom["Prometheus"]
        loki["Loki"]
        tempo["Tempo"]
        grafana["Grafana"] --> prom & loki & tempo
        alloyM["Alloy: blackbox probe, self-monitoring"] --> prom
    end
    alloyA -- "remote write" --> prom
    alloyA -- "push" --> loki
    alloyA -- "OTLP" --> tempo
    alloyM -- "HTTPS probe" --> caddy
    owner["Owner's laptop"] -- "Tailscale" --> grafana
```

- **Direction of data:** the app server pushes to the monitoring server: Prometheus remote write,
  Loki push, OTLP to Tempo. Push keeps the monitoring server free of inbound access to the app
  server. How much survives an outage differs by signal (the next bullet) [P].
- **Durability, corrected after the build (2026-11-27):**
  - Alloy's write-ahead log on disk buffers the **scraped metrics** that it sends by remote write
    (host, containers, Postgres, TEI, Caddy).
  - **App metrics, traces and logs** (OTLP exporters and Loki push) are retried from memory for
    about five minutes. An outage longer than that, or an Alloy restart during one, loses what had
    not been sent. Cumulative counters recover their totals afterwards; the traces and log lines of
    the gap are lost.
  - A two-minute outage lost nothing in the local run of the production stack.
  - Whether to add a file-backed queue to Alloy's OpenTelemetry exporters is **open for M7** (the
    owner decides, §12.5). The earlier wording, that the write-ahead log buffers everything, was
    wrong.
- **Transport between servers:** both servers join the same Tailscale network, and the app server's
  Alloy sends to the monitoring server's Tailscale address. That traffic is encrypted, and neither
  server opens a port for it [P]. Hetzner's private network is not required. If the owner prefers
  it, it works with the same configuration and different addresses, but the traffic is unencrypted
  unless TLS is added.
- **Access:**
  - Grafana, Prometheus, Loki and Tempo's OTLP port are published only on the monitoring server's
    Tailscale address, `MONITORING_BIND_ADDRESS`, never `0.0.0.0` (Docker's published ports bypass
    host firewalls). **As built, they do not listen on localhost:** Grafana reaches the three
    backends on the Compose network, so localhost is not needed. A second `127.0.0.1` mapping can be
    added for local `curl` [P].
  - The Hetzner firewall allows no inbound traffic to the monitoring server at all; Tailscale works
    over outbound connections [P; still to confirm on the real servers at M7: Tailscale's NAT traversal
    on Hetzner].
  - Grafana keeps its own login on top of Tailscale. Anonymous access is off and sign-up is off.
- **The outside probe:**
  - The monitoring server's Alloy runs a blackbox probe of the public URL (`/` and
    `/api/health/ready`) every 30 s through the public internet, as a visitor would.
  - It also checks the TLS certificate's expiry.
- **Watching the monitoring server** [P, after the builder check]:
  - Every alert is evaluated and sent from the monitoring server, so a dead monitoring server would
    be silent.
  - A Grafana "watchdog" rule that always fires sends a heartbeat every few minutes to an external
    dead-man's switch: Healthchecks.io's free tier, or a self-hosted Healthchecks.
  - The switch emails the owner when the heartbeats stop.
  - The heartbeat carries no data. The choice between the hosted and self-hosted switch is made at M7.
- **Telemetry about telemetry:**
  - An alert fires when no data has arrived from the app server for a few minutes. That covers the
    app server being down, Alloy being down, or the tunnel being broken.
  - The monitoring server scrapes its own components (Prometheus, Loki, Tempo, Grafana, Alloy) and
    its host.

### 4.2 Local (Compose overlay, for development and demos)

```
api, worker --OTLP--> Alloy --OTLP metrics--------> otel-lgtm: Prometheus
                       |      --OTLP traces--------> otel-lgtm: collector -> Tempo
                       |      --remote write, Loki push--> Prometheus, Loki
                       |  scrape TEI, Caddy, Postgres; host, container and Docker log data
Grafana UI: 127.0.0.1:3001 only
```

- **Starting it:** a `compose.observability.yaml` overlay adds two services, `alloy` and `otel-lgtm`,
  to the existing stack [A]. It is started with
  `docker compose -f compose.yaml -f compose.dev.yaml -f compose.observability.yaml up -d`, or a
  short helper [B].
- **Ports:** nothing but Grafana's UI is published, and only on `127.0.0.1`. The API and worker
  reach Alloy on the Compose network, and Alloy reaches `otel-lgtm` by service name. Traces go to its
  built-in collector (`http://otel-lgtm:4318`), because its Tempo receives OTLP only on loopback.
  The OTLP ports are never published, so they cannot clash with the collector inside `otel-lgtm`
  [P].
- **Same in both environments, from `deploy/observability/`:**
  - the app's telemetry settings and Alloy's collection configuration (receivers, scrapes, log
    collection, the privacy-related relabelling);
  - the dashboards and the alert rules;
  - the data-source UIDs, and Alloy's export file (ruling 1 in §12.1).
- **Different in each environment, as built:** only the URLs. Both environments use the same
  protocols (app metrics as OTLP to Prometheus's OTLP receiver, scraped metrics by remote write,
  logs by Loki push, traces as OTLP), so metric names, labels and log labels are identical. One
  `export.alloy` reads its four URLs from environment variables. This replaces the two export files
  that this design first proposed.
- **Dashboards and alerts in `otel-lgtm`:** the dashboards and alert rules are mounted from the
  repository into the image's Grafana provisioning directories
  (`/otel-lgtm/grafana/conf/provisioning/{datasources,dashboards,alerting}`). The image keeps extra
  files there. The repository's `datasources.yaml` is mounted over the image's own data-source file.
- **Pinning:** `otel-lgtm` is pinned to 0.41.0. Its metrics backend is Prometheus 3.16, started with
  the OTLP and remote-write receivers and exemplar storage; older tags used Mimir.
- **Retention:** 3 days, set through the image's `PROMETHEUS_EXTRA_ARGS`, `LOKI_EXTRA_ARGS` and
  `TEMPO_EXTRA_ARGS` (Tempo's `-backend-worker.compaction.block-retention=72h`). See §12.2 for the
  one unverified detail.
- **What the local demo cannot show:**
  - The blackbox probe and the "no telemetry from the app server" alert run on the monitoring
    server; locally the probe can target the local Caddy from Alloy instead [B].
  - Host and container metrics on a Mac show Docker Desktop's VM, not the Mac. That is acceptable
    for demos (ruling 5 in §12.1).
- **Compatibility:** local Docker is Engine 20.10 with Compose v2.10. The overlay must use only
  features those versions support; for example, no `include:` and no newer `depends_on` options [P].

### 4.3 Retention and size

- **Production retention:** metrics 30 days, logs 14 days, traces 7 days [P]. Local: 3 days.
- **Expected volume:** at modest traffic the monitoring server stays well inside 2 vCPU / 4 GB and
  a 40 GB disk.
- **Memory limits:** each component has a Compose memory limit so that none can starve the others.
  The values were set by measuring the local runs (§12.4). Re-measure them in M7 after hours of
  running.
- **Backups:** the monitoring server is backed up (Hetzner snapshots or backups) so its data survives
  a disk failure [P]. Grafana's own state is provisioned from the repository, so the data volumes are
  what the backups protect.

### 4.4 Upgrade path: Mimir and object storage (not built now)

Move to Mimir, with Loki and Tempo on object storage, when any of these happens [A, 2026-11-27]:

- a second app server, or several environments sending to one monitoring server;
- retention beyond a few months;
- a need for highly available monitoring.

The upgrade:

- **Storage:** Mimir replaces Prometheus. Mimir, Loki and Tempo store in a Hetzner Object Storage
  bucket, which is a separate failure domain.
- **App server:** only Alloy's export targets change. The app itself does not change.
- **Grafana:** the metrics data source points at Mimir, which accepts the same PromQL, so dashboards
  and alert rules stay as they are.
- **Locally:** Garage in a container can stand in for the bucket if the upgrade needs testing.

## 5. Privacy rules for telemetry

These extend parent §12's "never logged" list to every signal [P]:

- **Allowed:**
  - ids (owner, session, document, version, job, turn, conversation);
  - route templates (`/api/conversations/{conversation_id}/turns`, never the raw path with query);
  - HTTP method and status;
  - durations and sizes; token counts and cost;
  - model and embedding configuration names;
  - error codes and exception class names;
  - page counts, passage counts, similarity scores.
- **Forbidden:**
  - document text, passage text, questions, answers, quotes, prompts;
  - filenames and display names;
  - raw IP addresses (including OpenTelemetry's `client.address` and `net.peer.ip`);
  - user agents;
  - cookies, `Authorization` and other headers;
  - SQL parameters;
  - exception messages from parsers or the embedder, which can quote the document. Only the class
    name is kept, as the ingestion code already does.
- **Enforcement in code:**
  - Instrumentations are configured to capture no headers or bodies.
  - A span processor removes forbidden attributes by name before export (an allowlist of attribute
    prefixes is the builder's choice, [B]).
  - SQL statements are recorded without parameters, and SQLAlchemy's comment injection stays off.
  - Exceptions are recorded on spans as type only, never with the message.
- **Enforcement in tests:** a test drives a full question and an ingestion through the app with
  telemetry exported to in-memory exporters. It asserts that the question text, answer text,
  passage text, filename and client IP appear in no span attribute, event, metric label or log
  record (§8).
- **Metric labels** are limited to small fixed sets: route template, method, status class, model,
  outcome, stage, error code, document kind. Ids never become labels.
- **Privacy page (M6):** it states that operational telemetry, without content, is kept on the
  operator's own servers for at most 30 days.

## 6. Application instrumentation

### 6.1 Setup

- **Packages:** OpenTelemetry API, SDK and OTLP exporter (1.45.2) plus the FastAPI and httpx
  instrumentations (0.66b2) are the **runtime dependencies**. Production containers need them [P].
  There is no SQLAlchemy instrumentation and no logging instrumentation (§12.1).
  - Python 3.14 support was confirmed from the packages' metadata: all declare `>=3.10`, carry the
    3.14 classifier and are pure Python.
  - The project rule forbids downgrading Python. If a needed package does not support 3.14, stop and
    report it to the owner.
- **Configuration:**
  - The standard `OTEL_*` environment variables (`OTEL_EXPORTER_OTLP_ENDPOINT`,
    `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_TRACES_SAMPLER` and so on), plus one
    switch, `SOURCEHAVEN_TELEMETRY_ENABLED` (default `false`) [P].
  - When the switch is off, nothing is exported and the OpenTelemetry API's no-op providers make
    the instrumentation free. Tests and the plain dev stack run that way.
- **Where it is set up:** telemetry is configured once in the composition root (`composition.py`)
  for both the `serve` and `worker` commands. That is where parent §12 already places the logging
  configuration.
- **Resource:** `service.name` is `sourcehaven-api` or `sourcehaven-worker`; also
  `service.version` (the package version) and `deployment.environment` (`development`,
  `production`).
- **Sampling:**
  - Parent-based, sampling every trace by default, which suits modest traffic [P].
  - The rate can be configured through `OTEL_TRACES_SAMPLER_ARG`.
  - Health-check requests are not traced.
- **Export:**
  - Batch processors with bounded queues and short export timeouts.
  - When the collector is unreachable, telemetry is dropped and the app carries on (anti-goal).
  - Shutdown flushes with a time limit so it does not hold up the API's 30 s graceful shutdown.

### 6.2 Traces

- **Automatic:**
  - FastAPI server spans per request;
  - a span per database statement, from the app's own listener on SQLAlchemy's cursor events (§12.1).
    It records the statement with placeholders and no parameters, and **only inside an existing
    trace**: untraced health probes, worker polling and startup create no one-span traces;
  - httpx client spans for TEI calls, and httpx2 client spans for OpenAI calls (the `openai`
    package uses `httpx2`, which the httpx instrumentation alone does not see).
- **Manual spans** in the app's own terms [P; names are the builder's within these]:
  - **Question:** `qa.answer` (the whole turn, ending when the stream ends or is cancelled).
    Children:
    - `qa.embed_query`;
    - `qa.retrieve`, with candidate and selected counts and the top similarity;
    - `qa.generate`;
    - `qa.select_quotes`, with the outcome: selected, fallback or timeout;
    - `qa.store_turn`.
  - **Generation:**
    - The `qa.generate` span follows OpenTelemetry's GenAI semantic conventions (Development
      status) where they fit: `gen_ai.provider.name` (which replaced `gen_ai.system`),
      `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`,
      `gen_ai.usage.output_tokens` and `gen_ai.response.finish_reasons`. The app defines the names
      itself, because the Python constants sit in a private, deprecated module.
    - No prompt or completion content.
    - The time to first token is the span attribute `gen_ai.response.time_to_first_chunk`
      (seconds), not an event, as the conventions now define it.
  - **Ingestion:** `ingest.job`, with children `ingest.parse`, `ingest.split`, `ingest.embed` (one
    child per batch) and `ingest.publish`. Attributes: page count, passage count, attempt number,
    error code.
- **Streaming:** the request span and `qa.answer` stay open until the SSE stream finishes, so a
  trace shows the whole answer, including time to first token.
- **The worker:** a job claimed from the Postgres queue starts a new trace. Linking it back to the
  upload request's trace needs a column on the job row. **The owner decided on 2026-11-27 that the
  link stays deferred.**
- **Request id:** the trace id is the request id that parent §12 asks for. It is returned in the
  `x-request-id` response header, except for unhandled-exception 500 responses, whose log line
  still carries the trace id.

### 6.3 Metrics

Exported over OTLP to Alloy, which forwards them to Prometheus. Names follow OpenTelemetry
conventions and appear in Prometheus with units as suffixes [P]. Prometheus 3.16's OTLP receiver turns the unit `s`
into `_seconds`, adds `_total` to counters and sets `job` from `service.name`, for example
`sourcehaven_answer_time_to_first_token_seconds_bucket`, `sourcehaven_answers_total` and
`http_server_request_duration_seconds_bucket`. Alloy's own OTLP receiver also exports an
`http_server_request_duration_seconds` series, so app queries filter on `job="sourcehaven-api"`.

| Instrument | Kind | Labels |
|---|---|---|
| HTTP server duration (from the FastAPI instrumentation) | histogram | route, method, status class |
| `sourcehaven.answer.time_to_first_token` | histogram (s) | model |
| `sourcehaven.answer.duration` | histogram (s) | model, outcome |
| `sourcehaven.answers` | counter | outcome: complete, no_evidence, failed, interrupted (cancelled added with M3's cancel) |
| `sourcehaven.llm.tokens` | counter | model, direction: input, output |
| `sourcehaven.llm.cost` | counter (USD) | model — **added in M3** |
| `sourcehaven.retrieval.duration` | histogram (s) | — |
| `sourcehaven.quotes.selection` | counter | outcome: selected, fallback, timeout |
| `sourcehaven.embedding.duration` | histogram (s) | kind: query, documents |
| `sourcehaven.embedding.errors` | counter | kind, error: unavailable, rejected |
| `sourcehaven.ingestion.jobs` | counter | outcome, error code |
| `sourcehaven.ingestion.stage.duration` | histogram (s) | stage: parse, split, embed, publish |
| `sourcehaven.ingestion.queue.depth` | gauge | state: queued, running |
| `sourcehaven.ingestion.queue.oldest_age` | gauge (s) | — |
| `sourcehaven.streams.active` | up-down counter | — |

- **Recording rules, as built:**
  - A stream that ends because of the model's length limit counts as `interrupted` (with an error
    code on the span), as the stored turn does.
  - The retrieval and ingestion stage durations are recorded only when the step succeeds.
    Failures are counted, not timed.
- **Queue gauges:** the worker reads the queue gauges with one cheap query each export interval.
  It runs as the maintenance role or through a narrow function, because the queue spans owners [B].
- **Instrument what exists now** [P, after the builder check]:
  - Today the app stores token counts but never writes `cost_micro_usd`. Prices, the spending
    ledger and the daily cap are M3 (parent §9, §15).
  - So stage 1 emits tokens, not cost. The cost counter, the cost panels and the cost alert arrive
    with M3, which writes `cost_micro_usd`, exports the daily cap as a gauge and uses the ledger's
    UTC day. The counter then reads the same stored cost, so dashboards and the ledger agree.
  - Answer outcomes come from the turn's final state, plus `no_evidence` for the path that answers
    "I couldn't find information…" without calling the model (`NO_EVIDENCE_ANSWER` in
    `qa/service.py`, which stores the turn as `complete`). `cancelled` is added with M3's cancel.

### 6.4 Logs

- **Formatter:** the JSON formatter from parent §12, built now. Fields: timestamp, level, logger,
  message, `trace_id`, `span_id`, service, plus the ids and codes §5 allows [P].
  - An exception is logged as its class name and a `stack` of `file:line in function` frames,
    **without source lines**, because source lines can hold literals such as document text.
  - The request line's `route` is resolved the way OpenTelemetry resolves `http.route`, through
    FastAPI's route matching, so nested routers give the full template.
- **Where it is configured:** in the composition root for `serve` and `worker`. Uvicorn's access
  log stays off (as today), and the request span plus one structured line per request replace it.
- **Which containers' logs are shipped** [P, after the builder check]: only `api` and `worker`,
  whose logs follow §5, plus the observability components' own logs.
  - Caddy, Postgres, TEI and `web` logs are not shipped. Caddy access logs carry raw IPs, user
    agents and URIs. Postgres error logs can carry statements and parameter values.
  - Those services are covered by metrics and the blackbox probe instead. Their logs stay readable
    with `docker logs` on the server.
  - Shipping them later needs a scrubbing step and its own privacy test.
- **Destination:** logs go to stdout; Alloy collects them from Docker and sends them to Loki.
  Labels: `service`, `level`, `environment` only; everything else is in the JSON body and
  queryable [P]. Loki 3.7 adds a `service_name` label by default. The production `loki.yaml`
  switches it off (`discover_service_name: []`), and the local `otel-lgtm` keeps it as a copy of
  `service`, so no data differs.
- **Today:** the app configures no logging, so only warnings reach stderr through Python's
  last-resort handler. Building the formatter is part of this work.

### 6.5 Infrastructure metrics (collected by Alloy on the app server)

- Host: Alloy's built-in node-exporter component.
- Containers: Alloy's cAdvisor component, with the Docker socket mounted read-only. This is a known
  privilege: Alloy runs with a minimal configuration and no published ports [P].
  - cAdvisor also needs `/sys` and, to register each container, its read-write layer id from
    `/var/lib/docker/image/overlay2/layerdb/mounts`, both read-only. Without them it sees only its
    own container, on Linux as well as on Docker Desktop. Only that directory is mounted, not all
    of `/var/lib/docker`, which would give Alloy direct file access to every volume (uploads, the
    database); cAdvisor's "disk" metrics, which read the layers, are disabled instead (§12.3).
  - Container labels are not stored, except the Compose service name, so the label set stays small.
- **Postgres:**
  - Alloy's Postgres exporter component.
  - It connects as a new `sourcehaven_monitor` role that holds only `pg_monitor`. The role is created
    by `sourcehaven migrate`, with its password from the environment, like the other roles
    [P]. `pg_monitor` plus an explicit `CONNECT` is enough for the metrics wanted. Only the
    exporter's default collectors run, because none reads query text.
  - That role cannot read visitor tables.
- **TEI:** scraped on its **API port**, `embeddings:80/metrics`. TEI 1.9 serves `/metrics` there, not
  on a separate Prometheus port, which corrects this section's first version.
- **Caddy:** the global `metrics` option, with the metrics served by a separate unpublished site,
  `:2020 { metrics }`, on the Compose network. The admin endpoint stays private, and the public site
  never serves them.
- **The monitoring server** scrapes its own host and components the same way.

## 7. Dashboards and alerts

All are provisioned from `deploy/observability/grafana/` as files (data sources, dashboards as
JSON, alert rules, contact points). **Alert rules are Grafana-managed**, written as Grafana
alerting provisioning YAML, because Grafana is the alerting engine (§3) and some rules use Loki.
Prometheus rule files are not used [P, after the builder check]. **Data sources have fixed UIDs**
that are the same in `otel-lgtm` and production, so the shared dashboards work in both. The UIDs are
`otel-lgtm`'s own: `prometheus`, `loki` and `tempo`. One `datasources.yaml`, with its URLs from
environment variables, serves both environments. Editing in the Grafana UI is for exploration;
changes that matter are exported back to the repository [P].

**Dashboards:**

1. **Overview:** whether the site is up (blackbox), request rate, error ratio, p50/p95 latency,
   time to first token, answers by outcome, ingestion queue age, and the firing alerts.
2. **Answers and LLM:** tokens per hour and day (cost and cost against the daily cap once M3's
   cap exists); generation latency; no-evidence refusals; quote-selection fallbacks.
3. **Ingestion:** jobs by outcome and error code, stage durations, queue depth and oldest age,
   embedding throughput.
4. **Infrastructure:** host CPU, memory, disk, network; containers; Postgres connections, locks and
   size; TEI request latency; Caddy.
5. **Monitoring health:** ingestion into Prometheus, Loki and Tempo, Alloy's own health, disk usage
   of the monitoring server.

- **Moving between signals:** a latency spike leads to example traces (exemplars) and from a trace
  to its logs, through `trace_id` [P].
  - **Verified:** exemplars do survive the OTLP → Prometheus path, so the exemplar route is the one
    that works, and it was walked through the query APIs (not clicked in a browser).
  - The Overview also keeps a panel listing the slowest `qa.answer` traces from a TraceQL query next
    to the latency chart, as the fallback; it is the same acceptance gate, and it works as well.
  - The preferred demo path:
  ```
  Overview: p95 time to first token jumps
    → click an exemplar → the trace shows qa.generate waiting 6 s
    → "logs for this span" → the turn's log lines in Loki
  ```
- **Contact point:** email or Telegram, chosen by the owner when M7 deploys [P]. Locally, alerts
  show in Grafana only.

**Alert rules** [P; thresholds are starting values to tune]:

| Alert | Condition |
|---|---|
| Site down | the blackbox probe fails for 2 minutes |
| No telemetry from the app server | no samples from the app server's Alloy for 5 minutes |
| API errors | 5xx share above 5 % for 10 minutes |
| Slow answers | p95 time to first token above 10 s for 15 minutes |
| Ingestion stuck | the oldest queued or running job is older than 15 minutes |
| TEI not ready | TEI's readiness or scrape fails for 5 minutes |
| Disk | above 85 % on either server (FUSE file systems, `fuse\..+`, are excluded) |
| Memory | a container restarted with OOM, or host memory above 90 % for 10 minutes |
| LLM cost | today's cost (UTC day) above 80 % of the daily cap — **added in M3** with the cost metric and a cap gauge |
| Certificate | the public certificate expires within 14 days |
| Watchdog | always fires; routed to the dead-man's switch at M7 (§4.1) |

- **As built:**
  - Eleven rules, in one group evaluated every minute. Each rule's condition is a math expression
    that fires on any returned series, because several queries return the value 0 when their
    condition holds (for example `min(probe_success) < 1`) and Grafana treats 0 as normal.
  - **No telemetry** uses `noDataState: OK`, not Alerting. `absent_over_time` returns an empty
    result while data arrives, which Grafana reports as "no data", so Alerting would fire
    permanently. This corrects the plan. It fires when the series goes absent, verified by silencing
    the host. If Prometheus itself is unreachable, `execErrState: Error` covers it.
  - The **Disk** rule and the dashboards exclude FUSE file systems: on Docker Desktop the bind-mounted
    files are the Mac's own disk, and on Linux they are never the server's.
  - "Memory" is split in two rules: Container OOM and Host memory.

## 8. Testing and checks

- **Unit tests** (offline, in-memory OpenTelemetry exporters and metric reader):
  - the JSON log formatter's fields and the trace id it injects;
  - telemetry off means no exporter is created;
  - the manual spans and metrics for a question and an ingestion (names, allowed attributes,
    outcome labels), using the existing fakes;
  - the privacy test in §5.
- **Integration (existing Compose-backed suite):** a question through the real API with telemetry
  on and an in-memory or file exporter produces one trace with the expected spans, and the stream
  is not delayed by export.
- **Configuration checks in CI:**
  - `promtool check config` for the production Prometheus configuration;
  - a check that Grafana loads the provisioned dashboards, data sources and alert rules without
    errors, by starting Grafana with them in CI and reading its provisioning log or API [B];
  - Alloy's configuration validation;
  - Loki's and Tempo's `-verify-config` (or each tool's equivalent);
  - JSON validity of the dashboards.

  These run with the tools' pinned container images, from `scripts/check-observability.sh`
  (CI job `observability-config`): `alloy validate <dir>`, `promtool check config`, Loki
  `-verify-config`, Tempo `-config.verify=true`, and `docker compose config` for both Compose
  files. The script also fails if the monitoring Compose file publishes a port without a bind
  address, if the pinned Grafana plugins differ from what Grafana reports, or if an alert
  expression does not parse. The CI `integration` job runs twice, with telemetry off and on.
- **Manual demo check:** a short script or README section that starts the local stack, asks a
  demo question, uploads a document, and lists what to click to show each signal.
- Pre-commit keeps its current hooks. The configuration checks run in CI, and locally through a
  helper, not in the commit hook (they need Docker) [P].

## 9. Repository changes

- `src/sourcehaven/`:
  - a `telemetry` module (setup, privacy processor, meters);
  - the logging configuration;
  - manual spans and metrics in `qa/`, `ingestion/`, `embeddings/` and the worker.
- `pyproject.toml`: the OpenTelemetry runtime dependencies (after the 3.14 check); `uv.lock`.
- A migration or `migrate` change for the `sourcehaven_monitor` role, and its password in
  `.env.example`.
- `deploy/observability/`:
  - `alloy/`: the shared app-server collection configuration (`collect.alloy`), one
    environment-driven export file (`export.alloy`), the blackbox probe (`probe.alloy`) and the
    monitoring server's own configuration (`monitoring.alloy`);
  - `prometheus/`, `loki/`, `tempo/`, used in production only;
  - `grafana/provisioning/` with data sources, dashboards and alerting, `grafana/dashboards/`, and
    `grafana/grafana.env` (pinned plugins, no outbound features);
  - `README.md`, the runbook.
- `compose.observability.yaml`, the local overlay with `alloy` and `otel-lgtm`.
- The monitoring server's Compose file (`deploy/observability/compose.monitoring.yaml`), with
  Prometheus, Loki, Tempo, Grafana and Alloy for probing and self-monitoring; used in M7.
- **Image pins:** every image is pinned by version tag or digest, as parent §12 requires (§12.2 lists
  the versions).
- `.env.example`: the telemetry switch and the endpoint variables.
- **Docs:**
  - A README section "Observability" with a diagram, the local start command and, later,
    screenshots.
  - A runbook section for the monitoring server: Tailscale setup, the firewall, backups of Grafana's
    state (not needed for the data itself), and upgrades.
- **Room for profiling later:** a Pyroscope service on the monitoring server and Alloy's profiling
  components, or the Python SDK, can be added without changing anything above [A: optional later].

## 10. Delivery

Two stages, so the local part is useful before any server exists [P]. **Stage 1 is built (2026-11-27)
and M7 is pending.** The stage 1 checkpoint is
`docs/superpowers/checkpoints/2026-11-27-observability-stage-1-complete.md`.

1. **Now (before M3):**
   - the instrumentation, the JSON logging and the privacy tests;
   - the local overlay, the dashboards, the alert rules and the configuration checks.
   - Done when the demo path in §7 works locally, the privacy test passes, and the app's existing
     suites pass with telemetry on and off.
   - **The production stack is also run once locally** (`compose.monitoring.yaml` next to the app
     stack, with Alloy using its production export file pointed at it). This proves that remote
     write, the Loki push, Tempo over OTLP, the dashboards and the alert rules work against the real
     separate services, not only `otel-lgtm`. It is a manual check recorded in the checkpoint, not
     a CI job [P, after the builder check].
2. **M7:**
   - rent the monitoring server (owner's go-ahead) and set up Tailscale and the firewalls;
   - deploy `compose.monitoring.yaml` and point the app server's Alloy at it;
   - set the contact point and verify every alert fires once, by stopping a container, filling a
     test disk and so on.
   - The steps, with the open owner decisions, are in the runbook, `deploy/observability/README.md`.
   - Parent §15's M7 and §12 are amended to include this.

## 11. Left to the builder

- Module layout of the telemetry code and the exact span and attribute names, within §6.
- The attribute allowlist mechanism (§5), and whether jobs carry a trace link (§6.2).
- Memory limits per component, set from local measurement (§4.3).
- Dashboard layout and panel details, within §7's contents.
- How the configuration checks run in CI (§8).
- The local start helper (§4.2).

## 12. Stage 1 as built (2026-11-27)

What building stage 1 settled or changed. Where it differs from the text above, this section and the
corrected sections win.

### 12.1 Plan rulings

1. **One environment-driven export file** (`alloy/app-server/export.alloy`) replaces the two
   per-environment files. Both environments use the same protocols, and only the URLs differ, so
   metric names, labels and log labels are identical and one set of dashboards and alert rules works
   in both (corrects §4.2 and §9).
2. **Data-source UIDs are `otel-lgtm`'s own** (`prometheus`, `loki`, `tempo`). One shared
   `datasources.yaml` replaces the image's file locally and is used as-is in production.
3. **TEI is scraped on its API port** (`embeddings:80/metrics`), which corrects §6.5.
4. **No SQLAlchemy instrumentation package.** `opentelemetry-instrumentation-sqlalchemy` 0.66b2
   supports only SQLAlchemy below 2.1, and the lock has 2.1.9; against an unsupported version it
   logs an error and does nothing. The app has its own statement-span listener on SQLAlchemy's
   cursor events instead. It records placeholders, never parameters.
5. **Locally, host and container metrics are those of Docker Desktop's VM.** Production mounts the
   host's `/proc`, `/sys` and `/`. Per-container statistics do work on Docker Desktop.
6. **Local logs go by Loki push** from Alloy to `otel-lgtm`'s Loki on the Compose network (the port
   is not published).

Findings that go with them:

- `openai` imports `httpx2`, so the httpx instrumentation alone does not see OpenAI calls. The app
  also instruments with the httpx2 instrumentation.
- Without `OTEL_SEMCONV_STABILITY_OPT_IN=http` the instrumentations emit the old HTTP names. The
  app sets the opt-in itself before instrumenting.
- The FastAPI instrumentation cannot stop recording `client.address`, `user_agent.original`,
  `url.path` or `url.query`; only an export-side filter removes them, so the exporter is wrapped
  and spans are rebuilt without them.

### 12.2 The [U] points, resolved

| Point | Result |
|---|---|
| Python 3.14 support of the OpenTelemetry packages | Yes: `>=3.10`, 3.14 classifier, pure Python. |
| SQLAlchemy instrumentation | Not usable with SQLAlchemy 2.1; own listener (ruling 4). |
| GenAI conventions | `gen_ai.provider.name` replaces `gen_ai.system`; time to first chunk is a span attribute (§6.2). |
| Prometheus 3 OTLP name translation | `_seconds`, `_total` and `job` from `service.name` (§6.3). |
| Exemplars along the OTLP path | They arrive; the exemplar demo route works (§7). |
| `otel-lgtm` paths and extra files | Provisioning under `/otel-lgtm/grafana/conf/provisioning/`; extra files are kept (§4.2). |
| `otel-lgtm` metrics backend | Prometheus 3.16 with the OTLP and remote-write receivers (§4.2). |
| Retention through the image's environment | `PROMETHEUS_EXTRA_ARGS`, `LOKI_EXTRA_ARGS` and `TEMPO_EXTRA_ARGS`. Tempo's block retention is set on the backend worker (72 h). Its scheduler keeps a 14-day default; which one governs deletion was not verified. |
| Monitor role grants | `pg_monitor` and an explicit `CONNECT` (§6.5). |
| TEI port and path | The API port, `/metrics` (ruling 3). |
| Caddy metrics | Global `metrics` option and an unpublished `:2020` site (§6.5). |
| Image pins | `otel-lgtm` 0.41.0, Alloy v1.21.3, Prometheus v3.16.0, Loki 3.7.10, Tempo 3.1.1, Grafana 13.3.1, each at least two weeks old. |
| Check commands per tool | §8. |
| Tailscale NAT traversal on Hetzner | Still to confirm at M7. |

### 12.3 Execution rulings that change behaviour

- The JSON log's `stack` holds frames without source lines (§6.4).
- A record that cannot be formatted is logged as one fixed JSON line (its class of error, nothing
  from its message or arguments), and uncaught exceptions in the main thread and in threads go
  through the JSON log, not the default stderr printout (§6.4).
- The request log's `route` is resolved like OpenTelemetry's `http.route` (§6.4).
- Database statement spans exist only inside an existing trace (§6.2).
- A stream ending at the model's length limit counts as `interrupted` (§6.3).
- Stage and retrieval durations are recorded only on success (§6.3).
- "No telemetry" uses `noDataState: OK` (§7): a correction to the plan.
- The Disk rule and dashboards exclude FUSE file systems (§7).
- Grafana's plugins are pinned and auto-update is off. The three data-source plugins are pinned to
  the versions bundled in the image, five default app plugins are disabled, and analytics, the news
  feed, Gravatar, external snapshots and public dashboards are off (`grafana/grafana.env`).
- Alloy runs with `--disable-reporting`, and its files are mounted in a subdirectory
  (`/etc/alloy/sourcehaven`), because `run /etc/alloy` also loads the image's own `config.alloy`.
- cAdvisor needs `/sys` and the overlay2 layer-id directory read-only, besides the Docker socket,
  and runs with its "disk" metrics disabled; the whole `/var/lib/docker` is not mounted (§6.5).
- Caddy drops visitors' `traceparent`, `tracestate` and `baggage` headers, because the api's
  sampler follows an incoming parent: a visitor could otherwise choose the trace id or turn
  sampling off.
- Prometheus, Loki and Tempo's OTLP port are published only on `MONITORING_BIND_ADDRESS` (§4.1).

### 12.4 Measured limits

Memory limits from `docker stats` after about ten minutes of running, with a floor for the small
services: local overlay alloy 256m and `otel-lgtm` 1600m; monitoring server prometheus 768m, loki
384m, tempo 512m, grafana 768m and alloy 256m. Re-measure in M7.

### 12.5 Open for M7 and deferred

- **Owner decisions at M7:**
  - a file-backed queue for app metrics, traces and logs (§4.1);
  - the dead-man's switch and the contact point (§4.1, §7).
- **Deferred:** cost metrics and the cost alert (with M3's ledger), the upload-to-job trace link
  (owner decision), and Pyroscope (§1.2).
- The operational steps and the rest of the M7 list (reboot ordering, Tailscale ACLs per port,
  passwords, plugin pins moving with the Grafana tag, re-measuring limits, optional Prometheus size
  retention and `GOMEMLIMIT`, checking that Docker's storage driver matches cAdvisor's layer-id
  mount) are in the runbook, `deploy/observability/README.md`.
