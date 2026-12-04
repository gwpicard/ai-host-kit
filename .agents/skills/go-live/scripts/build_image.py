"""Build the first application image on a recorded Coolify place, after review."""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
from readiness import host_fit, local_state
import approval_gate as gate

recipe = host_fit.RECIPES / 'coolify-hetzner' / 'scripts'
sys.path.insert(0, str(recipe))
from node import bootstrap, tailscale_env
from place import fingerprint, tailnet_address


# SSH standard input carries the committed build context. The metadata check
# runs on the same connection that receives it. Only the image ID is returned.
REMOTE_BUILD = r"""
set -eu
server=$1
image=$2
dockerfile=$3
context=$4
revision=$5
test "$(curl -fsS --max-time 5 http://169.254.169.254/hetzner/v1/metadata/instance-id)" = "$server" || exit 40
exec 9>"/run/lock/ai-host-kit-build-${image##*/}.lock"
flock -n 9 || exit 41
docker info > /dev/null
if docker image inspect "$image" > /dev/null 2>&1; then
    actual=$(docker image inspect --format '{{index .Config.Labels "org.ai-host-kit.context"}}' "$image")
    test "$actual" = "$context" || exit 42
else
    docker build --label "org.ai-host-kit.context=$context" \
        --label "org.opencontainers.image.revision=$revision" \
        --tag "$image" --file "$dockerfile" - > /dev/null || exit 43
fi
docker image inspect --format '{{.Id}}' "$image"
"""


# Inspect one tag in one Docker call so the ID and both labels refer to the same image.
REMOTE_INSPECT = r"""
set -eu
server=$1 image=$2 context=$3 revision=$4
id=$(curl --noproxy '*' -fsS --max-time 5 http://169.254.169.254/hetzner/v1/metadata/instance-id)
[ "$id" = "$server" ] || exit 40
fmt='{{.Id}}|{{index .Config.Labels "org.ai-host-kit.context"}}|{{index .Config.Labels "org.opencontainers.image.revision"}}'
row=$(docker image inspect --format "$fmt" "$image") || exit 44
image_id=${row%%|*}
[ "$row" = "$image_id|$context|$revision" ] || exit 42
digest=${image_id#sha256:}
case "$digest" in *[!0-9a-f]*|'') exit 42;; esac
[ "${#digest}" = 64 ] && [ "$image_id" = "sha256:$digest" ] || exit 42
printf '%s\n' "$image_id"
"""


class BuildRefused(ValueError):
    """A fixed diagnostic suitable for display."""


def prepare_source(repo, commit, archive):
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise BuildRefused('Supply the full source commit.')
    git = ['git', '-C', str(repo)]
    resolved = subprocess.check_output(git + ['rev-parse', '--verify', commit + '^{commit}'],
                                       stderr=subprocess.DEVNULL).decode().strip()
    if resolved != commit:
        raise BuildRefused('Select a commit rather than a tag object.')
    if any(entry.startswith(b'160000 ') for entry in subprocess.check_output(
            git + ['ls-tree', '-r', '-z', commit], stderr=subprocess.DEVNULL).split(b'\0')):
        raise BuildRefused('A Git submodule needs a separate build context.')
    subprocess.run(git + ['archive', '--format=tar', commit], stdout=archive,
                   stderr=subprocess.DEVNULL, check=True)
    archive.seek(0)
    with tarfile.open(fileobj=archive, mode='r:') as tree:
        member = tree.getmember('hosting/handover.json')
        if not member.isfile():
            raise BuildRefused('The committed handover must be a regular file.')
        with tempfile.NamedTemporaryFile() as handover_file:
            handover_file.write(tree.extractfile(member).read())
            handover_file.flush()
            handover = host_fit.handover(Path(handover_file.name))
        dockerfile = handover['image'].get('dockerfile')
        if not dockerfile or not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_./-]*', dockerfile
                                              ) or '..' in PurePosixPath(dockerfile).parts:
            raise BuildRefused('Choose an image handover with a relative Dockerfile path.')
        if not tree.getmember(dockerfile).isfile():
            raise BuildRefused('The committed Dockerfile must be a regular file.')
        for member in tree:
            name = PurePosixPath(member.name).name
            if (name == '.env' or name.startswith('.env.')) and not name.endswith('.example'):
                raise BuildRefused('Remove committed environment files from the build context.')
    archive.seek(0)
    digest = hashlib.sha256()
    for chunk in iter(lambda: archive.read(1024 * 1024), b''):
        digest.update(chunk)
    archive.seek(0)
    return handover['tool']['name'], dockerfile, digest.hexdigest()


