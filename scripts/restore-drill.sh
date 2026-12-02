#!/usr/bin/env bash
# Restores the latest automatically-created backup into a disposable database.
set -euo pipefail
umask 077
root="${BOOKFACTORY_ROOT:-/opt/bestbooks}"
state="${BOOKFACTORY_STATE_DIR:-$root/shared/state}"
project="${COMPOSE_PROJECT_NAME:-bestbooks}"
[[ "$project" =~ ^[a-z0-9][a-z0-9_-]*$ ]]
identity="$root/shared/backup-age.key"
test -s "$identity"
mkdir -p "$state"
chmod 0755 "$state"
drill_failed() {
  tmp="$(mktemp "$state/.restore-drill.XXXXXXXX")"
  printf '{"status":"failed","timestamp":"%s"}\n' "$(date -u +%FT%TZ)" > "$tmp"
  chmod 0644 "$tmp"
  mv -f "$tmp" "$state/restore-drill.json"
}
trap drill_failed ERR
exec 9>"$root/shared/deploy.lock"
flock -w 120 9
snapshot="$(find "$root/backups" -mindepth 1 -maxdepth 1 -type d -name 'auto-*' | sort | tail -1)"
[[ -n "$snapshot" ]] && test -f "$snapshot/manifest.json"
(cd "$snapshot" && sha256sum -c SHA256SUMS)
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d == {"blob_count":0,"mode":"postgres_dump_empty_blobs","version":1}' "$snapshot/manifest.json"
age -d -i "$identity" "$snapshot/blobs.tar.gz.age" | tar -tzf - | awk '$0 != "./" { bad=1 } END { exit bad }'
postgres_id="$(docker ps --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=postgres --format '{{.ID}}')"
[[ "$postgres_id" =~ ^[a-f0-9]{12,64}$ ]]
database="bf_drill_$(date -u +%Y%m%d%H%M%S)"
[[ "$database" =~ ^bf_drill_[0-9]{14}$ ]]
docker exec "$postgres_id" sh -c 'createdb -U "$POSTGRES_USER" "$1"' _ "$database"
cleanup() { docker exec "$postgres_id" sh -c 'dropdb -U "$POSTGRES_USER" --if-exists "$1"' _ "$database" >/dev/null; }
trap cleanup EXIT
age -d -i "$identity" "$snapshot/database.pgdump.age" | docker exec -i "$postgres_id" sh -c 'pg_restore --exit-on-error --no-owner --no-acl -U "$POSTGRES_USER" -d "$1"' _ "$database"
tables="$(docker exec "$postgres_id" sh -c 'psql -U "$POSTGRES_USER" -d "$1" -Atc "SELECT count(*) FROM information_schema.tables WHERE table_schema = '\''public'\''"' _ "$database")"
[[ "$tables" =~ ^[0-9]+$ ]] && (( tables > 1 ))
version="$(docker exec "$postgres_id" sh -c 'psql -U "$POSTGRES_USER" -d "$1" -Atc "SELECT version_num FROM alembic_version"' _ "$database")"
[[ -n "$version" ]]
projects="$(docker exec "$postgres_id" sh -c 'psql -U "$POSTGRES_USER" -d "$1" -Atc "SELECT count(*) FROM literature_projects"' _ "$database")"
revisions="$(docker exec "$postgres_id" sh -c 'psql -U "$POSTGRES_USER" -d "$1" -Atc "SELECT count(*) FROM literature_revisions"' _ "$database")"
[[ "$projects" =~ ^[0-9]+$ && "$revisions" =~ ^[0-9]+$ ]]
tmp="$(mktemp "$state/.restore-drill.XXXXXXXX")"
printf '{"status":"completed","timestamp":"%s","snapshot":"%s","tables":%s,"projects":%s,"revisions":%s}\n' "$(date -u +%FT%TZ)" "$(basename "$snapshot")" "$tables" "$projects" "$revisions" > "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" "$state/restore-drill.json"
echo 'Restore drill passed; tables:' "$tables"
