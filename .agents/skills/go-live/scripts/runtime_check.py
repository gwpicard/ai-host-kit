"""Read the web and worker containers of a private first deployment over the tailnet."""
import argparse
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile

sys.dont_write_bytecode = True
import runtime_plan
from runtime_plan import migrate

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'check-live' / 'scripts'))
from logs_probe import bounded, Unavailable

# Docker's formatted reply remains on the server. SSH returns a fixed status
# only; an unexpected command, user or label can contain private text.
REMOTE = r"""
set -eu
server=$1 service=$2 tag=$3 image=$4 name=$5 port=$6 db_uuid=$7 legacy=$8 overlay=$9
wrong() { printf '%s\n' mismatch; exit 0; }
id=$(curl --noproxy '*' -fsS --max-time 3 http://169.254.169.254/hetzner/v1/metadata/instance-id)
[ "$id" = "$server" ] || wrong
found=$(docker image inspect --format '{{.Id}}' "$tag")
[ "$found" = "$image" ] || wrong
fmt='{{.Name}}|{{.Image}}|{{.Config.Image}}|{{.State.Status}}|{{.Config.User}}|{{json .Config.Entrypoint}}|{{json .Config.Cmd}}|{{index .Config.Labels "com.docker.compose.service"}}|{{len .HostConfig.PortBindings}}|{{.HostConfig.PublishAllPorts}}|{{index .Config.Labels "traefik.enable"}}|{{range .Mounts}}{{if eq .Destination "/run/kit"}}{{.Type}}:{{.RW}}{{end}}{{end}}'
for role in web worker; do
  container="$role-$service"
  cid=$(docker container inspect --format '{{.Id}}' "$container")
  case "$cid" in *[!0-9a-f]*|'') wrong;; esac
  [ "${#cid}" = 64 ] || wrong
  fields=$(docker container inspect --format "$fmt" "$cid")
  expected="/$container|$image|$tag|running|node|[\"/bin/sh\",\"/run/kit/start\"]|[\"$role\"]|$role|0|false|false|bind:false"
  [ "$fields" = "$expected" ] || wrong
  network=$(docker container inspect --format '{{.HostConfig.NetworkMode}}' "$cid")
  case "$network" in ""|host|none|container:*) wrong;; esac
  if [ -n "$db_uuid$legacy$overlay" ]; then
    count=$(docker container inspect --format '{{len .Mounts}}' "$cid")
    expected_count=1
    [ -z "$db_uuid" ] || expected_count=$((expected_count+1))
    [ -z "$overlay" ] || expected_count=$((expected_count+1))
    [ "$count" = "$expected_count" ] || wrong
  fi
  if [ -n "$legacy" ]; then
    app_mount=$(docker container inspect --format '{{range .Mounts}}{{if eq .Destination "/run/kit"}}{{.Type}}|{{.Source}}|{{.RW}}{{end}}{{end}}' "$cid")
    [ "$app_mount" = "bind|$legacy/$role|false" ] || wrong
  fi
  if [ -n "$overlay" ]; then
    start_mount=$(docker container inspect --format '{{range .Mounts}}{{if eq .Destination "/run/kit/start"}}{{.Type}}|{{.Source}}|{{.RW}}{{end}}{{end}}' "$cid")
    [ "$start_mount" = "bind|$overlay/$role/start|false" ] || wrong
  fi
  if [ -n "$db_uuid" ]; then
    app_mount=$(docker container inspect --format '{{range .Mounts}}{{if eq .Destination "/run/kit"}}{{.Type}}|{{.Source}}|{{.RW}}{{end}}{{end}}' "$cid")
    db_mount=$(docker container inspect --format '{{range .Mounts}}{{if eq .Destination "/run/kit-database"}}{{.Type}}|{{.Source}}|{{.RW}}{{end}}{{end}}' "$cid")
    [ "$app_mount" = "bind|/root/.ai-host-kit-$db_uuid-runtime-app/$role|false" ] || wrong
    [ "$db_mount" = "bind|/root/.ai-host-kit-$db_uuid-runtime-db/$role|false" ] || wrong
  fi
  labels=$(docker container inspect --format '{{index .Config.Labels "docktail.service.enable"}}|{{index .Config.Labels "docktail.service.name"}}|{{index .Config.Labels "docktail.service.port"}}|{{index .Config.Labels "docktail.service.service-port"}}|{{index .Config.Labels "docktail.service.protocol"}}' "$cid")
  case "$role" in
    web) web_id=$cid; [ "$labels" = "true|$name|$port|443|http" ] || wrong ;;
    worker) worker_id=$cid; [ "$labels" = "||||" ] || wrong ;;
  esac
done
[ "$web_id" != "$worker_id" ] || wrong
web_now=$(docker container inspect --format '{{.Id}}' "web-$service")
worker_now=$(docker container inspect --format '{{.Id}}' "worker-$service")
image_now=$(docker image inspect --format '{{.Id}}' "$tag")
[ "$web_now" = "$web_id" ] && [ "$worker_now" = "$worker_id" ] && [ "$image_now" = "$image" ] || wrong
printf '%s\n' matched
"""