def build_effect(place_path, tool, commit, context):
    place = host_fit.read('place-record', place_path)
    if (place.get('phase') != 'place' or place.get('choice', {}).get('host') != 'coolify-hetzner'
            or not place.get('infrastructure') or local_state(place_path) !=
            'apply recorded locally; current provider state unverified'):
        raise BuildRefused('A current Coolify place and its matching setup journal are required.')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', tool):
        raise BuildRefused('Use a lowercase tool name suitable for a local image tag.')
    address = tailnet_address(place['infrastructure']['tailnet_ipv4'])
    image = f'ai-host-kit/{tool}:{commit}'
    # The archive includes the commit ID and the handover naming the Dockerfile.
    summary = (f"Build {tool} from commit {commit[:12]} on {place['place']['name']} "
               f"(Hetzner server {place['infrastructure']['server_id']}, tailnet {address}). "
               "Send the committed Git archive to this server and run its Dockerfile with network access. "
               "The build can download dependencies, contact external services and retain image layers on the server. "
               "Anyone with Docker administration on this server can inspect the resulting image and cache. "
               "Starting, stopping or redeploying an application and changing its access rules require separate operations.")
    return place, image, dict(action='tool-build-image', place_sha256=fingerprint(place),
                              plan_sha256=context, effect=summary)


def remote_image_id(place, script, arguments, stdin, timeout):
    bootstrap(place)
    infra = place['infrastructure']
    address = tailnet_address(infra['tailnet_ipv4'])
    command = shlex.join(['sh', '-c', script, 'host-kit', str(infra['server_id']), *arguments])
    result = subprocess.run(['tailscale', 'ssh', 'root@' + address, command],
                            stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=tailscale_env(), timeout=timeout)
    reasons = {40: 'The server identity changed.', 41: 'Another build holds this image lock.',
               42: 'The retained image identity or source labels differ.',
               43: 'Docker could not build the image from the approved archive.',
               44: 'Docker could not inspect the selected local image tag.'}
    if result.returncode:
        raise BuildRefused(reasons.get(result.returncode, 'The image operation did not finish. Check the place before retrying.'))
    image_id = result.stdout.decode('ascii').strip()
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', image_id):
        raise BuildRefused('The server did not return a verifiable Docker image ID.')
    return image_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['plan', 'build', 'inspect'])
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--place', required=True, type=Path)
    parser.add_argument('--approval', type=Path)
    args = parser.parse_args()
    if args.command == 'build' and not args.approval:
        parser.error('build needs a new --approval file')
    with tempfile.TemporaryFile() as archive:
        tool, dockerfile, context = prepare_source(args.repo, args.commit, archive)
        place, image, effect = build_effect(args.place, tool, args.commit, context)
        gate.effect_sha(effect)
        if args.command == 'inspect':
            image_id = remote_image_id(place, REMOTE_INSPECT, [image, context, args.commit], subprocess.DEVNULL, 45)
            print('Verified image:', image, image_id)
            return
        if args.command == 'plan':
            print(effect['effect'])
            print('Source commit:', args.commit)
            print('Local image tag on the server:', image)
            print('Build context SHA-256:', context)
            return
        gate.approve_effect(effect, args.approval)
        gate.match_effect(effect, args.approval)
        if host_fit.read('place-record', args.place) != place or local_state(args.place) != 'apply recorded locally; current provider state unverified':
            raise BuildRefused('The selected place changed during approval.')
        print('Checking the place and building the image. This can take several minutes.', flush=True)
        image_id = remote_image_id(place, REMOTE_BUILD, [image, dockerfile, context, args.commit], archive, 3600)
        print('Verified image:', image, image_id)


if __name__ == '__main__':
    try:
        main()
    except (BuildRefused, gate.GateRefused) as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, OSError, tarfile.TarError, subprocess.SubprocessError):
        sys.exit('Could not complete the image stage. Check the commit, place, approval file and private connection.')
