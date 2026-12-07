"""Plan, run or check the first migration of a Build Kit PostgreSQL tool."""
import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
from urllib.error import HTTPError

sys.dont_write_bytecode = True
import build_image
import postgres as pg


def committed_inputs(repo, commit):
    with tempfile.TemporaryFile() as archive:
        _, _, context = build_image.prepare_source(repo, commit, archive)
        with tarfile.open(fileobj=archive, mode='r:') as tree:
            handover = json.load(tree.extractfile('hosting/handover.json'))
            hashes = {}
            for entry in tree:
                path = PurePosixPath(entry.name)
                if path.parent != PurePosixPath('db/migrations') or path.suffix != '.sql':
                    continue
                pg.require(entry.isfile() and re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*\.sql', path.name),
                           'Use regular SQL migration files in db/migrations.')
                hashes[path.name] = hashlib.sha256(tree.extractfile(entry).read()).hexdigest()
    roles = handover['postgres']['roles']
    pg.require(set(roles) in ({'migrate','app'}, {'migrate','app','auth'})
               and handover['processes']['migrate']['command'] == 'migrate' and hashes
               and any(c['name'] == 'MIGRATION_DATABASE_URL' and c['kind'] == 'secret' and c['source'] == 'host'
                       for c in handover['config']),
               'This stage needs the PostgreSQL template roles, migrate entry point, migration URL and SQL ledger.')
    sign_in = handover['postgres'].get('sign_in')
    pg.require(not sign_in or ('auth' in roles and sign_in['owner'] == 'tool_owner'
               and sign_in['runtime_role'] == 'tool_auth' and sign_in['migration'] in
               {'db/migrations/'+name for name in hashes}),
               'The sign-in database must use the declared template roles and a committed sign-in migration.')
    jobs = handover.get('jobs')
    pg.require(not jobs or jobs['library'] == 'pg-boss', 'This stage checks pg-boss job queues.')
    return handover, dict(commit=commit, context=context, hashes=hashes, auth='auth' in roles,
                          schedules=sorted(s['name'] for s in jobs['schedules']) if jobs else None)


def select(args):
    return select_target(args, *committed_inputs(args.repo, args.commit))


def select_target(args, tool, source):
    target = source.copy()
    pg.require(re.fullmatch(r'sha256:[0-9a-f]{64}', args.image_id), 'Supply the full verified Docker image ID.')
    place, api, body = pg.load_target(args, tool)
    database_receipt = args.database_receipt or args.place.with_name(body['name']+'.json')
    receipt = pg.host_fit.rv.read_json(database_receipt)
    pg.verify(place, api, body, receipt)
    target.update(server=str(place['infrastructure']['server_id']), database=body['postgres_db'],
                  uuid=pg.identity(receipt['uuid']), image=args.image_id,
                  tag='ai-host-kit/'+tool['tool']['name']+':'+args.commit,
                  place_sha256=pg.fingerprint(place), database_target=body)
    target['attachment'] = remote('identify', place, target)
    return place, target, args.place.with_name(body['name']+'-first-migration.json')


def remote(stage, place, target):
    code = Path(__file__).with_name('migration_node.py').read_text()
    if 'preview_reservation_sha256' in target.get('migration', target):
        helper = Path(__file__).with_name('preview_migration_node.py').read_text()
        code = ("import json,sys,types\n"
                "module=types.ModuleType('migration_node');sys.modules[module.__name__]=module\n"
                "exec(" + repr(code) + ",module.__dict__)\n"
                "preview=types.ModuleType('preview_migration_node');exec(" + repr(helper) + ",preview.__dict__)\n"
                "try: print(json.dumps(preview.execute(sys.argv[1],json.load(sys.stdin))))\n"
                "except module.MigrationRefused as exc: sys.exit(exc.code)\n"
                "except Exception: sys.exit(1)\n")
    command = shlex.join(['python3', '-c', code, stage])
    address = pg.tailnet_address(place['infrastructure']['tailnet_ipv4'])
    reply = subprocess.run(['tailscale', 'ssh', 'root@'+address, command], input=json.dumps(target),
                           text=True, capture_output=True, timeout=360, env=pg.tailscale_env())
    if reply.returncode:
        reasons = {40:'The server, container, image or private credential check failed.',
                   41:'The database accepts an unsupported network authentication rule.',
                   42:'The database contains user objects or a requested role already exists.',
                   43:'This server already has a credential directory for the database.',
                   45:'Database roles, ownership or runtime grants differ from the plan.',
                   46:'Applied SQL checksums or declared queues differ from the plan.',
                   47:'The runtime credential directory, its contents or its recorded attempt differs.'}
        raise pg.Refused(reasons.get(reply.returncode, 'The remote migration did not finish.')
                         + ' Inspect the database and any receipt before retrying.')
    result = json.loads(reply.stdout)
    if stage in ('credentials-observe', 'credentials-write'):
        pg.require(isinstance(result, dict) and set(result) == {'state','present'}
                   and result['state'] in ('absent','partial','verified') and isinstance(result['present'], list)
                   and all(v in ('web','web/settings','worker','worker/settings') for v in result['present'])
                   and result['present'] == sorted(set(result['present'])),
                   'The host returned an unexpected role credential status.')
    elif stage == 'preview-clean':
        pg.require(result == {'cleaned': True}, 'The temporary preview migration resources remain unverified.')
    elif stage == 'identify':
        pg.require(isinstance(result, dict) and set(result) == {'container','network'} and all(
            isinstance(v, str) and re.fullmatch('[0-9a-f]{64}', v) for v in result.values()),
            'The server did not identify a database container and bridge network.')
    elif stage == 'plan':
        pg.require(result == {'empty': True}, 'The migration preflight was incomplete.')
    else:
        pg.require(isinstance(result, dict) and set(result) == {'migrations','roles','queues'}
                   and result['migrations'] == len(target['hashes']) and result['roles'] == 2 + int(target['auth'])
                   and type(result['queues']) is int and result['queues'] >= len(target['schedules'] or []),
                   'The database did not return the expected migration evidence.')
    return result


