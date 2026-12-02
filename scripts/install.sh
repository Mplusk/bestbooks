#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$root"
env_file="${BOOKFACTORY_ENV_FILE:-/opt/bestbooks/shared/.env}"
if [[ ! -f "$env_file" ]]; then
  echo "Missing configuration: $env_file" >&2
  exit 1
fi
if (( $(df -Pk /opt | awk 'NR==2 {print $4}') < 2097152 )); then
  echo 'At least 2 GiB free disk space is required.' >&2
  exit 1
fi
command -v docker >/dev/null
docker compose version >/dev/null
export BOOKFACTORY_ENV_FILE="$env_file"
install -d -m 0755 "${BOOKFACTORY_STATE_DIR:-/opt/bestbooks/shared/state}"
compose=(docker compose --env-file "$env_file" -f "$root/compose.yaml")
"${compose[@]}" config --quiet
exec bash "$root/scripts/release.sh"
