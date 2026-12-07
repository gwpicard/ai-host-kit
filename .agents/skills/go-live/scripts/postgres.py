"""Plan, create or check one private PostgreSQL database on a recorded Coolify place."""
import argparse
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from urllib.error import HTTPError

sys.dont_write_bytecode = True
from readiness import host_fit, local_state
import approval_gate as gate

sys.path.insert(0, str(host_fit.RECIPES / 'coolify-hetzner/scripts'))
from api import API, hidden_value
from node import bootstrap, tailscale_env
from place import PINS, Refused, fingerprint, place_lock, require, tailnet_address, write_record
from setup import save


IMAGE = 'postgres:17.12-alpine3.23'
PROBE = r"""
set -eu
test "$(curl -fsS --max-time 5 http://169.254.169.254/hetzner/v1/metadata/instance-id)" = "$1" || exit 40
docker inspect --type container "$2" >/dev/null 2>&1 || exit 1
test "$(docker inspect --type container --format '{{len .HostConfig.PortBindings}}' "$2")" = 0 || exit 41
test "$(docker inspect --format '{{.HostConfig.PublishAllPorts}}' "$2")" = false || exit 41
network=$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$2") || exit 41
case "$network" in ''|host|none|container:*) exit 41 ;; esac
test "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Type}}:{{.RW}}{{end}}{{end}}' "$2")" = volume:true || exit 42
test "$(docker inspect --format '{{.State.Health.Status}}' "$2")" = healthy
docker exec "$2" psql -X -w -U postgres -d "$3" -Atc 'SHOW server_version_num'
"""


def identity(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9-]{1,64}', value),
            'Coolify returned an invalid resource identity.')
    return value


def current_place(path):
    place = host_fit.read('place-record', path)
    require(place.get('phase') == 'place' and host_fit.existing_host(place) == 'coolify-hetzner'
            and local_state(path) == 'apply recorded locally; current provider state unverified',
            'Select a current Coolify place with its matching setup journal.')
    journal = host_fit.rv.read_json(path.with_name('place-progress.json'))
    require(journal.get('record') == place, 'The place record differs from its setup journal.')
    return place, journal


def load_target(args, tool=None):
    if tool is None:
        tool = host_fit.handover(args.handover)
    pg = tool.get('postgres')
    require(pg and pg['min_major'] <= 17 and not pg['extensions'],
            'This recipe provisions PostgreSQL 17 with no additional extensions.')
    place, journal = current_place(args.place)
    bootstrap(place)
    gate.configure_secrets(args.secrets, place['place']['name'])
    api = API(place, '', hidden_value(gate, 'Coolify scoped token'))
    require(api.coolify_version() == PINS['coolify'], 'The running Coolify version differs from the recipe pin.')
    def read(route):
        return api.request('GET', api.coolify_url(route), api.coolify_token)
    server = identity(journal['server_uuid'])
    dest = identity(journal['destination_uuid'])
    project = identity(place['infrastructure']['plumbing']['project_uuid'])
    node = read('servers/' + server)
    require(node.get('uuid') == server and node.get('name') == 'localhost' and node.get('ip') in
            ('localhost', '127.0.0.1', 'host.docker.internal'), 'Select the recorded local Coolify server.')
    require(any(d.get('uuid') == dest for d in read('servers/' + server + '/destinations')),
            'The recorded Docker destination does not belong to this server.')
    row = read('projects/' + project)
    envs = [e for e in row['environments'] if e.get('name') == 'production']
    require(row.get('uuid') == project and len(envs) == 1, 'Expected one production environment in the recorded project.')
    name = tool['tool']['name']
    # Postgres identifiers are limited to 63 bytes. Keep long tool names distinct.
    dbname = name.replace('-', '_')
    if dbname in ('postgres', 'template0', 'template1') or dbname.startswith('pg_'):
        dbname = 'tool_' + dbname
    if len(dbname) > 63:
        dbname = dbname[:50] + '_' + fingerprint(name)[:12]
    resource = name if len(name) <= 54 else name[:41].rstrip('-') + '-' + fingerprint(name)[:12]
    body = dict(name=resource+'-postgres', image=IMAGE, postgres_db=dbname, is_public=False,
                instant_deploy=True, server_uuid=server, destination_uuid=dest, project_uuid=project,
                environment_uuid=identity(envs[0]['uuid']))
    return place, api, body


def inventory(api, body):
    path = 'projects/' + body['project_uuid'] + '/' + body['environment_uuid']
    env = api.request('GET', api.coolify_url(path), api.coolify_token)
    rows = env.get('postgresqls')
    require(env.get('uuid') == body['environment_uuid'] and isinstance(rows, list) and all(
        isinstance(r, dict) and isinstance(r.get('name'), str) and r.get('uuid') for r in rows),
        'Could not verify the PostgreSQL inventory of the selected environment.')
    return [identity(r['uuid']) for r in rows if r['name'] == body['name']]


def effect(place, body):
    summary = (f"Create and start {body['name']} ({body['image']}) in the production environment of "
               f"Coolify project {body['project_uuid']} on {place['place']['name']}, "
               f"Hetzner server {place['infrastructure']['server_id']}. "
               f"Coolify generates the administrator password and stores database {body['postgres_db']} "
               "in a persistent Docker volume. Containers on the Docker network can connect with credentials. "
               "The database publishes no host port. Server and Coolify administrators can access the data. "
               "The volume uses disk until it is removed.")
    return dict(action='tool-create-postgres', place_sha256=fingerprint(place), plan_sha256=fingerprint(body),
                effect=summary)


