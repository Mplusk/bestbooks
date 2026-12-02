#!/usr/bin/env bash
# Restricted SSH forced command: stream one complete encrypted snapshot.
set -euo pipefail
umask 077
[[ "${SSH_ORIGINAL_COMMAND:-}" == fetch ]] || exit 1
root=/opt/bestbooks
exec 9>"$root/shared/deploy.lock"
flock -w 120 9
snapshot="$(find "$root/backups" -mindepth 1 -maxdepth 1 -type d -name 'auto-*' | sort | tail -1)"
[[ -n "$snapshot" && -f "$snapshot/SHA256SUMS" ]]
(cd "$snapshot" && sha256sum -c SHA256SUMS >/dev/null)
tmp="$(mktemp -d /run/bestbooks-offsite.XXXXXXXX)"
trap 'rm -rf -- "$tmp"' EXIT
recipient="$(age-keygen -y "$root/shared/backup-age.key")"
age -r "$recipient" < "$root/shared/.env" > "$tmp/runtime.env.age"
tar -C "$root/backups" -cf - "$(basename "$snapshot")" -C "$root/shared" backup-age.key -C "$tmp" runtime.env.age
