"""Bind a portable PostgreSQL starter's independently observed file row to two exact backup exports."""
import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from urllib.error import URLError

sys.dont_write_bytecode = True
import database_export as db
import file_backup as file
import restore_drill as drill
from file_backup import backups, pg, private_folder, record

UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
SHA = r'[0-9a-f]{64}'


def storage_scope(region, bucket):
    endpoint = 'https://' + region + '.your-objectstorage.com'
    pg.require(pg.gate.S3_ENDPOINTS.get(endpoint) == region, 'Select a supported S3 region.')
    return pg.fingerprint(['s3', endpoint, region, bucket])


def file_row(plan):
    source = plan['source']
    key = re.fullmatch('files/(' + UUID + ')', source['key'])
    pg.require(key, 'Select one portable starter file key.')
    return key[1], storage_scope(source['region'], source['bucket'])


def read_source_sql(place, resource, database, sql):
    probe = '''set -eu
test "$(curl -fsS --max-time 5 http://169.254.169.254/hetzner/v1/metadata/instance-id)" = "$1" || exit 1
exec docker exec "$2" psql -X -w -U postgres -d "$3" -qAt -v ON_ERROR_STOP=1 -c "$4"
'''
    infra = place['infrastructure']
    command = shlex.join(['sh', '-c', probe, 'source-row', str(infra['server_id']), resource, database, sql])
    result = subprocess.run(['tailscale', 'ssh', 'root@' + pg.tailnet_address(infra['tailnet_ipv4']), command],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=pg.tailscale_env())
    pg.require(result.returncode == 0, 'Could not read the verified source database.')
    return result.stdout


def observed_row(args, work):
    plan = record(work / 'plan.json')
    tool = pg.host_fit.handover(args.handover)
    file.require_local_region(tool, args.local_region)
    place, api, target = pg.load_target(args, tool)
    pg.require(plan['tool'] == tool['tool']['name'] and plan['place'] == place['place']['name']
               and plan['handover_sha256'] == pg.fingerprint(tool) and plan['place_sha256'] == pg.fingerprint(place),
               'The file capture plan must belong to this handover and place.')
    receipt = pg.host_fit.rv.read_json(args.database_receipt)
    pg.require(receipt.get('state') == 'verified', 'Select a verified database receipt.')
    pg.verify(place, api, target, receipt)
    resource = pg.identity(receipt['uuid'])
    row_id, scope = file_row(plan)
    # Fetch only one digest and the row's owner ID. The row text and application
    # credentials stay on the source server.
    sql = ("BEGIN READ ONLY; SET LOCAL statement_timeout = '2s'; SELECT "
           "encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') || '|' || owner_id::text "
           f"FROM public.files AS t WHERE id = '{row_id}'::uuid AND storage_scope = '{scope}'; COMMIT;")
    output = read_source_sql(place, resource, target['postgres_db'], sql)
    row = re.fullmatch('(' + SHA + r')\|(' + UUID + ')', output.decode('ascii').strip())
    pg.require(row, 'The verified source database did not return one matching file row.')
    infra = place['infrastructure']
    observation = dict(tool=plan['tool'], place=plan['place'], file_plan_sha256=pg.fingerprint(plan), database_uuid=resource,
                row_id=row_id, row_sha256=row[1], owner_id=row[2], storage_scope=scope, local_region=args.local_region,
                observed_at=datetime.now(timezone.utc).isoformat())
    if args.deployment_receipt:
        deployment = pg.host_fit.rv.read_json(args.deployment_receipt)
        pg.require(deployment['state'] == 'verified' and deployment['service'] == plan['tool']
                   and deployment['place'] == plan['place'] and deployment['access'] == 'private'
                   and re.fullmatch('sha256:[0-9a-f]{64}', deployment['image_id'])
                   and ('database_uuid' not in deployment or deployment['database_uuid'] == resource),
                   'Use the private deployment receipt for this service, place and database.')
        script = Path(__file__).with_name('restore_source_node.py').read_text()
        cmd = shlex.join(['python3', '-c', script, str(infra['server_id']), resource,
                          pg.identity(deployment['uuid']), deployment['image_id'], target['postgres_db']])
        peer = subprocess.run(['tailscale','ssh','root@' + pg.tailnet_address(infra['tailnet_ipv4']),cmd],
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=60, env=pg.tailscale_env())
        pg.require(peer.returncode == 0 and peer.stdout.strip() == b'verified',
                   'Both running roles must be observed as application clients of this exact database.')
        observation['legacy_deployment_sha256'] = pg.fingerprint(deployment)
    return observation


