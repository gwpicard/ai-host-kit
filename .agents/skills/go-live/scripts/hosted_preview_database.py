"""Reserve a stopped private PostgreSQL resource for one GitHub pull request revision in Coolify."""

import argparse
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from urllib.error import URLError

sys.dont_write_bytecode = True
import postgres as pg
from pull_request import pull_state
from remote_claim import claim_marker


def read(api, route):
    return api.request('GET', api.coolify_url(route), api.coolify_token)


def committed_handover(repo, commit):
    """Read only the regular handover blob from the reviewed commit."""
    git = ['git', '-C', str(repo)]

    def output(*args):
        return subprocess.check_output(git + list(args), stderr=subprocess.DEVNULL, timeout=15).strip()

    pg.require(
        output('rev-parse', '--verify', commit + '^{commit}').decode('ascii') == commit,
        'The reviewed pull request revision must exist in the local repository.',
    )
    entry = output('ls-tree', commit, '--', 'hosting/handover.json')
    regular = re.fullmatch(rb'100(?:644|755) blob ([a-f0-9]{40})\thosting/handover\.json', entry)
    pg.require(regular, 'The reviewed commit needs a regular hosting/handover.json file.')
    blob = regular[1].decode('ascii')
    pg.require(
        int(output('cat-file', '-s', blob)) <= 1024 * 1024,
        'The preview reservation accepts a handover of up to 1 MiB.',
    )
    with tempfile.NamedTemporaryFile() as document:
        subprocess.run(
            git + ['cat-file', 'blob', blob],
            stdout=document,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=15,
        )
        return pg.host_fit.handover(Path(document.name))


def select(args, *, open_head):
    pg.require(re.fullmatch(r'[0-9a-f]{40}', args.commit), 'Choose the full pull request revision.')
    repo, pull = pull_state(args.repo, args.pull_request)
    if open_head:
        pg.require(
            pull['state'] == 'OPEN' and pull['headRefOid'] == args.commit,
            'The pull request must still be open at the selected revision.',
        )
    tool = committed_handover(args.repo, args.commit)
    pg.require(not tool.get('outside_services'), 'Previews are off for Supabase projects.')
    previews = tool.get('previews', {})
    pg.require(
        previews.get('wanted') is True and previews.get('data') == 'separate-database',
        'The committed handover must request previews with a separate database.',
    )
    place, api, live = pg.load_target(args, tool)
    live_receipt = pg.host_fit.rv.read_json(args.live_database)
    pg.require(live_receipt.get('state') == 'verified', 'Select the verified live database for this tool.')
    pg.verify(place, api, live, live_receipt)
    live_place = place
    target = live
    destination_record = args.place
    pg.require(
        args.preview_place is not None or args.preview_secrets is None,
        'A separate preview credential file needs an explicit preview place.',
    )
    if args.preview_place is not None:
        destination_record = args.preview_place
        destination_args = SimpleNamespace(place=destination_record, secrets=args.preview_secrets)
        place, api, target = pg.load_target(destination_args, tool)
        pg.require(
            place['infrastructure']['server_id'] != live_place['infrastructure']['server_id']
            and place['infrastructure']['tailnet_ipv4'] != live_place['infrastructure']['tailnet_ipv4'],
            'The separate preview place must identify a different server and tailnet address.',
        )
    env_uuid = pg.identity(args.preview_environment)
    pg.require(
        env_uuid != target['environment_uuid'], 'Choose a preview environment separate from production.'
    )
    env = read(api, 'projects/' + target['project_uuid'] + '/' + env_uuid)
    pg.require(
        env.get('uuid') == env_uuid
        and isinstance(env.get('name'), str)
        and env['name']
        and env['name'].casefold() != 'production'
        and type(env.get('id')) is int,
        'Coolify did not identify a separate preview environment in the selected project.',
    )
    identity = dict(repository=repo, pull=pull['number'], pull_id=pull['id'], commit=args.commit)
    resource = 'preview-pr-' + str(pull['number']) + '-' + pg.fingerprint(identity)[:20]
    body = dict(
        target,
        environment_uuid=env_uuid,
        name=resource,
        postgres_db=resource.replace('-', '_'),
        instant_deploy=False,
        is_public=False,
    )
    pg.require(
        body['name'] != live['name'] and body['postgres_db'] != live['postgres_db'],
        'The preview must have its own resource and database name.',
    )
    binding = dict(
        **identity,
        tool=tool['tool']['name'],
        place=place['place']['name'],
        place_sha256=pg.fingerprint(place),
        live_place=live_place['place']['name'],
        live_place_sha256=pg.fingerprint(live_place),
        live_server=live_place['infrastructure']['server_id'],
        preview_server=place['infrastructure']['server_id'],
        live_uuid=pg.identity(live_receipt.get('uuid')),
        live_environment=live['environment_uuid'],
        preview_environment_id=env['id'],
        body=body,
    )
    return place, api, binding, destination_record.with_name(resource)


