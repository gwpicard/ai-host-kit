"""Read the PostgreSQL backup schedule and its latest transfer status in the recorded Coolify place."""
import argparse
import json
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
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
        return 2,'No Coolify backup schedule exists for this database.', None
    if storage is None:
        return 2,f'Coolify returned {len(schedules)} schedule(s). Select the intended Coolify storage UUID to verify the transfer.', None
    pg.identity(storage)
    matches = [s for s in schedules if s.get('enabled') is True and s.get('save_s3') is True
               and s.get('dump_all') is False and s.get('databases_to_backup') in (None,'',database,[database])
               and s.get('s3_storage_uuids') == [storage]]
    if len(matches) != 1:
        return 2,'Expected one enabled single-database schedule writing to the selected storage destination.', None
    schedule=matches[0]
    pg.require(isinstance(schedule.get('frequency'),str) and schedule['frequency'].strip(),
               'The selected schedule has no recorded frequency.')
    executions=schedule.get('executions')
    pg.require(isinstance(executions,list) and all(isinstance(e,dict) for e in executions),
               'The schedule execution history could not be read.')
    candidates=[e for e in executions if e.get('database_name') == database]
    if not candidates:
        return 2,'The selected schedule has no recorded execution for this database.', None
    latest=max(candidates,key=lambda e:timestamp(e['created_at']))
    started=timestamp(latest['created_at'])
    if (sum(timestamp(e['created_at']) >= started for e in executions) != 1
            or timestamp(schedule['updated_at']) > started):
        return 2,'The latest transfer cannot be matched to the current schedule settings.', None
    if (latest.get('status') != 'success' or latest.get('s3_uploaded') is not True
            or latest.get('s3_storage_deleted') is not False or type(latest.get('size')) is not int or latest['size'] <= 0):
        return 1,'The latest database execution lacks a successful transfer to the selected storage destination.', None
    finished=timestamp(latest['finished_at'])
    if not started <= finished <= now or (now-started).total_seconds() > max_hours*3600:
        return 1,'The latest database transfer is outside the declared recovery window.', None
    return 0,'Coolify reports a successful database transfer within the recovery window. Object versioning, file backups and restoration remain unverified.', latest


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


def listed_version(client, bucket, key, send, *, allow_absent=False):
    query = {'versions': '', 'prefix': key, 'max-keys': '2'}
    code, _, data = send(client.request('GET', bucket, query=query))
    pg.require(code == 200 and 0 < len(data) <= 4096 and b'<!' not in data,
               'Could not read the bounded version listing for this backup filename.')
    tree = ElementTree.fromstring(data)
    name = 'ListVersionsResult'
    ns = '{http://s3.amazonaws.com/doc/2006-03-01/}'
    pg.require(tree.tag in (name, ns + name), 'The backup bucket returned an unexpected listing.')
    ns = tree.tag[:-len(name)]

    def field(element, tag):
        nodes = element.findall(ns + tag)
        pg.require(len(nodes) == 1 and nodes[0].text is not None, 'The version listing has ambiguous metadata.')
        return nodes[0].text

    versions = tree.findall(ns + 'Version')
    pg.require(field(tree, 'Name') == bucket and field(tree, 'Prefix') == key and
               field(tree, 'IsTruncated') == 'false' and len(versions) <= 1 and
               not tree.findall(ns + 'DeleteMarker') and not tree.findall(ns + 'CommonPrefixes'),
               'Expected one retained backup version in the selected bucket with no deletion or incomplete listing.')
    if allow_absent and not versions:
        return None
    pg.require(versions, 'There is no retained backup version for this key.')
    version = versions[0]
    version_id = field(version, 'VersionId')
    etag = field(version, 'ETag')
    size = field(version, 'Size')
    modified = timestamp(field(version, 'LastModified'))
    pg.require(field(version, 'Key') == key and field(version, 'IsLatest') == 'true' and
               re.fullmatch(r'[A-Za-z0-9._+/=-]{1,256}', version_id) and version_id != 'null' and
               re.fullmatch(r'[0-9]{1,20}', size) and
               re.fullmatch(r'"[\x21\x23-\x7e]{1,128}"', etag),
               'The selected object version has invalid key, size or version metadata.')
    return version_id, size, modified, etag


