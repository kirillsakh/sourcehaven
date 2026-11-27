#!/usr/bin/env bash
# Offline configuration check of the observability stack. It needs Docker but no network services,
# credentials or running containers: it validates the Alloy configurations with the pinned Alloy
# image, the production Prometheus, Loki and Tempo configurations with their own pinned images,
# renders the local overlay and the monitoring server's Compose file with placeholder values, and
# starts a throwaway Grafana with the shared provisioning to prove it loads every data source,
# dashboard and alert rule.
set -euo pipefail

# Keep in step with compose.observability.yaml.
ALLOY_IMAGE="grafana/alloy:v1.21.3"
OTEL_LGTM_IMAGE="grafana/otel-lgtm:0.41.0"
# Keep in step with the monitoring server (deploy/observability/compose.monitoring.yaml).
GRAFANA_IMAGE="grafana/grafana:13.3.1"
PROMETHEUS_IMAGE="prom/prometheus:v3.16.0"
LOKI_IMAGE="grafana/loki:3.7.10"
TEMPO_IMAGE="grafana/tempo:3.1.1"
GRAFANA_STARTUP_SECONDS=180

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

COLLECT_ALLOY="deploy/observability/alloy/app-server/collect.alloy"
EXPORT_ALLOY="deploy/observability/alloy/app-server/export.alloy"
PROBE_ALLOY="deploy/observability/alloy/probe/probe.alloy"
MONITORING_ALLOY="deploy/observability/alloy/monitoring/monitoring.alloy"
COMPOSE_FILES=(compose.yaml compose.dev.yaml compose.observability.yaml)
MONITORING_COMPOSE="deploy/observability/compose.monitoring.yaml"
MONITORING_ENV_EXAMPLE="deploy/observability/monitoring.env.example"
PROMETHEUS_CONFIG="deploy/observability/prometheus/prometheus.yml"
LOKI_CONFIG="deploy/observability/loki/loki.yaml"
TEMPO_CONFIG="deploy/observability/tempo/tempo.yaml"
GRAFANA_PROVISIONING="deploy/observability/grafana/provisioning"
GRAFANA_DASHBOARDS="deploy/observability/grafana/dashboards"
GRAFANA_ENV="deploy/observability/grafana/grafana.env"
DATASOURCE_UIDS=(prometheus loki tempo)
DASHBOARD_UIDS=(sh-overview sh-answers sh-ingestion sh-infrastructure sh-monitoring)
DASHBOARD_FILES=(
    "$GRAFANA_DASHBOARDS/overview.json"
    "$GRAFANA_DASHBOARDS/answers.json"
    "$GRAFANA_DASHBOARDS/ingestion.json"
    "$GRAFANA_DASHBOARDS/infrastructure.json"
    "$GRAFANA_DASHBOARDS/monitoring.json"
)
ALERT_RULE_TITLES=(
    "Site down"
    "No telemetry from the app server"
    "API errors"
    "Slow answers"
    "Ingestion stuck"
    "TEI not ready"
    "Disk"
    "Container OOM"
    "Host memory"
    "Certificate"
    "Watchdog"
)
REQUIRED_FILES=(
    "$COLLECT_ALLOY"
    "$EXPORT_ALLOY"
    "$PROBE_ALLOY"
    "deploy/observability/app-telemetry.env"
    "$GRAFANA_PROVISIONING/datasources/datasources.yaml"
    "$GRAFANA_PROVISIONING/dashboards/sourcehaven.yaml"
    "$GRAFANA_PROVISIONING/alerting/rules.yaml"
    "$GRAFANA_ENV"
    "${DASHBOARD_FILES[@]}"
    "${COMPOSE_FILES[@]}"
    "$PROMETHEUS_CONFIG"
    "$LOKI_CONFIG"
    "$TEMPO_CONFIG"
    "$MONITORING_ALLOY"
    "$MONITORING_COMPOSE"
    "$MONITORING_ENV_EXAMPLE"
)

