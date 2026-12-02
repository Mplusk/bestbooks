#!/usr/bin/env bash
set -euo pipefail
umask 077
base=/opt/bestbooks
repo="$base/shared/repository.git"
ssh_dir="$base/shared/deploy-ssh"
test -r "$ssh_dir/id_ed25519" && test -s "$ssh_dir/known_hosts"
exec 9>"$base/shared/pull.lock"
flock -n 9 || exit 0
export GIT_SSH_COMMAND="ssh -i $ssh_dir/id_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$ssh_dir/known_hosts"
if [[ ! -d "$repo" ]]; then
  git init --bare "$repo"
  git -C "$repo" remote add origin git@github.com:Mplusk/bestbooks.git
fi
git -C "$repo" fetch --no-tags origin '+refs/heads/deploy-ready:refs/heads/deploy-ready'
commit="$(git -C "$repo" rev-parse --verify 'refs/heads/deploy-ready^{commit}')"
[[ "$commit" =~ ^[0-9a-f]{40}$ ]]
if [[ -L "$base/current" ]] && [[ "$(basename "$(readlink -f "$base/current")")" == "$commit" ]]; then
  exit 0
fi
if [[ -e "$base/releases/$commit" ]]; then
  echo 'A previous attempt for this commit exists. Operator intervention is required.' >&2
  exit 1
fi
if [[ -L "$base/current" ]]; then
  previous="$(basename "$(readlink -f "$base/current")")"
  [[ "$previous" =~ ^[0-9a-f]{40}$ ]]
  git -C "$repo" merge-base --is-ancestor "$previous" "$commit" || { echo 'Non-fast-forward deploy refused' >&2; exit 1; }
fi
{ printf '%s\n' "$commit"; git -C "$repo" archive --format=tar.gz "$commit"; } | /usr/local/libexec/bestbooks-receive-release