def review(place, target):
    summary = (f"Initialise empty PostgreSQL database {target['database']} on {place['place']['name']} "
               f"(Hetzner server {target['server']}, database {target['uuid']}). Create restricted migration, "
               f"application{', and sign-in' if target['auth'] else ''} accounts. Save their generated credentials "
               f"on this server for its administrators. Execute commit {target['commit'][:12]}, "
               f"image {target['image'][7:19]}, with the "
               f"migration account and database network access. The image can change database contents and "
               f"contact services on that network. Verify {len(target['hashes'])} committed SQL migrations and "
               "the declared queues. Recovery from a partial migration requires inspection.")
    return dict(action='tool-migrate-postgres', place_sha256=pg.fingerprint(place),
                plan_sha256=pg.fingerprint(target), effect=summary)


def main(repair_work=None):
    repair_work = [False] if repair_work is None else repair_work
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['plan','apply','check','reconcile'])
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
    if (args.stage == 'apply') != bool(args.approval):
        parser.error('apply requires a new --approval file')
    place, target, path = select(args)
    if args.stage in ('check', 'reconcile'):
        with pg.place_lock(place) if args.stage == 'reconcile' else nullcontext():
            receipt = pg.host_fit.rv.read_json(path)
            pg.require(receipt.get('target') == target and receipt.get('state') in ('attempted','verified'),
                       'Select the original migration receipt, source and image.')
            evidence = remote('check', place, target)
            repair_work[0] = True
            if args.stage == 'reconcile' and receipt['state'] == 'attempted':
                pg.save(path, dict(receipt, state='verified', verification=evidence))
    else:
        pg.require(not os.path.lexists(path), 'An attempt exists. Run check and inspect it before any retry.')
        remote('plan', place, target)
        effect = review(place, target)
        pg.gate.effect_sha(effect)
        if args.stage == 'plan':
            print(effect['effect'])
            print('Receipt:', path)
            repair_work[0] = True
            return
        pg.gate.approve_effect(effect, args.approval)
        with pg.place_lock(place):
            current, target, path = select(args)
            pg.gate.match_effect(review(current, target), args.approval)
            receipt = dict(state='attempted', target=target)
            pg.write_record(receipt, path, lambda _: None)
            repair_work[0] = True
            evidence = remote('apply', current, target)
            pg.save(path, dict(receipt, state='verified', verification=evidence))
    print(f"Verified {evidence['roles']} restricted roles, {evidence['migrations']} migration checksums "
          f"and {evidence['queues']} queues.")


def cli():
    repair_work = [False]
    try:
        main(repair_work)
    except (pg.Refused, pg.gate.GateRefused, build_image.BuildRefused) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except HTTPError as exc:
        print(f'Coolify returned HTTP {exc.code}. Inspect any recorded attempt before retrying.', file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError, OSError, tarfile.TarError, subprocess.SubprocessError):
        print('Could not complete the migration stage. Check the source, place, receipts and private connection.', file=sys.stderr)
        sys.exit(1)
    finally:
        if repair_work[0]:
            pg.gate.repair_warning()


if __name__ == "__main__":
    cli()