def verify(place, api, body, receipt):
    uuid = identity(receipt.get('uuid'))
    require(receipt.get('target') == body and inventory(api, body) == [uuid],
            'The receipt does not identify this database in the selected environment.')
    row = api.request('GET', api.coolify_url('databases/' + uuid), api.coolify_token)
    require(row.get('uuid') == uuid and row.get('name') == body['name'] and row.get('is_public') is False
            and row.get('public_port') is None and row.get('postgres_db') == body['postgres_db']
            and row.get('image') == IMAGE, 'Database identity, image or access differs from the plan.')
    infra = place['infrastructure']
    command = shlex.join(['sh', '-c', PROBE, 'postgres', str(infra['server_id']), uuid, body['postgres_db']])
    until = time.monotonic() + 150
    while True:
        response = subprocess.run(['tailscale', 'ssh', 'root@'+tailnet_address(infra['tailnet_ipv4']), command],
                                  capture_output=True, timeout=25, env=tailscale_env(), stdin=subprocess.DEVNULL)
        version = response.stdout.strip()
        if response.returncode == 0:
            require(re.fullmatch(rb'17[0-9]{4}', version), 'The database returned an unexpected PostgreSQL version.')
            return dict(server_version_num=int(version), health='healthy', published_ports=0, data_storage='Docker volume')
        require(response.returncode not in (40, 41, 42), 'The server, container port bindings or data mount differs.')
        require(time.monotonic() < until, 'The database is not ready. Use check with the existing receipt.')
        time.sleep(3)


def parent_metadata(parent):
    """Validate receipt provenance; this metadata grants no execution authority."""
    if parent is None:
        return {}
    require(isinstance(parent, dict) and set(parent) == {'operation_id', 'operation_sha256'}
            and isinstance(parent['operation_id'], str)
            and re.fullmatch('[0-9a-f]{32}', parent['operation_id'])
            and isinstance(parent['operation_sha256'], str)
            and re.fullmatch('[0-9a-f]{64}', parent['operation_sha256']),
            'The native operation receipt provenance is malformed.')
    return dict(parent)


def create(api, body, receipt_path, *, parent=None, repair_work=None):
    provenance = parent_metadata(parent)
    require(not inventory(api, body), 'A database with this name exists. Inspect it before another create.')
    receipt = dict(state='attempted', target=body, **provenance)
    write_record(receipt, receipt_path, lambda _: None)
    if repair_work is not None:
        repair_work[0] = True
    # A timeout can follow a successful POST. The exclusive attempt stays on disk.
    receipt['uuid'] = identity(api.coolify_write('POST', 'databases/postgresql', body))
    receipt['state'] = 'created'
    save(receipt_path, receipt)
    return receipt


def main(repair_work=None):
    repair_work = [False] if repair_work is None else repair_work
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['plan','create','check'])
    parser.add_argument('--handover', type=Path, default=Path('hosting/handover.json'))
    parser.add_argument('--place', type=Path, default=Path('hosting/place-record.json'))
    parser.add_argument('--secrets', type=Path)
    parser.add_argument('--approval', type=Path)
    parser.add_argument('--receipt', type=Path, help='Read an existing receipt with check.')
    parser.add_argument("--repair", action="store_true", help="use a stage command for reviewed repair")
    args = parser.parse_args()
    gate.repair_stage(parser, args, warn=False)
    if (args.stage == 'create') != bool(args.approval) or (args.receipt and args.stage != 'check'):
        parser.error('create requires --approval; only check accepts --receipt')
    place, api, body = load_target(args)
    receipt_path = args.receipt or args.place.with_name(body['name']+'.json')
    if args.stage == 'check':
        receipt = host_fit.rv.read_json(receipt_path)
        verify(place, api, body, receipt)
        repair_work[0] = True
    else:
        require(not os.path.lexists(receipt_path), 'A database attempt is recorded. Inspect it before any retry.')
        require(not inventory(api, body), 'A database with this name exists. Inspect it before another create.')
        review = effect(place, body)
        gate.effect_sha(review)
        if args.stage == 'plan':
            print(review['effect'])
            print('Receipt:', receipt_path)
            repair_work[0] = True
            return
        gate.approve_effect(review, args.approval)
        with place_lock(place):
            current, api, body = load_target(args)
            gate.match_effect(effect(current, body), args.approval)
            receipt = create(api, body, receipt_path, repair_work=repair_work)
            receipt['verification'] = verify(current, api, body, receipt)
            receipt['state'] = 'verified'
            save(receipt_path, receipt)
    print('Verified PostgreSQL 17, a healthy container, a writable data volume and zero published ports.')


def cli():
    repair_work = [False]
    try:
        main(repair_work)
    except (Refused, gate.GateRefused) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except HTTPError as exc:
        print(f'Coolify returned HTTP {exc.code}. Inspect any recorded attempt before retrying.', file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        print('Could not complete the database stage. Check the records and private connection before any retry.', file=sys.stderr)
        sys.exit(1)
    finally:
        if repair_work[0]:
            gate.repair_warning()


if __name__ == "__main__":
    cli()
