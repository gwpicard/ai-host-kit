"""Record an exclusive resource operation on the selected Hetzner server."""
import shlex
import subprocess
import postgres as pg


# An exclusive remote directory limits a resource to one write across operators.
# Checking the instance in the same SSH invocation binds the marker to the selected server.
MARKER = r"""
import os, stat, sys, urllib.request
from pathlib import Path
stage, server_id, database, digest, purpose = sys.argv[1:]
if purpose not in ('backup', 'preview'): sys.exit(1)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open('http://169.254.169.254/hetzner/v1/metadata/instance-id', timeout=4) as response:
    if response.read(64).decode().strip() != server_id: sys.exit(1)
root = Path('/var/lib/ai-host-kit-' + purpose + '-claims')
if stage == 'spend': root.mkdir(mode=0o700, exist_ok=True)
directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
info = os.fstat(directory)
if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700: sys.exit(1)
if stage == 'spend':
    os.mkdir(database, 0o700, dir_fd=directory)
    os.fsync(directory)
db = os.open(database, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
if stage == 'spend':
    fd = os.open('effect', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=db)
    with os.fdopen(fd, 'w') as stream:
        stream.write(digest); stream.flush(); os.fsync(stream.fileno())
    os.fsync(db)
else:
    fd = os.open('effect', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=db)
    if not stat.S_ISREG(os.fstat(fd).st_mode) or os.read(fd, 65).decode() != digest: sys.exit(1)
"""


def claim_marker(place, slot, digest, stage, *, purpose='backup'):
    infra = place['infrastructure']
    args = ['python3', '-c', MARKER, stage, str(infra['server_id']), pg.identity(slot), digest, purpose]
    host = 'root@' + pg.tailnet_address(infra['tailnet_ipv4'])
    result = subprocess.run(['tailscale', 'ssh', host, shlex.join(args)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=pg.tailscale_env(), timeout=20)
    pg.require(result.returncode == 0, 'Could not verify the one-use resource marker on this server. Inspect the attempt.')
