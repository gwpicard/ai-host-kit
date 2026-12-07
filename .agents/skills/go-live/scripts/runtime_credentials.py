"""Plan, stage or check the private database credentials for a web and worker deployment."""
import argparse
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tarfile

sys.dont_write_bytecode = True
import runtime_plan
from runtime_plan import migrate

pg = migrate.pg


def database_roles(tool, config, target):
    declarations = {row['name']: row for row in config}
    roles = {'web':['DATABASE_URL'], 'worker':['DATABASE_URL']}
    if target['auth']:
        pg.require(tool['postgres'].get('sign_in'), 'Only the declared sign-in role may receive a web credential.')
        roles['web'].append('AUTH_DATABASE_URL')
    for name in roles['web']:
        pg.require(declarations.get(name) == dict(name=name, kind='secret', source='host'),
                   'The handover must declare the database credentials as host-provided runtime secrets.')
    return roles


def select(args):
    tool, config, place, target, _ = runtime_plan.verified_target(args)
    roles = database_roles(tool, config, target)
    packet = dict(migration=target, roles=roles)
    binding = dict(tool=tool['tool']['name'], place=place['place']['name'], server=target['server'],
                   commit=target['commit'], image=target['image'], database_uuid=target['uuid'], roles=roles,
                   directories={role:'/root/.ai-host-kit-'+target['uuid']+'-runtime-db/'+role for role in roles},
                   target_sha256=pg.fingerprint(packet))
    path = args.place.with_name(target['database_target']['name']+'-role-credentials.json')
    return place, packet, binding, path


def effect(place, packet, binding, observed, resume):
    summary = (f"{'Resume staging' if resume else 'Stage'} the database credentials for {binding['tool']} on "
               f"{binding['place']} (Hetzner server {binding['server']}, database {binding['database_uuid']}). "
               f"Use the verified image {binding['image'][7:19]} from commit {binding['commit'][:12]}. "
               f"Create protected settings for web ({', '.join(binding['roles']['web'])}) and worker (DATABASE_URL) "
               "in separate root-owned directories on the selected server. Server and Docker administrators "
               "can read them. A later mount gives that role access to its database credential. "
               "The credential files persist on disk. Existing processes and network access stay as they are.")
    if resume:
        summary += f" The prior attempt has {len(observed['present'])} of four expected directories and files. Complete only missing entries."
    return dict(action='tool-resume-db-credentials' if resume else 'tool-stage-db-credentials',
                place_sha256=pg.fingerprint(place),
                plan_sha256=pg.fingerprint([binding, packet['attempt'], observed]), effect=summary)


def inspect(args):
    place, packet, binding, path = select(args)
    fresh = args.stage in ('plan', 'apply')
    receipt = None
    if fresh:
        pg.require(not os.path.lexists(path), 'A staging receipt exists. Check or reconcile it before any further write.')
    else:
        receipt = pg.host_fit.rv.read_json(path)
        pg.require(receipt.get('binding') == binding and receipt.get('state') in ('attempted', 'verified')
                   and isinstance(receipt.get('attempt'), str) and re.fullmatch('[0-9a-f]{32}', receipt['attempt']),
                   'Use the receipt from this source, image, database and place.')
    packet['attempt'] = receipt['attempt'] if receipt else None
    observed = migrate.remote('credentials-observe', place, packet)
    if fresh:
        pg.require(observed['state'] == 'absent', 'Inspect the existing server directory before staging.')
    if args.stage == 'resume':
        pg.require(receipt['state'] == 'attempted' and observed['state'] in ('absent','partial'),
                   'Resume requires an incomplete, matching attempt. Reconcile a completed write.')
    return place, packet, binding, path, receipt, observed


def main(repair_work=None):
    repair_work = [False] if repair_work is None else repair_work
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', nargs='?', default='plan', choices=['plan','apply','check','reconcile','resume'])
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--image-id', required=True)
    parser.add_argument('--place', type=Path, default=Path('hosting/place-record.json'))
    parser.add_argument('--database-receipt', type=Path)
    parser.add_argument('--secrets', type=Path)
    parser.add_argument('--approval', type=Path)
    parser.add_argument("--repair", action="store_true", help="use a stage command for reviewed repair")
    args = parser.parse_args()
    pg.gate.repair_stage(parser, args, warn=False)
    if (args.stage in ('apply','resume')) != bool(args.approval):
        parser.error('apply and resume each require a new --approval file')
    place, packet, binding, path, receipt, observed = inspect(args)
    if args.stage in ('check','reconcile'):
        if observed['state'] != 'verified':
            sys.exit('Database credential staging is '+observed['state']+'. Inspect the attempt before resuming.')
        if args.stage == 'reconcile' and receipt['state'] == 'attempted':
            with pg.place_lock(place):
                _, _, _, _, receipt, observed = inspect(args)
                pg.require(observed['state'] == 'verified', 'The staged credentials changed during verification.')
                pg.save(path, dict(receipt, state='verified'))
        print('Verified the protected database settings for web and worker on the selected server.')
        repair_work[0] = True
        return
    resume = args.stage == 'resume'
    reviewed = effect(place, packet, binding, observed, resume)
    pg.gate.effect_sha(reviewed)
    if args.stage == 'plan':
        print(reviewed['effect'])
        repair_work[0] = True
        return
    pg.gate.approve_effect(reviewed, args.approval)
    with pg.place_lock(place):
        place, packet, binding, path, receipt, observed = inspect(args)
        pg.gate.match_effect(effect(place, packet, binding, observed, resume), args.approval)
        if not resume:
            packet['attempt'] = secrets.token_hex(16)
            receipt = dict(state='attempted', attempt=packet['attempt'], binding=binding)
            pg.write_record(receipt, path, lambda _: None)
            repair_work[0] = True
        packet['expected'] = observed
        repair_work[0] = True
        result = migrate.remote('credentials-write', place, packet)
        pg.require(result == {'state':'verified','present':['web','web/settings','worker','worker/settings']},
                   'The server did not verify both credential files. Inspect the saved attempt.')
        pg.save(path, dict(receipt, state='verified'))
    print('Staged and verified the protected database settings for web and worker.')


def cli():
    repair_work = [False]
    try:
        main(repair_work)
    except (pg.Refused, pg.gate.GateRefused, migrate.build_image.BuildRefused) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError, tarfile.TarError, subprocess.SubprocessError):
        print('Could not complete the credential stage. Check the original receipt before any retry.', file=sys.stderr)
        sys.exit(1)
    finally:
        if repair_work[0]:
            pg.gate.repair_warning()


if __name__ == "__main__":
    cli()