def planned(path, binding, *, create):
    if create and not os.path.lexists(path):
        pg.write_record(dict(binding=binding, nonce=secrets.token_hex(16)), path, lambda _: None)
    value = pg.host_fit.rv.read_json(path)
    pg.require(
        value.get('binding') == binding and re.fullmatch(r'[0-9a-f]{32}', value.get('nonce', '')),
        'The saved preview plan differs from the selected revision, database or environment.',
    )
    return value


def body_for(plan):
    return dict(plan['binding']['body'], description='Host Kit preview reservation ' + pg.fingerprint(plan))


def database_label(binding):
    # The generated name contains one displayable prefix and one non-secret Git-derived identifier.
    # Keep both visible without treating a long generated label as a credential in the approval text.
    suffix = binding['body']['name'].rsplit('-', 1)[1]
    return f"The database name starts with preview_pr_{binding['pull']}_ and ends with {suffix}."


def review(plan):
    binding = plan['binding']
    body = body_for(plan)
    return dict(
        action='tool-reserve-preview-database',
        place_sha256=binding['place_sha256'],
        plan_sha256=pg.fingerprint(plan),
        effect=f"Reserve a stopped private PostgreSQL resource for {binding['repository']} "
        f"pull request {binding['pull']} at {binding['commit'][:12]} on {binding['place']}. "
        f"Use Coolify environment {body['environment_uuid']}. {database_label(binding)} "
        f"The preview server is {binding['preview_server']}. The recorded live database {binding['live_uuid']} "
        f"on {binding['live_place']} (server {binding['live_server']}) stays separate. Coolify generates its "
        "administrator password. Coolify and server administrators can manage the reservation. "
        "Record a one-use marker on the server. No containers start, live data is not copied, "
        "and nobody receives a preview address. The resource remains in Coolify until removed.",
    )


def marker(place, plan, stage):
    binding = plan['binding']
    slot = 'db-' + pg.fingerprint([binding['repository'], binding['pull_id'], binding['commit']])[:56]
    claim_marker(place, slot, pg.fingerprint(plan), stage, purpose='preview')


def stopped_on_server(place, uuid):
    infra = place['infrastructure']
    command = shlex.join(
        [
            'sh',
            '-ec',
            'test "$(curl --noproxy "*" -fsS --max-time 5 http://169.254.169.254/hetzner/v1/metadata/instance-id)" = "$1"\n'
            'docker ps -aq --no-trunc --filter "name=^/${2}$"',
            'preview',
            str(infra['server_id']),
            pg.identity(uuid),
        ]
    )
    result = subprocess.run(
        ['tailscale', 'ssh', 'root@' + pg.tailnet_address(infra['tailnet_ipv4']), command],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=20,
        env=pg.tailscale_env(),
    )
    pg.require(
        result.returncode == 0 and not result.stdout.strip(),
        'The preview container exists or its absence could not be verified on the selected server.',
    )


