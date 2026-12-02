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
mkdir -p "$state" "$backups"
chmod 0755 "$state"
chmod 0700 "$backups"
mkdir -p "$deployment_root/shared"
exec 9>"$deployment_root/shared/deploy.lock"
flock -w 120 9
export BOOKFACTORY_ENV_FILE="$env_file" BOOKFACTORY_STATE_DIR="$state"
compose=(docker compose --env-file "$env_file" -f "$root/compose.yaml")
"${compose[@]}" config --quiet
# Build before blocking requests. A failed build never enters maintenance.
"${compose[@]}" build api web
"${compose[@]}" up -d --wait postgres redis
docker volume create "$blob_volume" >/dev/null
docker run --rm --network none --user 0:0 -v "$blob_volume:/data/blobs" \
  --entrypoint chown "bestbooks-app:${APP_VERSION:-local}" 10001:10001 /data/blobs
printf 'maintenance\n' > "$state/maintenance"
chmod 0644 "$state/maintenance"
# Stop every application writer before copying database and blobs. No task is
# intentionally hard-killed: deployments abort if a graceful stop fails.
"${compose[@]}" stop -t 180 scheduler api
"${compose[@]}" stop -t 1800 worker
for service in scheduler api worker; do
  container="$("${compose[@]}" ps -aq "$service")"
  if [[ -n "$container" ]] && [[ "$(docker inspect -f '{{.State.ExitCode}}' "$container")" == 137 ]]; then
    echo "Forced stop detected for $service; leave maintenance enabled and reconcile jobs." >&2
    exit 1
  fi
done
trap 'echo "Release failed; maintenance remains active. Inspect logs and restore plan." >&2' ERR
identity="$deployment_root/shared/backup-age.key"
if [[ ! -s "$identity" ]]; then
  age-keygen -o "$identity" >/dev/null 2>&1
  chmod 0600 "$identity"
fi
BOOKFACTORY_LOCK_HELD=1 BOOKFACTORY_ROOT="$deployment_root" bash "$root/scripts/backup.sh"
"${compose[@]}" --profile tools run --rm --no-deps --entrypoint python migrate /opt/bookfactory/scripts/verify-db-migration.py
"${compose[@]}" --profile tools run --rm migrate
"${compose[@]}" run --rm --no-deps --entrypoint python api /opt/bookfactory/scripts/verify-db-runtime.py
"${compose[@]}" up -d --wait api web
api_id="$("${compose[@]}" ps -q api)"
docker exec "$api_id" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready',timeout=5)"
"${compose[@]}" up -d worker scheduler
rm -f "$state/maintenance"
trap - ERR
echo 'Release completed; maintenance disabled. Local pre-release snapshot created.'