def retained_version(client, storage, target, database_uuid, execution, send):
    # Coolify 4.7.5 stores the absolute dump filename. Both S3 upload paths
    # use that filename as the object key after removing its leading slash.
    run = pg.identity(execution['uuid'])
    database_folder = target['name'] + '-' + pg.identity(database_uuid)
    pattern = (r'/data/coolify/backups/databases/[a-z0-9-]+-[0-9]+/' + re.escape(database_folder) +
               '/pg-dump-' + re.escape(target['postgres_db']) + r'-[0-9]{10,12}-' + re.escape(run) + r'\.dmp')
    filename = execution.get('filename')
    pg.require(isinstance(filename, str) and len(filename) <= 1024 and re.fullmatch(pattern, filename),
               'The dump filename does not identify this PostgreSQL database and backup execution.')
    key = filename[1:]
    bucket = storage['bucket']
    started = timestamp(execution['created_at'])
    finished = timestamp(execution['finished_at'])
    pg.require(timestamp(storage['updated_at']) <= finished,
               'The storage connection changed after the Coolify backup execution.')
    version_id, size, modified, etag = listed_version(client, bucket, key, send)
    pg.require(size == str(execution['size']) and started.replace(microsecond=0) <= modified <= finished,
               'The stored size or modification time does not match the Coolify execution.')
    # Confirm the named version is readable and still current. Neither read
    # downloads dump content. An S3 ETag need not be a digest of those bytes.
    for selector in ({'versionId': version_id}, {}):
        code, headers, _ = send(client.request('HEAD', bucket, key, query=selector))
        pg.require(code == 200 and headers.get('x-amz-version-id') == version_id and
                   headers.get('x-amz-delete-marker', 'false') == 'false' and
                   headers.get('Content-Length') == size and headers.get('ETag') == etag and
                   parsedate_to_datetime(headers.get('Last-Modified', '')) == modified.replace(microsecond=0),
                   'The selected version is missing, deleted, unreadable or has changed since the listing.')
    return dict(key=key, version=version_id, etag=etag, size=int(size), modified=modified.isoformat())


def retained_object(client, storage, target, database_uuid, execution, send):
    retained = retained_version(client, storage, target, database_uuid, execution, send)
    return retained['key'], retained['version']


def backup_principals(policy, bucket, keys):
    # Hetzner documents an unconditional Deny with NotPrincipal for a per-key allowlist.
    # It overrides bucket and object ACL grants to everyone outside that list.
    pg.require(len(keys) == 2, 'Use separate credentials for the Coolify backup writer and the local backup reader.')
    resources = {'arn:aws:s3:::' + bucket, 'arn:aws:s3:::' + bucket + '/*'}
    for statement in policy.get('Statement', []):
        if not isinstance(statement, dict) or set(statement) - {'Sid','Effect','Action','Resource','NotPrincipal'}:
            continue
        if statement.get('Effect') != 'Deny' or statement.get('Action') not in ('s3:*', ['s3:*']):
            continue
        targets = statement.get('Resource')
        if not isinstance(targets, list) or set(targets) != resources:
            continue
        exceptions = statement.get('NotPrincipal')
        if not isinstance(exceptions, dict) or set(exceptions) != {'AWS'}:
            continue
        names = exceptions['AWS'] if isinstance(exceptions['AWS'], list) else [exceptions['AWS']]
        principals = [re.fullmatch(r'arn:aws:iam:::user/(p[0-9]+):([A-Za-z0-9_-]+)', name)
                      for name in names if isinstance(name, str)]
        if (len(principals) == len(names) and all(principals) and
                len({m[1] for m in principals}) == 1 and {m[2] for m in principals} == keys):
            return
    raise pg.Refused('Could not establish that the backup bucket and its objects deny everyone except the named backup keys.')


def s3_pair(path):
    pg.gate.configure_secrets(path)
    fields = ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')
    pg.require(set(pg.gate.SECRET_VALUES) == set(fields), 'Select a dedicated protected key file with just its two S3 fields.')
    pair = tuple(pg.gate.SECRET_VALUES[name] for name in fields)
    pg.require(all(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9/+=_-]{8,256}', value) for value in pair),
               'The storage key could not be read.')
    return pair