def resource(place, api, plan, receipt):
    binding = plan['binding']
    body = body_for(plan)
    marker(place, plan, 'observe')
    uuids = pg.inventory(api, body)
    pg.require(
        len(uuids) == 1 and uuids[0] != binding['live_uuid'] and receipt.get('uuid', uuids[0]) == uuids[0],
        'The preview resource is absent, ambiguous or shares the live database identity.',
    )
    uuid = uuids[0]
    row = read(api, 'databases/' + uuid)
    destination = row.get('destination') or {}
    pg.require(
        row.get('uuid') == uuid
        and all(row.get(k) == body[k] for k in ('name', 'description', 'image', 'postgres_db'))
        and destination.get('uuid') == body['destination_uuid']
        and (destination.get('server') or {}).get('uuid') == body['server_uuid']
        and row.get('environment_id') == binding['preview_environment_id']
        and row.get('is_public') is False
        and 'public_port' in row
        and row['public_port'] is None
        and not row.get('ports_mappings'),
        'The preview resource differs from the reviewed private database.',
    )
    return uuid, row


def inspect(place, api, plan, receipt):
    uuid, row = resource(place, api, plan, receipt)
    pg.require(str(row.get('status', '')).split(':')[0] in ('stopped', 'exited'), 'The preview database must be stopped.')
    stopped_on_server(place, uuid)
    return uuid


def execute(args):
    create = args.stage == 'reserve'
    place, api, binding, base = select(args, open_head=args.stage != 'check')
    path, receipt_path = base.with_suffix('.plan.json'), base.with_suffix('.reservation.json')
    plan = planned(path, binding, create=args.stage == 'plan')
    if args.stage in ('plan', 'reserve'):
        pg.require(
            not os.path.lexists(receipt_path) and not pg.inventory(api, body_for(plan)),
            'A preview resource or attempt already exists. Inspect it with check.',
        )
        effect = review(plan)
        pg.gate.effect_sha(effect)
        if not create:
            print(effect['effect'])
            return
        pg.gate.approve_effect(effect, args.approval)
    with pg.place_lock(place):
        place, api, current, current_base = select(args, open_head=create)
        pg.require(
            current_base == base and planned(path, current, create=False) == plan,
            'The selected preview changed after review.',
        )
        if create:
            pg.gate.match_effect(review(plan), args.approval)
            pg.require(not pg.inventory(api, body_for(plan)), 'A preview already occupies the reviewed name.')
            receipt = dict(plan_sha256=pg.fingerprint(plan), state='attempted')
            repo, pull = pull_state(args.repo, binding['pull'])
            pg.require(
                repo == binding['repository']
                and pull['id'] == binding['pull_id']
                and pull['state'] == 'OPEN'
                and pull['headRefOid'] == binding['commit'],
                'The pull request changed before submission.',
            )
            pg.write_record(receipt, receipt_path, lambda _: None)
            marker(place, plan, 'spend')
            uuid = pg.identity(api.coolify_write('POST', 'databases/postgresql', body_for(plan)))
            pg.require(
                uuid != binding['live_uuid'],
                'Coolify returned the live database identity. Inspect the attempt.',
            )
            receipt.update(uuid=uuid, state='submitted')
            pg.save(receipt_path, receipt)
        else:
            receipt = pg.host_fit.rv.read_json(receipt_path)
        pg.require(
            receipt.get('plan_sha256') == pg.fingerprint(plan)
            and receipt.get('state') in ('attempted', 'submitted', 'reserved'),
            'Select the original reservation attempt.',
        )
        uuid = inspect(place, api, plan, receipt)
        if receipt.get('state') != 'reserved':
            pg.save(receipt_path, dict(receipt, state='reserved', uuid=uuid))
    print('Verified a separate, stopped preview database. The application has no preview address.')


def arguments(parser):
    for field in ('repo', 'place', 'live-database'):
        parser.add_argument('--' + field, required=True, type=Path)
    parser.add_argument('--pull-request', required=True, type=int)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--preview-environment', required=True)
    parser.add_argument('--secrets', type=Path)
    parser.add_argument('--preview-place', type=Path)
    parser.add_argument('--preview-secrets', type=Path)
    parser.add_argument('--approval', type=Path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('plan', 'reserve', 'check'))
    arguments(parser)
    args = parser.parse_args()
    if (args.stage == 'reserve') != bool(args.approval):
        parser.error('Only reserve takes and requires a fresh approval path.')
    try:
        execute(args)
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except (KeyError, AttributeError, OSError, TypeError, ValueError, URLError, subprocess.SubprocessError):
        sys.exit(
            'Could not verify the preview reservation. Keep the saved plan and attempt. Inspect before retrying.'
        )