WORK_DIR="$(mktemp -d)"
GRAFANA_CONTAINER="sourcehaven-grafana-check-$$"
cleanup() {
    docker rm -f "$GRAFANA_CONTAINER" >/dev/null 2>&1 || true
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

fail() {
    echo "observability config check failed: $*" >&2
    exit 1
}

for path in "${REQUIRED_FILES[@]}"; do
    [[ -f "$path" ]] || fail "missing $path"
done

for image in "$ALLOY_IMAGE" "$OTEL_LGTM_IMAGE"; do
    grep -qF "image: $image" "${COMPOSE_FILES[@]}" ||
        fail "no service in ${COMPOSE_FILES[*]} uses $image"
done
for image in "$PROMETHEUS_IMAGE" "$LOKI_IMAGE" "$TEMPO_IMAGE" "$GRAFANA_IMAGE" "$ALLOY_IMAGE"; do
    grep -qF "image: $image" "$MONITORING_COMPOSE" ||
        fail "no service in $MONITORING_COMPOSE uses $image"
done

# `alloy run <dir>` loads every *.alloy file of a directory as one configuration, so the app-server
# set is validated together. The export targets are dummies: only their syntax is checked here.
ALLOY_CONFIG_DIR="$WORK_DIR/alloy-app-server"
mkdir -p "$ALLOY_CONFIG_DIR"
cp "$COLLECT_ALLOY" "$EXPORT_ALLOY" "$PROBE_ALLOY" "$ALLOY_CONFIG_DIR/"
docker run --rm \
    -v "$ALLOY_CONFIG_DIR:/etc/alloy:ro" \
    -e PROMETHEUS_REMOTE_WRITE_URL=http://prometheus.invalid:9090/api/v1/write \
    -e PROMETHEUS_OTLP_URL=http://prometheus.invalid:9090/api/v1/otlp \
    -e TRACES_OTLP_URL=http://tempo.invalid:4318 \
    -e LOKI_PUSH_URL=http://loki.invalid:3100/loki/api/v1/push \
    -e ALLOY_HOST=app-server \
    -e DEPLOYMENT_ENVIRONMENT=check \
    -e PROBE_URL=http://caddy.invalid:8080/ \
    -e POSTGRES_MONITOR_DSN="postgresql://monitor:placeholder@db.invalid:5432/check" \
    "$ALLOY_IMAGE" validate /etc/alloy ||
    fail "alloy validate rejected the app-server configuration"

# The monitoring server's Alloy runs its own file with the shared probe.
ALLOY_MONITORING_DIR="$WORK_DIR/alloy-monitoring"
mkdir -p "$ALLOY_MONITORING_DIR"
cp "$MONITORING_ALLOY" "$PROBE_ALLOY" "$ALLOY_MONITORING_DIR/"
docker run --rm \
    -v "$ALLOY_MONITORING_DIR:/etc/alloy:ro" \
    -e DEPLOYMENT_ENVIRONMENT=check \
    -e PROBE_URL=https://sourcehaven.invalid/ \
    "$ALLOY_IMAGE" validate /etc/alloy ||
    fail "alloy validate rejected the monitoring server configuration"

docker run --rm --entrypoint promtool \
    -v "$REPO_ROOT/$PROMETHEUS_CONFIG:/etc/prometheus/prometheus.yml:ro" \
    "$PROMETHEUS_IMAGE" check config /etc/prometheus/prometheus.yml >/dev/null ||
    fail "promtool rejected $PROMETHEUS_CONFIG"

docker run --rm \
    -v "$REPO_ROOT/$LOKI_CONFIG:/etc/loki/sourcehaven/loki.yaml:ro" \
    "$LOKI_IMAGE" -config.file=/etc/loki/sourcehaven/loki.yaml -verify-config ||
    fail "loki rejected $LOKI_CONFIG"

# Tempo 3.1's -config.verify is not a boolean switch: it needs an explicit value.
docker run --rm \
    -v "$REPO_ROOT/$TEMPO_CONFIG:/etc/tempo/tempo.yaml:ro" \
    "$TEMPO_IMAGE" -config.file=/etc/tempo/tempo.yaml -config.verify=true ||
    fail "tempo rejected $TEMPO_CONFIG"

# .env.example holds a placeholder for every variable the Compose files require, and replaces any
# local .env so the check renders the same configuration everywhere.
compose_files_args=()
for file in "${COMPOSE_FILES[@]}"; do
    compose_files_args+=(-f "$file")
done
docker compose --env-file .env.example "${compose_files_args[@]}" config -q ||
    fail "docker compose config rejected ${COMPOSE_FILES[*]}"
# Every published port of the monitoring server must bind to MONITORING_BIND_ADDRESS: a port
# without a host address would listen on all interfaces.
monitoring_config="$(
    docker compose -f "$MONITORING_COMPOSE" --env-file "$MONITORING_ENV_EXAMPLE" \
        config --format json
)" || fail "docker compose config rejected $MONITORING_COMPOSE"
python3 -I -c '
import json
import sys

for name, service in json.load(sys.stdin)["services"].items():
    for port in service.get("ports") or []:
        if port.get("host_ip", "") in ("", "0.0.0.0", "::"):
            target = port.get("target")
            print(f"{name}: port {target} has no bind address")
            sys.exit(1)
' <<<"$monitoring_config" >&2 || fail "$MONITORING_COMPOSE publishes a port on every interface"

for dashboard in "${DASHBOARD_FILES[@]}"; do
    python3 -I -m json.tool "$dashboard" >/dev/null || fail "$dashboard is not valid JSON"
done