def inspect(args, *, allowed_states=('start_requested', 'verified')):
    tool, _ = migrate.committed_inputs(args.repo, args.commit)
    runtime_plan.runtime_config(tool)
    place, _ = migrate.pg.current_place(args.place)
    receipt = migrate.pg.host_fit.rv.read_json(args.deployment)
    if receipt['state'] not in allowed_states:
        return 2, 'could not check: the deployment receipt has no confirmed start request'
    return observe_roles(tool, place, receipt, args.commit, args.image_id)


def observe_roles(tool, place, receipt, commit, image_id):
    name = tool['tool']['name']
    if (receipt['place'] != place['place']['name'] or receipt['service'] != name
            or receipt['commit'] != commit or receipt['image_id'] != image_id
            or receipt['access'] != 'private'):
        return 1, 'failed: deployment receipt differs from the selected tool, place, source or image'
    uuid = receipt['uuid']
    server = str(place['infrastructure']['server_id'])
    origin = re.fullmatch(r'https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.[a-z0-9-]+\.ts\.net', receipt['origin'])
    if (not origin or not re.fullmatch(r'[a-z0-9]{1,64}', uuid)
            or not re.fullmatch(r'[1-9][0-9]*', server) or not re.fullmatch(r'sha256:[a-f0-9]{64}', image_id)
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', name)):
        return 2, 'could not check: invalid private deployment identity'
    db_uuid = ''
    if 'settings_binding' in receipt:
        db_uuid = receipt.get('database_uuid')
        if not isinstance(db_uuid,str) or not re.fullmatch('[A-Za-z0-9-]{1,64}',db_uuid):
            return 2, 'could not check: missing database credential mount identity'
    legacy = receipt.get('legacy_runtime_root','')
    if legacy and (db_uuid or not re.fullmatch(r'/opt/[a-z0-9][a-z0-9-]{0,80}',legacy)):
        return 2, 'could not check: invalid legacy runtime directory'
    overlay = ('/root/.ai-host-kit-'+uuid+'-updates/launchers/'+commit if receipt.get('version_launcher') is True else '')
    address = migrate.pg.tailnet_address(place['infrastructure']['tailnet_ipv4'])
    image_tag = 'ai-host-kit/' + name + ':' + commit
    port = str(tool['processes']['web']['port'])
    command = shlex.join(['sh', '-c', REMOTE, 'runtime-check', server, uuid,
                          image_tag, image_id, origin[1], port, db_uuid, legacy, overlay])
    reply = bounded(['tailscale', 'ssh', 'root@' + address, command], 128, 40, env=migrate.pg.tailscale_env())
    if reply == b'mismatch\n':
        return 1, 'failed: server, image, web or worker configuration differs from the selected deployment'
    if reply != b'matched\n':
        return 2, 'could not check: unexpected runtime inspection reply'
    return 0, ('passed: web and worker are running the selected image, with the expected role commands, '
               'read-only launcher mounts, container port bindings and private routing labels')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--image-id', required=True)
    parser.add_argument('--place', type=Path, default=Path('hosting/place-record.json'))
    parser.add_argument('--deployment', type=Path, required=True)
    try:
        code, message = inspect(parser.parse_args())
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, OSError, tarfile.TarError,
            subprocess.SubprocessError, Unavailable):
        code, message = 2, 'could not check: source, place, deployment receipt or remote inspection unavailable'
    print(message)
    return code


if __name__ == '__main__':
    sys.exit(main())
