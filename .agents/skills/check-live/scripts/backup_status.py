"""Read the PostgreSQL backup schedule and its latest transfer status in the recorded Coolify place."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys
import re
from xml.etree import ElementTree
import subprocess
from urllib.error import URLError

sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'go-live/scripts'))
import postgres as pg
import files


def timestamp(value):
    stamp = datetime.fromisoformat(value.replace('Z','+00:00'))
    pg.require(stamp.tzinfo is not None, 'The execution has an unreadable timestamp.')
    return stamp


def inspect(schedules, database, storage, max_hours, now):
    pg.require(isinstance(schedules,list) and all(isinstance(s,dict) for s in schedules),
               'Coolify returned an unreadable backup schedule list.')
    if not schedules:
        return 2,'No Coolify backup schedule exists for this database.'
    if storage is None:
        return 2,f'Coolify returned {len(schedules)} schedule(s). Select the intended Coolify storage UUID to verify the transfer.'
    pg.identity(storage)
    matches = [s for s in schedules if s.get('enabled') is True and s.get('save_s3') is True
               and s.get('dump_all') is False and s.get('databases_to_backup') in (None,'',database,[database])
               and s.get('s3_storage_uuids') == [storage]]
    if len(matches) != 1:
        return 2,'Expected one enabled single-database schedule writing to the selected storage destination.'
    schedule=matches[0]
    pg.require(isinstance(schedule.get('frequency'),str) and schedule['frequency'].strip(),
               'The selected schedule has no recorded frequency.')
    executions=schedule.get('executions')
    pg.require(isinstance(executions,list) and all(isinstance(e,dict) for e in executions),
               'The schedule execution history could not be read.')
    candidates=[e for e in executions if e.get('database_name') == database]
    if not candidates:
        return 2,'The selected schedule has no recorded execution for this database.'
    latest=max(candidates,key=lambda e:timestamp(e['created_at']))
    started=timestamp(latest['created_at'])
    if sum(timestamp(e['created_at']) == started for e in candidates) != 1 or timestamp(schedule['updated_at']) > started:
        return 2,'The latest transfer cannot be matched to the current schedule settings.'
    if (latest.get('status') != 'success' or latest.get('s3_uploaded') is not True
            or latest.get('s3_storage_deleted') is not False or type(latest.get('size')) is not int or latest['size'] <= 0):
        return 1,'The latest database execution lacks a successful transfer to the selected storage destination.'
    finished=timestamp(latest['finished_at'])
    if not started <= finished <= now or (now-started).total_seconds() > max_hours*3600:
        return 1,'The latest database transfer is outside the declared recovery window.'
    return 0,'Coolify reports a successful database transfer within the recovery window. Object versioning, file backups and restoration remain unverified.'


def destination(storage, uuid, bucket, backend):
    pg.require(isinstance(storage, dict) and storage.get('uuid') == uuid and storage.get('type') == 's3'
               and storage.get('skip_tls_verification') is False, 'Select the recorded S3 connection with TLS verification enabled.')
    region = storage.get('region')
    endpoint = storage.get('endpoint')
    pg.require(isinstance(region, str) and endpoint == 'https://' + region + '.your-objectstorage.com'
               and endpoint in pg.gate.S3_ENDPOINTS, 'The Coolify destination must use a supported Hetzner storage endpoint.')
    pg.require(re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', bucket) and '..' not in bucket
               and bucket != backend['bucket'] and bucket == storage.get('bucket'),
               'The selected backup bucket must match Coolify and be separate from infrastructure state.')
    return endpoint, region


def versioning(app, bucket, region, send):
    def config(name, root):
        status, _, data = send(app.request('GET', bucket, query={name: ''}))
        pg.require(status == 200 and 0 < len(data) <= 4096, 'The backup bucket settings could not be read.')
        tree = ElementTree.fromstring(data)
        pg.require(tree.tag in (root, '{http://s3.amazonaws.com/doc/2006-03-01/}' + root),
                   'The backup bucket returned unexpected settings.')
        return tree
    pg.require(config('location', 'LocationConstraint').text == region,
               'The observed backup bucket region differs from Coolify.')
    tree = config('versioning', 'VersioningConfiguration')
    namespace = tree.tag[:-len('VersioningConfiguration')]
    pg.require([node.text for node in tree.findall(namespace + 'Status')] == ['Enabled'],
               'Versioning is missing, suspended or unreadable on the selected backup bucket.')


def check_bucket(args, api, tool):
    _, journal = pg.current_place(args.place)
    backend = pg.gate.s3_settings(journal['config']['backend'])
    storage = api.request('GET', api.coolify_url('s3-storages/' + pg.identity(args.storage_uuid)), api.coolify_token)
    endpoint, region = destination(storage, args.storage_uuid, args.backup_bucket, backend)
    pg.require(tool['residency'] in ('eu', 'any'), 'The handover residency must allow the selected European storage region.')
    pg.gate.configure_secrets(args.backup_key)
    fields = ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')
    pg.require(set(pg.gate.SECRET_VALUES) == set(fields), 'Select a dedicated protected backup reader key file.')
    pair = tuple(pg.gate.SECRET_VALUES[name] for name in fields)
    pg.require(all(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9/+=_-]{8,256}', value) for value in pair),
               'The backup reader key could not be read.')
    state = files.S3(backend['endpoint'], backend['region'], pair)
    for key in ('', backend['key']):
        pg.require(files.send(state.request('HEAD', backend['bucket'], key))[0] == 403,
                   'The backup reader must be refused access to the state bucket and object.')
    versioning(files.S3(endpoint, region, pair), args.backup_bucket, region, files.send)
    return endpoint, region


def check(args):
    pg.require(bool(args.backup_bucket) == bool(args.backup_key) and (not args.backup_bucket or args.storage_uuid),
               'Supply the backup bucket, protected reader key and selected storage UUID together.')
    tool=pg.host_fit.handover(args.handover)
    place,api,body=pg.load_target(args,tool)
    receipt=pg.host_fit.rv.read_json(args.database_receipt)
    pg.require(receipt.get('state') == 'verified','Use a verified private database receipt.')
    pg.verify(place,api,body,receipt)
    route='databases/'+pg.identity(receipt['uuid'])+'/backups'
    schedules=api.request('GET',api.coolify_url(route),api.coolify_token)
    code, message = inspect(schedules, body['postgres_db'], args.storage_uuid,
                            tool['recovery']['max_data_loss_hours'], datetime.now(timezone.utc))
    if code or not args.backup_bucket:
        return code, message
    check_bucket(args, api, tool)
    return 0, ('Verified the latest Coolify database transfer and enabled versioning at its selected Hetzner bucket. '
               'File backups, individual object versions, retention and restoration remain unverified.')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('handover','place','database-receipt'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--storage-uuid')
    parser.add_argument('--backup-bucket')
    parser.add_argument('--backup-key', type=Path)
    parser.add_argument('--secrets',type=Path)
    try:
        code,message=check(parser.parse_args())
    except pg.Refused as exc:
        code,message=2,str(exc)
    except (ElementTree.ParseError,ValueError,TypeError,KeyError,AttributeError,OSError,RecursionError,URLError,subprocess.SubprocessError):
        code,message=2,'Could not verify the selected database and its Coolify backup schedule.'
    print(message)
    sys.exit(code)