# Grafana stops on a broken data source or alert rule file but only logs an invalid dashboard, so
# every expected UID and rule title is asserted through the API. The data-source URLs point at
# hosts that do not resolve: provisioning must not depend on reaching them.
docker run -d --name "$GRAFANA_CONTAINER" \
    -p 127.0.0.1::3000 \
    -v "$REPO_ROOT/$GRAFANA_PROVISIONING/datasources:/etc/grafana/provisioning/datasources:ro" \
    -v "$REPO_ROOT/$GRAFANA_PROVISIONING/dashboards:/etc/grafana/provisioning/dashboards:ro" \
    -v "$REPO_ROOT/$GRAFANA_PROVISIONING/alerting:/etc/grafana/provisioning/alerting:ro" \
    -v "$REPO_ROOT/$GRAFANA_DASHBOARDS:/etc/sourcehaven/dashboards:ro" \
    -e PROMETHEUS_URL=http://prometheus.invalid:9090 \
    -e LOKI_URL=http://loki.invalid:3100 \
    -e TEMPO_URL=http://tempo.invalid:3200 \
    --env-file "$GRAFANA_ENV" \
    "$GRAFANA_IMAGE" >/dev/null ||
    fail "could not start $GRAFANA_IMAGE"
grafana_port="$(docker port "$GRAFANA_CONTAINER" 3000/tcp | head -n 1)"
GRAFANA_URL="http://127.0.0.1:${grafana_port##*:}"

grafana_ready=false
for _ in $(seq "$GRAFANA_STARTUP_SECONDS"); do
    if [[ "$(docker inspect -f '{{.State.Running}}' "$GRAFANA_CONTAINER")" != "true" ]]; then
        break
    fi
    if curl -fsS --max-time 5 "$GRAFANA_URL/api/health" >/dev/null 2>&1; then
        grafana_ready=true
        break
    fi
    sleep 1
done
if [[ "$grafana_ready" != "true" ]]; then
    docker logs --tail 40 "$GRAFANA_CONTAINER" >&2 || true
    fail "Grafana did not become healthy with the shared provisioning"
fi

grafana_get() {
    curl -fsS --max-time 30 -u admin:admin "$GRAFANA_URL$1"
}

for uid in "${DATASOURCE_UIDS[@]}"; do
    grafana_get "/api/datasources/uid/$uid" >/dev/null || fail "no data source with UID $uid"
done

# The data-source plugins must be exactly the versions pinned in grafana.env.
pinned_plugins="$(sed -n 's/^GF_PLUGINS_PREINSTALL_SYNC=//p' "$GRAFANA_ENV")"
grafana_get "/api/plugins?type=datasource" | python3 -I -c '
import json
import sys

installed = {plugin["id"]: plugin["info"]["version"] for plugin in json.load(sys.stdin)}
failed = False
for pin in sys.argv[1].split(","):
    plugin_id, version = pin.split("@")
    if installed.get(plugin_id) != version:
        failed = True
        print(f"{plugin_id}: pinned {version}, running {installed.get(plugin_id)}")
sys.exit(1 if failed else 0)
' "$pinned_plugins" >&2 || fail "Grafana does not run the pinned data-source plugins"

# Prints each expected value that is missing from the JSON list on stdin, read from field $1.
missing_values() {
    python3 -I -c '
import json
import sys

field = sys.argv[1]
present = {item.get(field) for item in json.load(sys.stdin)}
print("\n".join(value for value in sys.argv[2:] if value not in present))
' "$@"
}

missing="$(grafana_get "/api/search?type=dash-db" | missing_values uid "${DASHBOARD_UIDS[@]}")" ||
    fail "could not list the provisioned dashboards"
[[ -z "$missing" ]] || fail "dashboards not provisioned: ${missing//$'\n'/, }"

missing="$(
    grafana_get "/api/v1/provisioning/alert-rules" | missing_values title "${ALERT_RULE_TITLES[@]}"
)" || fail "could not list the provisioned alert rules"
[[ -z "$missing" ]] || fail "alert rules not provisioned: ${missing//$'\n'/, }"

# Provisioning accepts an alert expression that cannot be parsed; it only fails at evaluation. So
# each rule's queries and expressions are run once through /api/ds/query, where Grafana parses the
# expressions before it queries the (unreachable) data sources. Only a parse error fails here.
grafana_get "/api/v1/provisioning/alert-rules" | python3 -I -c '
import base64
import json
import sys
import urllib.error
import urllib.request

url = sys.argv[1] + "/api/ds/query"
auth = "Basic " + base64.b64encode(b"admin:admin").decode()
failed = False
for rule in json.load(sys.stdin):
    queries = [
        {**item["model"], "refId": item["refId"], "datasource": {"uid": item["datasourceUid"]}}
        for item in rule["data"]
    ]
    body = json.dumps({"from": "now-15m", "to": "now", "queries": queries}).encode()
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json", "Authorization": auth}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode()
    except urllib.error.HTTPError as error:
        text = error.read().decode()
    if "sse.parseError" in text:
        failed = True
        title = rule["title"]
        print(f"{title}: {text}")
sys.exit(1 if failed else 0)
' "$GRAFANA_URL" >&2 || fail "an alert rule expression does not parse"

echo "observability config check passed"
