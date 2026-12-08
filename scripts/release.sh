#!/usr/bin/env bash
# Execute from an immutable, verified release directory as the deployment operator.
set -euo pipefail
umask 077
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
deployment_root="${BOOKFACTORY_ROOT:-/opt/bestbooks}"
env_file="${BOOKFACTORY_ENV_FILE:-$deployment_root/shared/.env}"
state="${BOOKFACTORY_STATE_DIR:-$deployment_root/shared/state}"
backups="${BOOKFACTORY_BACKUP_DIR:-$deployment_root/backups}"
blob_volume="${COMPOSE_PROJECT_NAME:-bestbooks}_blobs"
[[ "$blob_volume" =~ ^[a-z0-9][a-z0-9_-]*_blobs$ ]]
test -r "$env_file"
command -v docker >/dev/null
command -v age >/dev/null
command -v age-keygen >/dev/null
# Check CLI support before entering maintenance, not after stopping services.
docker_stop_help="$(docker stop --help)"
if [[ "$docker_stop_help" != *--signal* ]]; then
  echo 'Docker stop does not support --signal; graceful scheduler shutdown is unavailable.' >&2
  exit 1
fi
mkdir -p "$state" "$backups"
chmod 0755 "$state"
chmod 0700 "$backups"
mkdir -p "$deployment_root/shared"
exec 9>"$deployment_root/shared/deploy.lock"
flock -w 120 9
export BOOKFACTORY_ENV_FILE="$env_file" BOOKFACTORY_STATE_DIR="$state"
compose=(docker compose --env-file "$root/deploy/pipeline.env" --env-file "$env_file" -f "$root/compose.yaml")
"${compose[@]}" config --quiet
# Build before blocking requests. A failed build never enters maintenance.
"${compose[@]}" build api web
"${compose[@]}" up -d --wait postgres redis
docker volume create "$blob_volume" >/dev/null
docker run --rm --network none --user 0:0 -v "$blob_volume:/data/blobs" \
  --entrypoint chown "bestbooks-app:${APP_VERSION:-local}" 10001:10001 /data/blobs
printf 'maintenance\n' > "$state/maintenance"
chmod 0644 "$state/maintenance"
phase() {
  local name
  for name in stop backup database blobs retention migrate start check; do
    rm -f "$state/phase-$name"
  done
  touch "$state/phase-$1"
  chmod 0644 "$state/phase-$1"
  printf 'Release phase %s\n' "$1"
}
phase stop
# The public gateway continues serving only maintenance responses while writers stop.
# Expose a fixed phase name, never logs, configuration, or manuscript data.
"${compose[@]}" up -d --no-deps web
# SIGINT raises KeyboardInterrupt in the Python dispatcher. Its executor waits
# for already submitted work before exiting; unlike SIGTERM this preserves an
# active qualification case when it completes within the bounded timeout.
# Stop exactly the running scheduler containers of this Compose project.
scheduler_ids="$("${compose[@]}" ps -q scheduler)"
if [[ -n "$scheduler_ids" ]]; then
  schedulers=()
  while IFS= read -r container; do
    [[ "$container" =~ ^[a-f0-9]{12,64}$ ]] || { echo 'Invalid scheduler container ID.' >&2; exit 1; }
    schedulers+=("$container")
  done <<< "$scheduler_ids"
  docker stop --signal SIGINT --time 2100 "${schedulers[@]}"
fi
# Do not stop other services or begin a backup after a forced scheduler stop.
check_stopped() {
  local service="$1" ids container running exit_code oom inspect_state
  ids="$("${compose[@]}" ps -aq "$service")"
  while IFS= read -r container; do
    [[ -z "$container" ]] && continue
    [[ "$container" =~ ^[a-f0-9]{12,64}$ ]] || { echo "Invalid $service container ID." >&2; return 1; }
    inspect_state="$(docker inspect -f '{{.State.Running}} {{.State.ExitCode}} {{.State.OOMKilled}}' "$container")" || return 1
    read -r running exit_code oom <<< "$inspect_state"
    if [[ "$running" != false || ! "$exit_code" =~ ^[0-9]+$ || "$exit_code" == 137 || "$oom" != false ]]; then
      echo "Forced or unconfirmed stop detected for $service; leave maintenance enabled and reconcile jobs." >&2
      return 1
    fi
  done <<< "$ids"
}
check_stopped scheduler
# Stop every remaining application writer before copying database and blobs.
"${compose[@]}" stop -t 180 api
"${compose[@]}" stop -t 1800 worker
check_stopped api
check_stopped worker
trap 'echo "Release failed; maintenance remains active. Inspect logs and restore plan." >&2' ERR
phase backup
identity="$deployment_root/shared/backup-age.key"
if [[ ! -s "$identity" ]]; then
  age-keygen -o "$identity" >/dev/null 2>&1
  chmod 0600 "$identity"
fi
BOOKFACTORY_RELEASE_PROGRESS=1 BOOKFACTORY_LOCK_HELD=1 BOOKFACTORY_ROOT="$deployment_root" bash "$root/scripts/backup.sh"
phase migrate
"${compose[@]}" --profile tools run --rm --no-deps --entrypoint python migrate /opt/bookfactory/scripts/verify-db-migration.py
"${compose[@]}" --profile tools run --rm migrate
"${compose[@]}" run --rm --no-deps --entrypoint python api /opt/bookfactory/scripts/verify-db-runtime.py
phase start
"${compose[@]}" up -d --wait api web
api_id="$("${compose[@]}" ps -q api)"
check_ready() {
  docker exec "$api_id" python -c "import json,urllib.request; body=json.load(urllib.request.urlopen('http://127.0.0.1:8000/health/ready',timeout=5)); assert body.get('status') == 'ok', 'Readiness is degraded'"
}
check_ready
phase check
"${compose[@]}" up -d --wait --wait-timeout 60 worker scheduler
worker_id="$("${compose[@]}" ps -q worker)"
scheduler_id="$("${compose[@]}" ps -q scheduler)"
[[ "$worker_id" =~ ^[a-f0-9]{12,64}$ && "$scheduler_id" =~ ^[a-f0-9]{12,64}$ ]]
worker_hostname="$(docker inspect -f '{{.Config.Hostname}}' "$worker_id")"
[[ "$worker_hostname" =~ ^[a-zA-Z0-9_.-]+$ ]]
scheduler_state="$(docker inspect -f '{{.State.Running}} {{.State.Restarting}} {{.RestartCount}} {{.State.StartedAt}}' "$scheduler_id")"
[[ "$scheduler_state" == 'true false '* ]]
deadline=$((SECONDS+60))
worker_ok=0
while (( SECONDS < deadline )); do
  if timeout 8 docker exec "$worker_id" celery -A bookfactory.jobs:celery inspect ping --destination "celery@$worker_hostname" --timeout 3 >/dev/null 2>&1; then
    worker_ok=1
    break
  fi
  sleep 2
done
(( worker_ok == 1 )) || { echo 'Worker did not answer its Celery ping in time.' >&2; exit 1; }
sleep 3
[[ "$(docker inspect -f '{{.State.Running}} {{.State.Restarting}} {{.RestartCount}} {{.State.StartedAt}}' "$scheduler_id")" == "$scheduler_state" ]] || { echo 'Scheduler stopped or restarted during startup.' >&2; exit 1; }
check_ready
rm -f "$state/maintenance"
trap - ERR
echo 'Release completed; maintenance disabled. Local pre-release snapshot created.'
