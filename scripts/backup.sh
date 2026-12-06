#!/usr/bin/env bash
# Online PostgreSQL snapshot and immutable blob manifest. Do not run any blob
# garbage collector until snapshot references are durably pinned.
set -euo pipefail
umask 077
root="${BOOKFACTORY_ROOT:-/opt/bestbooks}"
identity="$root/shared/backup-age.key"
backups="${BOOKFACTORY_BACKUP_DIR:-$root/backups}"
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
retention=not_run
metadata=not_run
status_write() {
  tmp="$(mktemp "$state/.backup-status.XXXXXXXX")"
  printf '{"local_status":"%s","offsite_status":"%s","retention_status":"%s","metadata_status":"%s","timestamp":"%s"}\n' "$local_status" "$offsite" "$retention" "$metadata" "$(date -u +%FT%TZ)" > "$tmp"
  chmod 0644 "$tmp"
  mv -f "$tmp" "$state/backup-status.json"
}
on_error() {
  if [[ "$local_status" == pending ]]; then local_status=failed; fi
  if [[ "$offsite" == running ]]; then offsite=failed; fi
  if [[ "$retention" == running ]]; then retention=failed; fi
  status_write
  echo 'Backup failed. Staging data retained for inspection.' >&2
}
trap on_error ERR
if [[ "${BOOKFACTORY_LOCK_HELD:-0}" != 1 ]]; then
  exec 9>"$root/shared/deploy.lock"
  flock -w 120 9
fi
postgres_id="$(docker ps --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=postgres --format '{{.ID}}')"
[[ "$postgres_id" =~ ^[a-f0-9]{12,64}$ ]]
stage="$(mktemp -d "$backups/.auto.XXXXXXXX")"
backup_phase() {
  [[ "${BOOKFACTORY_RELEASE_PROGRESS:-0}" == 1 ]] || return 0
  touch "$state/phase-$1"
  chmod 0644 "$state/phase-$1"
}
python3 "$(dirname "${BASH_SOURCE[0]}")/backup_snapshot.py" "$postgres_id" "$volume" "$identity" "$stage"
backup_phase database
# Listing the TOC can close stdin before age authenticates the final chunks.
# Read the complete archive without executing SQL or persisting plaintext.
age -d -i "$identity" "$stage/database.pgdump.age" | docker exec -i "$postgres_id" pg_restore --exit-on-error --file=/dev/null
backup_phase blobs
age -d -i "$identity" "$stage/blobs.tar.gz.age" | gzip -t
# Authenticate and validate the third encrypted artifact before promoting the
# snapshot or pruning any older copy. pipefail also propagates age failures.
age -d -i "$identity" "$stage/manifest.json.age" | python3 "$(dirname "${BASH_SOURCE[0]}")/verify_snapshot_manifest.py"
(cd "$stage" && sha256sum database.pgdump.age blobs.tar.gz.age manifest.json.age > SHA256SUMS)
if [[ -L "$root/current" ]]; then basename "$(readlink -f "$root/current")" > "$stage/app-version"; else printf 'unknown\n' > "$stage/app-version"; fi
destination="$backups/auto-$(date -u +%Y%m%dT%H%M%SZ)-${stage##*.auto.}"
mv "$stage" "$destination"
if python3 "$(dirname "${BASH_SOURCE[0]}")/record_backup_success.py" "$destination" "$state"; then
  metadata=completed
else
  result=$?
  # A verified backup must not fail the release solely because optional
  # dashboard metadata could not be written. Verification failures remain fatal.
  if [[ "$result" != 3 ]]; then (exit "$result"); fi
  metadata=failed
  echo 'Backup was verified, but its dashboard metadata could not be recorded.' >&2
fi
local_status=completed
backup_phase retention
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
retention=running
python3 "$(dirname "${BASH_SOURCE[0]}")/backup_retention.py" "$backups" "$(basename "$destination")"
retention=completed
status_write
trap - ERR
echo 'Local encrypted database and referenced-blob snapshot verified; offsite:' "$offsite"
