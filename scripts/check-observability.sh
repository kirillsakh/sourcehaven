#!/usr/bin/env bash
# Offline configuration check of the observability stack. It needs Docker but no network services,
# credentials or running containers: it validates the Alloy configuration with the pinned Alloy
# image and renders the local Compose overlay with the placeholder values of .env.example.
set -euo pipefail

# Keep in step with compose.observability.yaml.
ALLOY_IMAGE="grafana/alloy:v1.21.3"
OTEL_LGTM_IMAGE="grafana/otel-lgtm:0.41.0"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

COLLECT_ALLOY="deploy/observability/alloy/app-server/collect.alloy"
EXPORT_ALLOY="deploy/observability/alloy/app-server/export.alloy"
PROBE_ALLOY="deploy/observability/alloy/probe/probe.alloy"
COMPOSE_FILES=(compose.yaml compose.dev.yaml compose.observability.yaml)
REQUIRED_FILES=(
    "$COLLECT_ALLOY"
    "$EXPORT_ALLOY"
    "$PROBE_ALLOY"
    "deploy/observability/app-telemetry.env"
    "${COMPOSE_FILES[@]}"
)

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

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

# .env.example holds a placeholder for every variable the Compose files require, and replaces any
# local .env so the check renders the same configuration everywhere.
compose_files_args=()
for file in "${COMPOSE_FILES[@]}"; do
    compose_files_args+=(-f "$file")
done
docker compose --env-file .env.example "${compose_files_args[@]}" config -q ||
    fail "docker compose config rejected ${COMPOSE_FILES[*]}"

echo "observability config check passed"
