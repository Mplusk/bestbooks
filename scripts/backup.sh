#!/usr/bin/env bash
# Online database snapshot while blob persistence is not yet implemented.
# Refuse rather than claim consistency if any blob appears.
set -euo pipefail
umask 077
root="${BOOKFACTORY_ROOT:-/opt/bestbooks}"
identity="$root/shared/backup-age.key"
backups="$root/backups"
state="${BOOKFACTORY_STATE_DIR:-$root/shared/state}"
project="${COMPOSE_PROJECT_NAME:-bestbooks}"
volume="${project}_blobs"
[[ "$project" =~ ^[a-z0-9][a-z0-9_-]*$ ]]
test -s "$identity"
command -v age >/dev/null
mkdir -p "$backups" "$root/shared" "$state"
chmod 0700 "$backups"
chmod 0755 "$state"
local_status=pending
offsite=not_configured
status_write() {
  tmp="$(mktemp "$state/.backup-status.XXXXXXXX")"
  printf '{"local_status":"%s","offsite_status":"%s","timestamp":"%s"}\n' "$local_status" "$offsite" "$(date -u +%FT%TZ)" > "$tmp"
  chmod 0644 "$tmp"
  mv -f "$tmp" "$state/backup-status.json"
}
on_error() {
  if [[ "$local_status" == pending ]]; then local_status=failed; fi
  if [[ "$offsite" == running ]]; then offsite=failed; fi
  status_write
  echo 'Backup failed. Staging data retained for inspection.' >&2
}
trap on_error ERR
exec 9>"$root/shared/deploy.lock"
flock -w 120 9
postgres_id="$(docker ps --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=postgres --format '{{.ID}}')"
[[ "$postgres_id" =~ ^[a-f0-9]{12,64}$ ]]
image='pgvector/pgvector:0.8.2-pg17@sha256:feb68f4f15446397d8cac7f4fe48fe4586de83160d1fc48b46283312d1a33966'
blob_entries() {
  docker run --rm --network none -v "$volume:/source:ro" --entrypoint sh "$image" -c 'find /source -mindepth 1 -print -quit'
}
entries="$(blob_entries)"
if [[ -n "$entries" ]]; then
  echo 'Blob directory is non-empty; consistent snapshot barrier is required.' >&2
  on_error
  exit 1
fi
stage="$(mktemp -d "$backups/.auto.XXXXXXXX")"
recipient="$(age-keygen -y "$identity")"
docker exec "$postgres_id" sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' | age -r "$recipient" > "$stage/database.pgdump.age"
age -d -i "$identity" "$stage/database.pgdump.age" | docker exec -i "$postgres_id" pg_restore --list >/dev/null
docker run --rm --network none -v "$volume:/source:ro" --entrypoint tar "$image" -C /source -czf - . | age -r "$recipient" > "$stage/blobs.tar.gz.age"
age -d -i "$identity" "$stage/blobs.tar.gz.age" | gzip -t
entries="$(blob_entries)"
if [[ -n "$entries" ]]; then
  echo 'Blob directory changed during backup; snapshot rejected.' >&2
  on_error
  exit 1
fi
printf '{"blob_count":0,"mode":"postgres_dump_empty_blobs","version":1}\n' > "$stage/manifest.json"
(cd "$stage" && sha256sum database.pgdump.age blobs.tar.gz.age manifest.json > SHA256SUMS)
if [[ -L "$root/current" ]]; then basename "$(readlink -f "$root/current")" > "$stage/app-version"; else printf 'unknown\n' > "$stage/app-version"; fi
destination="$backups/auto-$(date -u +%Y%m%dT%H%M%SZ)"
mv "$stage" "$destination"
local_status=completed
if [[ -f "$root/shared/restic.env" ]]; then
  offsite=running
  command -v restic >/dev/null || { echo 'Restic configured but unavailable' >&2; exit 1; }
  set -a
  # This is an operator-controlled root-only configuration, never a request parameter.
  source "$root/shared/restic.env"
  set +a
  restic backup --tag bestbooks "$destination"
  offsite=completed
fi
status_write
trap - ERR
echo 'Local encrypted database and empty-blob snapshot verified; offsite:' "$offsite"