def separate_files(args, tool, place, keys):
    spec = tool.get('files') or {}
    declared = {b['name'] for b in spec.get('buckets', [])} if spec.get('port') == 's3' else set()
    seen = set()
    for plan_path, app_key in args.application_files:
        selected = pg.host_fit.rv.read_json(plan_path)['target']
        app = s3_pair(app_key)
        pg.require(selected['handover_sha256'] == pg.fingerprint(tool) and selected['place_sha256'] == pg.fingerprint(place)
                   and selected['credential_sha256'] == pg.fingerprint(app) and selected['declared'] in declared
                   and selected['declared'] not in seen and selected['bucket'] != args.backup_bucket and app[0] not in keys,
                   'The application file plan, bucket and key must match this tool and be separate from its backups.')
        seen.add(selected['declared'])
    pg.require(seen == declared, 'Supply the saved application file plan and protected key for each declared S3 bucket.')


def check_bucket(args, api, tool, *, for_schedule=False):
    place, journal = pg.current_place(args.place)
    backend = pg.gate.s3_settings(journal['config']['backend'])
    storage = api.request('GET', api.coolify_url('s3-storages/' + pg.identity(args.storage_uuid)), api.coolify_token)
    endpoint, region = destination(storage, args.storage_uuid, args.backup_bucket, backend)
    pg.require(tool['residency'] in ('eu', 'any'), 'The handover residency must allow the selected European storage region.')
    pair = s3_pair(args.backup_key)
    state = files.S3(backend['endpoint'], backend['region'], pair)
    for key in ('', backend['key']):
        pg.require(files.send(state.request('HEAD', backend['bucket'], key))[0] == 403,
                   'The backup reader must be refused access to the state bucket and object.')
    client = files.S3(endpoint, region, pair)
    versioning(client, args.backup_bucket, region, files.send)
    if for_schedule:
        writer = storage.get('key')
        pg.require(isinstance(writer, str) and re.fullmatch('[A-Za-z0-9_-]{8,256}', writer),
                   'Coolify must expose the identity of the selected backup writer to verify the bucket policy.')
        keys = {writer, pair[0]}
        status, _, data = files.send(client.request('GET', args.backup_bucket, query={'policy':''}))
        pg.require(status == 200 and 0 < len(data) <= 4096, 'The supported private backup bucket policy could not be read.')
        policy = json.loads(data)
        pg.require(isinstance(policy, dict) and isinstance(policy.get('Statement'), list),
                   'The backup bucket returned an unreadable access policy.')
        backup_principals(policy, args.backup_bucket, keys)
        separate_files(args, tool, place, keys)
        return endpoint, region, pg.fingerprint(sorted(keys))
    return client, storage


def latest_transfer(args):
    tool=pg.host_fit.handover(args.handover)
    place,api,body=pg.load_target(args,tool)
    receipt=pg.host_fit.rv.read_json(args.database_receipt)
    pg.require(receipt.get('state') == 'verified','Use a verified private database receipt.')
    pg.verify(place,api,body,receipt)
    route='databases/'+pg.identity(receipt['uuid'])+'/backups'
    schedules=api.request('GET',api.coolify_url(route),api.coolify_token)
    code, message, latest = inspect(schedules, body['postgres_db'], args.storage_uuid,
                                    tool['recovery']['max_data_loss_hours'], datetime.now(timezone.utc))
    return code, message, latest, tool, place, api, body, receipt


def check(args):
    pg.require(bool(args.backup_bucket) == bool(args.backup_key) and (not args.backup_bucket or args.storage_uuid),
               'Supply the backup bucket, protected reader key and selected storage UUID together.')
    code, message, latest, tool, _, api, body, receipt = latest_transfer(args)
    if code or not args.backup_bucket:
        return code, message
    client, storage = check_bucket(args, api, tool)
    key, version = retained_object(client, storage, body, receipt['uuid'], latest, files.send)
    return 0, (f"The latest Coolify execution matches the metadata of version {version} at "
               f"s3://{args.backup_bucket}/{key}. Coolify records no upload checksum or S3 version ID. "
               'Restoration, application files and the retention period remain unverified.')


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
