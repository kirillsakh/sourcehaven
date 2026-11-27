# Checkpoint: observability stage 1 (2026-11-27)

Observability stage 1 of 2. Branch `observability/stage-1` (not merged, not pushed), commits
`36e5146..HEAD`: 17 implementation commits and the documentation commit that adds this file. Design
`docs/superpowers/specs/2026-11-21-observability-design.md` (approved 2026-11-27, status now "stage 1
built; M7 pending"), plan `docs/superpowers/plans/2026-11-27-observability-stage-1.md`. Executed
subagent-driven (owner's choice): a fresh implementer and a reviewer per task, 13 tasks. The
whole-branch review ran after this checkpoint; its fix wave is recorded below.

## What was built

- **App instrumentation** (`src/sourcehaven/telemetry/`, runtime dependencies OpenTelemetry API, SDK,
  OTLP exporter, FastAPI and httpx instrumentations):
  - Providers, instruments and a bounded export path, switched by `SOURCEHAVEN_TELEMETRY_ENABLED`
    (default `false`; off means nothing is created or exported). Metrics are exported every 15 s and
    shutdown flushes within 5 s.
  - An export-side redaction layer: no content, filenames, IPs, user agents, headers, SQL
    parameters or exception messages. HTTP metric attributes are limited to a fixed set.
  - JSON logs with `trace_id` and `span_id`, one request line per request, `x-request-id` equal to
    the trace id.
  - Spans and metrics for questions (`qa.*`), ingestion jobs (`ingest.*`), embedding calls and
    database statements (own listener, because SQLAlchemy 2.1 has no instrumentation package), and
    queue depth and oldest-job-age gauges from the worker.
  - The `sourcehaven_monitor` Postgres role (`pg_monitor` plus `CONNECT`) created by `migrate`.
  - A privacy test that drives a question and an ingestion and finds no content or visitor identity in
    any span, metric or log; the CI `integration` job now runs it with telemetry off and on.
- **Local stack** (`compose.observability.yaml`, `deploy/observability/`): Alloy (collection of
  OTLP, Docker logs for api, worker and Alloy, host, containers, Postgres, TEI, Caddy, a probe of the
  local Caddy) in front of `grafana/otel-lgtm` 0.41.0. Grafana on `127.0.0.1:3001` only.
- **Grafana as code:** three fixed-UID data sources, five dashboards (overview, answers, ingestion,
  infrastructure, monitoring health) and eleven alert rules, shared by both environments.
- **Production monitoring stack** (`deploy/observability/compose.monitoring.yaml`): Prometheus,
  Loki, Tempo, Grafana and Alloy, every port bound to `MONITORING_BIND_ADDRESS`. Run once locally next
  to the app; not deployed (M7).
- **Configuration check:** `scripts/check-observability.sh` and the CI job `observability-config`.
- **Docs:** README "Observability" section, the runbook `deploy/observability/README.md`, and the
  design updates (§12 of the observability design records the rulings; parent §12, §15 and §16
  updated).

## Checks run (2026-11-27, after the review's fix wave; sandbox disabled for Docker and the database)

| Command | Result |
|---|---|
| `uv run pre-commit run --all-files` | all hooks passed (run again just before the commit) |
| `uv run pytest` | 419 passed, 171 deselected |
| `uv run pytest -m integration` | 171 passed, 419 deselected |
| `SOURCEHAVEN_TEST_TELEMETRY=on uv run pytest -m integration` | 170 passed, 1 skipped, 419 deselected. The skip is by design: `test_telemetry.py` skips the one test about the telemetry-off path. |
| `bash scripts/check-package.sh` | package check passed |
| `bash scripts/check-observability.sh` | observability config check passed |

The live signal checks, the demo walk, the alert timings and the production-stack run were done by
hand in Tasks 10 to 12 (below); they are not repeated by the commands above.

## Memory limits chosen (from `docker stats`, about 5 to 10 minutes of running)

| Service | Measured | Limit |
|---|---|---|
| Local overlay: alloy | 165 MiB | 256m |
| Local overlay: otel-lgtm | 1.03 GiB | 1600m |
| Monitoring: prometheus | 111 MiB | 768m |
| Monitoring: loki | 77 MiB | 384m |
| Monitoring: tempo | 120 MiB | 512m |
| Monitoring: grafana | 383 MiB | 768m |
| Monitoring: alloy | 95 MiB | 256m |

The monitoring limits total 2688m and have a floor, so they are not a uniform 1.5 times. Re-measure
after hours of running (M7).

## Findings

- **Demo route:** the exemplar route works. Exemplars arrive in Prometheus over the OTLP path, the
  exemplar's `trace_id` opens the trace in Tempo, and "logs for this span" returns the turn's three
  api lines in Loki. The slowest-traces TraceQL table also works as the fallback. Both walks went
  through Grafana's query APIs and the provisioned link configuration. **No one has clicked through
  in a browser yet**; one click-through at `http://127.0.0.1:3001/d/sh-overview` would confirm the
  links.
- **The demo's slow span was `qa.embed_query`, not `qa.generate`.** The fake provider has no delay,
  so the slow answer (6 s) came from pausing the TEI container. `qa.generate` took about 9 ms.
- **cAdvisor:** with only the Docker socket it sees one cgroup (its own), on Linux as well as Docker
  Desktop. With `/sys` and `/var/lib/docker` mounted read-only it reports every container (12 series
  on Docker Desktop). **Narrowed in the review's fix wave:** without `/var/lib/docker` cAdvisor
  fails to register containers ("failed to identify the read-write layer ID", reading
  `/var/lib/docker/image/overlay2/layerdb/mounts/<id>/mount-id`) and reports only the root cgroup.
  Mounting just that `layerdb/mounts` directory (layer ids, no file contents) and disabling the
  "disk" metric kind restored per-container memory, CPU and OOM series for every Compose service,
  and the infrastructure dashboard's three container queries return them. Alloy no longer sees
  volumes, so the owner decision on `/var/lib/docker:ro` is gone. The path assumes the `overlay2`
  storage driver; M7 checks the server's driver (runbook section 3 and checklist).
- **Tempo retention:** the pinned image has `-backend-worker.compaction.block-retention` (default
  336 h), now set to 72 h locally. The backend scheduler keeps its own 336 h default; that the
  worker's value governs deletion was not verified against Tempo's source.
- **Alert timings** (local): TEI stopped at 11:06:00, Pending at 11:06:08, Firing at 11:11:08 (5 minutes
  after Pending, as configured), resolved 29 s after the restart. Site down fired 2 minutes after its
  probe failed and resolved a minute after TEI was back. Ingestion stuck stayed quiet.
- **Production stack run once locally** (Task 12): all five dashboards had data in the production
  Grafana (the one empty panel, embedding errors, had no errors to show), `probe_success` was
  present, all eleven rules were listed without errors, and metric names and labels matched the
  local stack. The Prometheus, Loki and Tempo backends accepted remote write, the Loki push and
  OTLP.
- **Durability, corrected:** a 2-minute outage of the monitoring stack lost no app metric, trace or
  log. But Alloy's write-ahead log only covers scraped metrics. App metrics, traces and logs are
  retried from memory for about five minutes; a longer outage or an Alloy restart would lose
  them. The design (§4.1) and the plan's Task 12 wording are corrected.
- **Grafana plugins:** Grafana 13.3.1 bundles the three data-source plugins, but its default
  `preinstall_auto_update` downloaded newer ones and about eleven others at startup. They are now
  pinned (`grafana/grafana.env`), auto-update is off, and the outbound features are disabled.
- **Plan corrections made during execution:** "No telemetry" needs `noDataState: OK`; the Disk rule
  excludes FUSE file systems; Alloy's files go in a subdirectory with `--disable-reporting`; TEI is
  scraped on its API port. All are in the design's §12.

## Owner decisions pending

1. **A file-backed queue** for app metrics, traces and logs (or app metrics through remote write),
   so that outages longer than five minutes lose nothing. Open for M7. The review flagged the
   in-memory otelcol queue again; it stays an owner decision.
2. **An optional delay in the fake provider**, so the demo can show a slow `qa.generate` without
   pausing TEI. An app change; not in stage 1.
3. **The local volume `sourcehaven-monitoring_grafana-data`** (about 400 MB) still holds the earlier
   auto-updated plugins (tempo 13.5.0 and others). It is scratch; delete it when convenient. Nothing
   uses it now.
4. Not an owner decision, but to do: the CI job `integration` is now a matrix, so its checks are
   named `integration (off)` and `integration (on)`. **GitHub required status checks may need
   updating before the merge.**

## Deferred

- **With M3:** the cost counter, cost panels and the cost alert (the app stores no cost until M3's
  prices and ledger); the daily-cap gauge.
- **The upload-to-ingestion trace link** (owner decision: stays deferred).
- **Pyroscope** (optional, later).
- **M7 items** are in `deploy/observability/README.md`: reboot ordering of Docker and Tailscale,
  Tailscale ACLs per port, real passwords, plugin pins moving with the Grafana tag, memory
  re-measurement, optional Prometheus size retention and `GOMEMLIMIT`, the contact point and the
  dead-man's switch.
- **Fixed in the whole-branch review's fix wave:**
  - A record that cannot be formatted (a bad `%`-format) is now one fixed JSON line with its error
    class, not the standard library's stderr printout of the message and arguments; uncaught
    exceptions (main thread and threads) go through the JSON log as class name and frames.
  - Caddy drops visitors' `traceparent`, `tracestate` and `baggage` headers (dev Caddyfile and the
    runbook's production instruction), so a visitor cannot choose the trace id or unsample a trace.
  - The CI matrix values are quoted strings (`"off"`, `"on"`) with `fail-fast: false`.
  - Shutdown no longer flushes the meter provider before shutting it down (shutdown exports once
    itself); the shutdown test's bound is now three timeouts.
  - The design no longer says the answer duration is recorded only on success; the plan's Task 12
    Expected line no longer credits the WAL; the README demo uses `docker compose ... embeddings`
    and mentions that Site down fires with TEI down; cAdvisor's mount is narrowed (above).
- **Deferred review minors**, still open (fix opportunistically):
  - *Robustness:* the database listener's `handle_error` and `end_span` read `conn.info`, which may
    revalidate an invalidated connection and hide the original error; `db.query.text` is unbounded
    for insertmanyvalues; no double-registration guard; stale spans end without error status; the
    queue-stats query scans all jobs every 15 s; in-flight snapshot reads are not raced against
    stop; `_AnswerTelemetry` is built before the answer's `try`, so a raising OpenTelemetry call
    there would leave a turn `generating`.
  - *Privacy-adjacent:* request-log field values are unfiltered beyond the field list;
    `extract_tb` reads source through `linecache` and frames are uncapped; unhandled-exception 500s
    carry no `x-request-id` (the design's §6.2 accepts this).
  - *Local stack:* log discovery matches any Compose service named api, worker or alloy, not only
    this project's; the exporter `instance` label changes on every recreate; the Disk rule's
    right-hand side is not filtered like the dashboards; panel details (tokens per hour bars widen
    past two days, the slowest-answers table returns at most 50 traces, local container panels
    include other Compose projects); `disableDeletion: true` on the dashboard provider; the
    `Watchdog` filter in the alert-list panel is unverified in the UI.
  - *Tests:* several tests have weak or loose assertions (shutdown bound, instrument names only,
    bucket checks, a no-op control in the privacy test, a vacuous `advance(timedelta(0))`); unannotated
    locals (`histogram =`, a walrus `data`); a private `logging._SysExcInfoType`.
  - *Docs and config:* the `GF_PLUGINS_DISABLE_PLUGINS` line is over 100 characters (an environment
    value cannot wrap); the local `otel-lgtm` Grafana keeps its default plugin preinstall; the
    production probe host cannot reuse `export.alloy` unchanged (it runs on the monitoring server).

## Next

1. Merge `observability/stage-1` into `main` (the whole-branch review and its fix wave are done).
   Push only with the owner's go-ahead, and check the CI required checks first (see item 4).
2. M2 piece 3: parser comparison (pdfplumber and pypdfium2 adapters behind `--parser`).

To return a development machine to the plain stack after this work: run
`docker compose -f compose.yaml -f compose.dev.yaml up -d --build` from `main`, and stop Alloy and
`otel-lgtm` with `docker compose -f compose.yaml -f compose.dev.yaml -f compose.observability.yaml
stop alloy otel-lgtm`.

CONTINUE FROM CHECKPOINT: merge `observability/stage-1` (base `36e5146`, review fixes applied) into
`main` with the owner's go-ahead; after that start M2 piece 3, the parser comparison.