def verified_inputs(work, local_region):
    plan, backup, exported = (record(work / path) for path in ('plan.json', 'backup.json', 'file-restore-receipt.json'))
    selected, database, source = (record(work / path) for path in (db.PLAN, db.RECEIPT, 'source-row.json'))
    pg.require(all(plan[k] == selected[k] for k in ('tool','place','handover_sha256','place_sha256','bucket','region'))
               and plan['storage'] == selected['storage_uuid'] and selected['version'] and backup['version']
               and selected['local_region'] == local_region == exported.get('local_region') == source['local_region']
               and selected['residency'] in ('any', local_region)
               and plan.get('capture_region') in (('eu', 'uk', 'other') if selected['residency'] == 'any' else (local_region,))
               and selected['destination'] == str(work / db.DUMP)
               and exported.get('destination_sha256') == pg.fingerprint(str(work / 'object.bin')),
               'The exports must share a handover, place, storage destination and allowed local location.')
    row_id, scope = file_row(plan)
    pg.require(source['tool'] == plan['tool'] and source['place'] == plan['place']
               and source['file_plan_sha256'] == pg.fingerprint(plan) == backup['binding']
               and source['row_id'] == row_id and source['storage_scope'] == scope
               and re.fullmatch(SHA, source['row_sha256']) and re.fullmatch(UUID, source['owner_id'])
               and source['database_uuid'] == selected['database_uuid']
               and database['selection_sha256'] == pg.fingerprint(selected) and database['bytes'] == selected['size']
               and backup['backup_key'] == file.backup_key(plan) and exported['backup'] == pg.fingerprint(backup)
               and exported['sha256'] == backup['sha256'],
               'The original row, database version or file version differs from its export receipts.')
    started, finished = (backups.timestamp(selected[field]) for field in ('started_at', 'finished_at'))
    modified = parsedate_to_datetime(plan['source']['modified'])
    observed = backups.timestamp(backup['source_read_at'])
    pg.require(modified <= started <= finished and modified <= observed and backups.timestamp(source['observed_at']) <= datetime.now(timezone.utc),
               'The selected file revision must predate the database backup and its recorded source observation.')
    pg.require(db.existing_digest(work / db.DUMP, selected['size']) == database['dump_sha256']
               and drill.digest(drill.read_private(work / 'object.bin', file.LIMIT, minimum=0)) == backup['sha256'],
               'Local database or file bytes differ from their checked exports.')
    manifest = dict(tool=plan['tool'], place=plan['place'], row_table='public.files', row_key='id', row_id=row_id,
                    row_sha256=source['row_sha256'], object_key=plan['source']['key'], file_sha256=backup['sha256'],
                    dump_sha256=database['dump_sha256'])
    return dict(manifest=manifest, source=source, database_plan=selected, database_export=pg.fingerprint(database),
                file_export=pg.fingerprint(exported))


def prepare(work, local_region):
    return verified_inputs(work, local_region)['manifest']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--local-region', required=True, choices=('eu', 'uk', 'other'))
    common.add_argument('--work', required=True, type=Path)
    sub = parser.add_subparsers(dest='stage', required=True)
    observe = sub.add_parser('observe-row', parents=[common])
    for name in ('handover', 'place', 'database-receipt'):
        observe.add_argument('--' + name, required=True, type=Path)
    observe.add_argument('--secrets', type=Path)
    observe.add_argument('--deployment-receipt', type=Path)
    sub.add_parser('prepare', parents=[common])
    args = parser.parse_args()
    work = private_folder(args.work)
    if args.stage == 'observe-row':
        file.store(observed_row(args, work), work / 'source-row.json')
        print('Saved the independently observed file-row digest, owner and storage scope privately.')
        return
    manifest = prepare(work, args.local_region)
    path = work / 'restore.json'
    if os.path.lexists(path):
        pg.require(record(path) == manifest, 'An existing restore manifest selects different evidence.')
    else:
        file.store(manifest, path)
    print('Matched the original row and both exported versions. Run the scratch restore to verify their contents together.')


if __name__ == '__main__':
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused, drill.Refused) as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, URLError, subprocess.SubprocessError):
        sys.exit('Could not bind the selected row to the two backup exports. Values are withheld.')
