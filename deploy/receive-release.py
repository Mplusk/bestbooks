#!/usr/bin/env python3
"""Constrained SSH deploy entry point. Install root-owned, outside releases."""
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

MAX_ARCHIVE = 100 * 1024 * 1024
MAX_EXPANDED = 500 * 1024 * 1024
header = sys.stdin.buffer.readline(42)
match = re.fullmatch(rb"([0-9a-f]{40})\n", header)
if not match:
    sys.exit("Invalid deploy command")
commit = match.group(1).decode('ascii')
payload = sys.stdin.buffer.read(MAX_ARCHIVE + 1)
if len(payload) > MAX_ARCHIVE:
    sys.exit("Archive exceeds size limit")
base = Path('/opt/bestbooks/releases')
base.mkdir(mode=0o700, parents=True, exist_ok=True)
target = base / commit
if target.exists():
    sys.exit("Release already exists")
with tempfile.TemporaryDirectory(prefix='.unpack-', dir=base) as temp:
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as archive:
        members = archive.getmembers()
        if sum(item.size for item in members) > MAX_EXPANDED:
            sys.exit('Expanded archive exceeds size limit')
        for item in members:
            path = Path(item.name)
            if path.is_absolute() or '..' in path.parts or not (item.isfile() or item.isdir()):
                sys.exit('Unsafe archive member')
        archive.extractall(path=temp, filter='data')
    os.rename(temp, target)
env = os.environ.copy()
env['APP_VERSION'] = commit
env['BOOKFACTORY_ENV_FILE'] = '/opt/bestbooks/shared/.env'
subprocess.run(['/bin/bash', str(target / 'scripts/release.sh')], cwd=target, env=env, check=True)
current = Path('/opt/bestbooks/current')
new_link = current.with_name('.current-next')
new_link.unlink(missing_ok=True)
new_link.symlink_to(target, target_is_directory=True)
os.replace(new_link, current)
print('Deployed release', commit)
