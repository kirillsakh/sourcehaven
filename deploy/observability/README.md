# Observability runbook

How the monitoring stack is laid out, run, checked and upgraded. The design is in
`docs/superpowers/specs/2026-11-21-observability-design.md`; the local stack is described in the
repository README. This runbook covers the production layout of two servers. It is written for M7,
and nothing in it has been deployed yet: the monitoring stack was only run once on a single machine
(see the stage 1 checkpoint).

## What is here

| Path | Used by |
|---|---|
| `app-telemetry.env` | The api and worker, through `env_file:` in both environments. |
| `alloy/app-server/collect.alloy`, `export.alloy` | The app server's Alloy (and the local overlay's). `export.alloy` takes every URL from environment variables. |
| `alloy/probe/probe.alloy` | The blackbox probe of the public site. Runs on the monitoring server (locally on the overlay's Alloy). |
| `alloy/monitoring/monitoring.alloy` | The monitoring server's Alloy: its own host, self-metrics and this stack's logs. |
| `compose.monitoring.yaml`, `monitoring.env.example` | The monitoring server: Prometheus, Loki, Tempo, Grafana and Alloy. |
| `prometheus/`, `loki/`, `tempo/` | Their configuration (production only; locally `otel-lgtm` stands in). |
| `grafana/` | Data sources, five dashboards and eleven alert rules, shared by both environments, plus `grafana.env`. |
| `../../scripts/check-observability.sh` | The configuration check (below). |

## 1. Tailscale

Both servers join the same Tailscale network (a tailnet). Tailscale works over outbound connections,
so neither server opens an inbound port for it.

1. Install Tailscale on both servers and on the owner's laptop, and sign in to one tailnet.
2. Note the monitoring server's Tailscale IP (`tailscale ip -4`, an address in `100.64.0.0/10`).
3. On the monitoring server, put that IP in `MONITORING_BIND_ADDRESS` (section 2).
4. On the app server, point Alloy's four export variables at the same IP (section 3).
5. Confirm from the app server: `curl http://<tailscale-ip>:9090/-/ready` returns 200.

Access control lists (ACLs): allow only what is needed, per port.

- The app server may reach the monitoring server on `9090` (Prometheus), `3100` (Loki) and `4318`
  (Tempo's OTLP) and nothing else.
- Only the owner's devices may reach `3000` (Grafana).
- The monitoring server needs no access to the app server: all data is pushed.

Prometheus, Loki and Tempo have no authentication of their own; the ACLs and the bind address are
their only protection.

## 2. The monitoring server

- **Firewall:** the Hetzner firewall has no inbound rule for this server at all. Tailscale needs
  none. (Verify with a port scan from outside once.)
- **Bind address:** every published port binds to `MONITORING_BIND_ADDRESS` only, never `0.0.0.0`.
  Docker's published ports bypass host firewalls such as ufw, so the bind address is what keeps them
  private. The check script fails if any rendered port has no bind address. Prometheus, Loki and
  Tempo are therefore not reachable on `localhost` of that server. Grafana reaches them on the
  Compose network. For a local `curl`, add a second mapping bound to `127.0.0.1`.
- **Reboot ordering:** after a reboot, Docker can start before Tailscale has its IP, and then
  publishing to that address fails. Make `docker.service` start after `tailscaled.service` and wait
  until the IP exists (a systemd drop-in with `After=tailscaled.service` and an `ExecStartPre`
  that polls `tailscale ip -4`), or set `net.ipv4.ip_nonlocal_bind=1`. Test it by rebooting once.
- **Configuration:**

  ```sh
  cd deploy/observability
  cp monitoring.env.example monitoring.env   # never committed (it is git-ignored)
  # MONITORING_BIND_ADDRESS=<tailscale ip>
  # GRAFANA_ADMIN_PASSWORD=<a real password>
  # SOURCEHAVEN_PUBLIC_URL=https://<the public site>/     (ends with a slash)
  docker compose -f compose.monitoring.yaml --env-file monitoring.env up -d
  ```

- **Passwords:** the examples use `replace-me`, which the Compose guards accept. Replace every one
  before starting: Grafana's admin password applies only when Grafana first creates its database, so
  later changes are made in Grafana. Anonymous access and sign-up are off.
- **Grafana plugins:** the three data-source plugins are pinned in `grafana/grafana.env` to the
  versions bundled with the Grafana image, with auto-update off and the outbound features
  (analytics, news feed, Gravatar, external snapshots, public dashboards) disabled. The pins move
  together with the image tag: see Upgrades.
- **Retention:** metrics 30 days, logs 14 days, traces 7 days. Prometheus has no size-based
  backstop; for a 40 GB disk add `--storage.tsdb.retention.size` (for example `20GB`) to its
  command as a safety net.
- **Memory limits:** prometheus 768m, loki 384m, tempo 512m, grafana 768m, alloy 256m (2688m in
  all). They came from a ten-minute local run, so after the stack has run for a few hours,
  re-measure with `docker stats` and adjust. If a Go service is killed near its limit, setting
  `GOMEMLIMIT` to about 90 % of its limit is an optional hardening.

## 3. The app server

M7 writes the production Compose file. The observability parts it needs:

- **Alloy:** run `grafana/alloy` with `collect.alloy` and `export.alloy` in one directory (not
  `probe.alloy`: the probe runs on the monitoring server) and `run --disable-reporting <dir>`. Do
  not point it at `/etc/alloy`, which also holds the image's default `config.alloy`.
- **Export variables** for that Alloy (the monitoring server's Tailscale IP is `<ts>`):

  ```
  PROMETHEUS_REMOTE_WRITE_URL=http://<ts>:9090/api/v1/write
  PROMETHEUS_OTLP_URL=http://<ts>:9090/api/v1/otlp
  TRACES_OTLP_URL=http://<ts>:4318
  LOKI_PUSH_URL=http://<ts>:3100/loki/api/v1/push
  ALLOY_HOST=app-server
  DEPLOYMENT_ENVIRONMENT=production
  POSTGRES_MONITOR_DSN=postgresql://sourcehaven_monitor:<password>@db:5432/<database>?sslmode=disable
  ```

- **api and worker:** `env_file: deploy/observability/app-telemetry.env`, plus
  `SOURCEHAVEN_TELEMETRY_ENABLED=true` in `environment`. They send OTLP to `http://alloy:4318`.
- **Monitor role:** set `SOURCEHAVEN_MONITOR_ROLE_PASSWORD` (URL-safe characters) in `.env` before
  `sourcehaven migrate`, so the statistics-only `sourcehaven_monitor` role can log in.
- **Caddy:** the production Caddyfile needs the global `metrics` option and an unpublished
  `:2020 { metrics }` site, as in `deploy/Caddyfile.dev`. Publish only 443. Keep the admin endpoint
  private. Alloy scrapes `caddy:2020`.
- **Incoming trace context:** the public site must drop visitors' `traceparent`, `tracestate` and
  `baggage` headers with `request_header -traceparent`, `request_header -tracestate` and
  `request_header -baggage`, as `deploy/Caddyfile.dev` does. The api's sampler follows the
  parent's decision, so a visitor could otherwise choose the trace id or turn sampling off.
- **Host and container metrics:** mount the host's `/proc`, `/sys` and `/` read-only at
  `/host/proc`, `/host/sys` and `/host/root` and set `HOST_PROC`, `HOST_SYS` and `HOST_ROOT` to
  them, so the node exporter reports the host rather than the container. cAdvisor reads fixed
  paths, so also mount `/sys` at `/sys` and `/var/lib/docker/image/overlay2/layerdb/mounts` at the
  same path, both read-only, as `compose.observability.yaml` does.
- **Not `/var/lib/docker` as a whole.** cAdvisor needs only each container's layer id from that
  directory to register it; its "disk" metrics, which would read the layers, are disabled in
  `collect.alloy`. Mounting all of `/var/lib/docker` would let Alloy read every volume, uploads
  and the Postgres data directory included. The path assumes the `overlay2` storage driver: check
  `docker info --format '{{.Driver}}'` on the app server. With another driver (the containerd
  image store reports `overlayfs`) Alloy logs "failed to identify the read-write layer ID" and
  the container panels stay empty; find the narrowest path that driver needs before widening it.
- **Logs:** only the `api` and `worker` containers (and Alloy's own) are shipped. Caddy, Postgres
  and TEI logs are not, because they can contain IP addresses or statements.

## 4. The outside probe and alerts

- The monitoring server's Alloy probes `<public URL>/` and `/api/health/ready` every 30 s through
  the public internet and checks the certificate's expiry.
- Eleven alert rules are provisioned from `grafana/provisioning/alerting/rules.yaml`. There is no
  contact point yet.
- **At M7:**
  1. Choose the contact point (email or Telegram) and add it as provisioning.
  2. Decide the dead-man's switch: Healthchecks.io's free tier or a self-hosted Healthchecks. Route
     the always-firing `Watchdog` rule to it, so the owner is told if the monitoring server itself
     stops. The heartbeat carries no data.
  3. Verify every alert once for real:

| Alert | How to trigger it |
|---|---|
| Site down | Stop `caddy` for 2 minutes and a bit. |
| No telemetry from the app server | Stop the app server's Alloy for 5 minutes. |
| API errors | Make the api return 5xx for 10 minutes (for example, stop `db` and keep calling a data route). |
| Slow answers | Delay generation so the p95 time to first token passes 10 s for 15 minutes. |
| Ingestion stuck | Stop the worker with a job queued for 15 minutes. |
| TEI not ready | Stop `embeddings` for 5 minutes. |
| Disk | Fill a test file system above 85 % (`fallocate`) for 10 minutes, then delete it. |
| Container OOM | Run a throwaway container with a small memory limit that allocates past it. |
| Host memory | Allocate memory above 90 % for 10 minutes (`stress-ng`), carefully. |
| Certificate | Point a probe at a host whose certificate expires within 14 days, or lower the rule's threshold temporarily. |
| Watchdog | Always firing; confirm the dead-man's switch receives it, and that it alerts when the heartbeat stops. |

- "No telemetry" uses `noDataState: OK` on purpose. `absent_over_time` returns nothing while data
  arrives, which Grafana reports as "no data", so alerting on no data would fire all the time.
- The Disk rule ignores FUSE file systems (`fuse\..+`), which are never the server's own disk.

## 5. Durability of telemetry

- **Scraped metrics** (host, containers, Postgres, TEI, Caddy) go by Prometheus remote write, and
  Alloy keeps them in its write-ahead log on disk while the monitoring server is unreachable.
- **App metrics, traces and logs** are not buffered on disk. Alloy retries them from memory for
  about five minutes. A longer outage, or an Alloy restart during one, loses what had not been sent.
  Counters recover their totals afterwards; the traces and log lines of the gap are lost.
  The local two-minute outage test lost nothing.
- **Open decision for M7 (owner):** whether to add a file-backed queue to Alloy's OpenTelemetry
  exporters, or to send app metrics through remote write, if longer outages matter.

## 6. Backups

Hetzner backups (or snapshots) of the monitoring server protect the data volumes: Prometheus, Loki
and Tempo. Grafana's state needs no backup, because the data sources, dashboards and alert rules
are provisioned from this repository. Changes made in the Grafana UI are lost on a rebuild unless
they are exported back to the repository. The dashboards are provisioned read-only for that reason.

## 7. Checks and upgrades

`bash scripts/check-observability.sh` needs Docker and runs in CI (job `observability-config`). It
checks, with the pinned images:

- required files and that every image tag appears in the Compose files;
- Alloy's configuration (`alloy validate`), `promtool check config`, Loki's `-verify-config` and
  Tempo's `-config.verify=true`;
- both Compose files render, and no monitoring port is published without a bind address;
- JSON validity of the dashboards, and that a throwaway Grafana loads the provisioning and shows
  the three data sources, five dashboards and eleven alert rules, with the pinned plugin versions
  and rules that parse.

To upgrade an image: change its tag in the Compose files (`compose.observability.yaml` and
`compose.monitoring.yaml`) **and** in `check-observability.sh`, run the check, and read the
release notes. Choose tags that are at least two weeks old.

When the Grafana image changes, also update the three plugin pins in `grafana/grafana.env`. Look up
the bundled versions:

```sh
docker run --rm --entrypoint sh grafana/grafana:<tag> -c \
  'for d in prometheus loki tempo; do grep -h "\"version\"" /usr/share/grafana/data/plugins-bundled/$d/plugin.json; done'
```

A pin that differs from the bundled version is downloaded from grafana.com at the first start, which
needs outbound HTTPS. The check asserts that the data-source versions Grafana reports equal the pins.

Dashboards and alert rules are edited as files, then the check is run. Grafana does not reload
alerting provisioning through the API in the otel-lgtm image, so restart the container to apply it.

## 8. M7 checklist

- [ ] The owner's go-ahead to rent the monitoring server.
- [ ] Tailscale on both servers; ACLs per port (section 1).
- [ ] Reboot ordering of Docker and Tailscale (section 2), tested with a reboot.
- [ ] No inbound firewall rule on the monitoring server.
- [ ] Real passwords everywhere `replace-me` appears.
- [ ] Start the monitoring stack; check that all five dashboards show data.
- [ ] The app server's Alloy, Caddy's `:2020` site, host mounts and the monitor role (section 3).
- [ ] Docker's storage driver is `overlay2`, or cAdvisor's layer-id mount is adapted (section 3).
- [ ] Owner decision: a file-backed queue for app telemetry (section 5).
- [ ] Contact point and the dead-man's switch; every alert verified once (section 4).
- [ ] Memory limits re-measured after hours of running; optional Prometheus size retention and
      `GOMEMLIMIT` (section 2).
- [ ] Hetzner backups enabled on the monitoring server.
- [ ] The privacy page (M6) states that telemetry without content is kept on the operator's servers
      for at most 30 days.
