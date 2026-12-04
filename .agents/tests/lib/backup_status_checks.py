"""Pinned Coolify 4.7.5 returns execution history in each database schedule."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT/'.agents/skills'
sys.path.insert(0, str(skills/'check-live/scripts'))
import backup_status as checks

now=datetime.now(timezone.utc)
stamp=(now-timedelta(hours=1)).isoformat()
run=dict(status='success',s3_uploaded=True,size=100,s3_storage_deleted=False,database_name='tool',created_at=stamp,finished_at=stamp)
config=dict(enabled=True,save_s3=True,dump_all=False,databases_to_backup='tool',frequency='0 4 * * *',
            s3_storage_uuids=['my-store'],executions=[run],updated_at=stamp)


def outcome(schedules,storage='my-store'):
    return checks.inspect(schedules,'tool',storage,24,now)[0]


assert outcome([config]) == 0
assert outcome([]) == outcome([config],None) == 2
for changed in [dict(enabled=False),dict(updated_at=now.isoformat()),dict(save_s3=False),dict(dump_all=True),dict(databases_to_backup='other'),
                dict(s3_storage_uuids=['other']),dict(s3_storage_uuids=['my-store','someone-else'])]:
    assert outcome([dict(config,**changed)]) == 2
for changes in [dict(status='failed'),dict(s3_uploaded=False),dict(s3_uploaded=None),dict(size=0),dict(s3_storage_deleted=True),
                dict(created_at=(now-timedelta(days=2)).isoformat()),dict(finished_at=(now+timedelta(days=1)).isoformat())]:
    assert outcome([dict(config,updated_at=(now-timedelta(days=3)).isoformat(),executions=[dict(run,**changes)])]) == 1
assert outcome([dict(config,executions=[dict(run,database_name='other')])])==2
later_failure=dict(run,created_at=now.isoformat(),s3_uploaded=False)
assert outcome([dict(config,executions=[run,later_failure])])==1
assert outcome([dict(config,executions=[run,dict(later_failure,database_name=None)])])==2
print('Passed verification of the database, destination, freshness and latest transfer outcome, including a failed upload with a successful local dump.')

connection = dict(uuid='my-store', type='s3', region='fsn1', endpoint='https://fsn1.your-objectstorage.com',
                  bucket='example-backups', skip_tls_verification=False, secret='must-never-print')
backend = {'bucket': 'example-state'}
assert checks.destination(connection, 'my-store', 'example-backups', backend) == (connection['endpoint'], 'fsn1')
for changes in [dict(type='sftp'),dict(uuid='different'),dict(bucket='another-bucket'),
                dict(endpoint='https://example.net'),dict(skip_tls_verification=True),dict(region='nbg1')]:
    try:
        checks.destination(dict(connection, **changes), 'my-store', 'example-backups', backend)
    except checks.pg.Refused as exc:
        assert 'must-never-print' not in str(exc)
    else:
        raise AssertionError(changes)
try:
    checks.destination(connection,'my-store','example-backups',{'bucket':'example-backups'})
except checks.pg.Refused:
    pass
else:
    raise AssertionError('state bucket was accepted')

client = checks.files.S3(connection['endpoint'],'fsn1',('dummy-key','dummy-secret'))
def bucket_check(location, version, status=200):
    called = []
    def send(request):
        assert request.get_method() == 'GET'
        base = connection['endpoint'] + '/example-backups?'
        assert request.full_url in [base+'location=',base+'versioning=']
        called.append(request.full_url.removeprefix(base))
        return status, {}, location if called[-1] == 'location=' else version
    checks.versioning(client, 'example-backups', 'fsn1', send)
    assert called == ['location=', 'versioning=']

location = b'<LocationConstraint>fsn1</LocationConstraint>'
enabled = b'<VersioningConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Status>Enabled</Status></VersioningConfiguration>'
bucket_check(location, enabled)
for wrong in [b'<VersioningConfiguration/>', enabled.replace(b'Enabled',b'Suspended'),
              enabled.replace(b'</Status>',b'</Status><Status>Suspended</Status>'),
              enabled.replace(b'http://s3.amazonaws.com/doc/2006-03-01/',b'http://example.test/')]:
    try:
        bucket_check(location,wrong)
    except checks.pg.Refused:
        pass
    else:
        raise AssertionError(wrong)
print('Passed same-destination, TLS, separate state, region and enabled bucket versioning checks.')

bucket='example-backups'
arns=['arn:aws:iam:::user/p123:reader-key','arn:aws:iam:::user/p123:writer-key']
deny=dict(Effect='Deny',Action='s3:*',Resource=['arn:aws:s3:::'+bucket,'arn:aws:s3:::'+bucket+'/*'],
          NotPrincipal={'AWS':arns})
keys={'reader-key','writer-key'}
checks.backup_principals({'Statement':[deny]},bucket,keys)
try:
    checks.backup_principals({'Statement':[dict(deny,NotPrincipal={'AWS':arns[0]})]},bucket,{'reader-key'})
except checks.pg.Refused:
    pass
else:
    raise AssertionError('the backup writer was accepted as the local reader')
for delta in [dict(Effect='Allow'),dict(Condition={}),dict(Action='s3:ListBucket'),dict(Resource=deny['Resource'][:1]),
              dict(NotPrincipal={'AWS':arns+['arn:aws:iam:::user/p123:application-key']}),
              dict(NotPrincipal={'AWS':'*'}),dict(NotPrincipal={'AWS':[arns[0],arns[1].replace('p123','p999')]})]:
    try: checks.backup_principals({'Statement':[dict(deny,**delta)]},bucket,keys)
    except checks.pg.Refused: pass
    else: raise AssertionError('unsafe backup principals accepted')
print('Passed bucket and object privacy checks, including public reads with private listing and extra key exclusions.')

from types import SimpleNamespace
from unittest.mock import patch
args=SimpleNamespace(application_files=[('plan','app-key')],backup_bucket=bucket)
tool={'files':{'port':'s3','buckets':[{'name':'attachments'}]}}
place={'name':'test-place'}
pair=('application-key','fixture-only')
target=dict(handover_sha256=checks.pg.fingerprint(tool),place_sha256=checks.pg.fingerprint(place),
            credential_sha256=checks.pg.fingerprint(pair),declared='attachments',bucket='application-bucket')
for selected, exceptions, paths, ok in [(target, keys, args.application_files, True),
        (dict(target,bucket=bucket), keys, args.application_files, False),
        (target, keys | {pair[0]}, args.application_files, False),
        (target, keys, [], False), (dict(target,place_sha256='0'*64),keys,args.application_files,False)]:
    with patch.object(checks,'s3_pair',return_value=pair), patch.object(checks.pg.host_fit.rv,'read_json',return_value={'target':selected}):
        try: checks.separate_files(SimpleNamespace(application_files=paths,backup_bucket=bucket), tool, place, exceptions)
        except checks.pg.Refused: assert not ok
        else: assert ok
print('Passed separation of the selected backup destination, keys and existing application file plan.')

# Exercise the public check against pinned Coolify records and real signed S3
# request objects. The transport inspects metadata requests and serves fixtures.
from copy import deepcopy
from email.utils import format_datetime
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

changed_at = (now - timedelta(minutes=45)).replace(microsecond=0)
uuid = 'database-id'
resource = {'name': 'tool-postgres', 'postgres_db': 'tool'}
key = f'data/coolify/backups/databases/team-1/tool-postgres-{uuid}/pg-dump-tool-{int(now.timestamp())-3600}-run-id.dmp'
execution = dict(run, uuid='run-id', filename='/'+key, finished_at=(now-timedelta(minutes=40)).isoformat())
verified_storage = dict(connection, updated_at=stamp)
version_id = 'v.abc+12/3='
root = ET.Element('ListVersionsResult', xmlns='http://s3.amazonaws.com/doc/2006-03-01/')
for tag, text in [('Name', bucket), ('Prefix',key), ('IsTruncated','false')]:
    ET.SubElement(root, tag).text = text
version = ET.SubElement(root, 'Version')
for tag, value in {'Key':key,'IsLatest':'true','VersionId':version_id,'Size':'100','ETag':'"abc-2"',
                   'LastModified':changed_at.isoformat()}.items():
    ET.SubElement(version, tag).text = value
header = {'Content-Length':'100','x-amz-version-id':version_id,'ETag':'"abc-2"',
          'Last-Modified':format_datetime(changed_at, usegmt=True)}


def requests_for(xml, replies, code=200):
    calls=[]
    def send(request):
        url = urlsplit(request.full_url)
        query = parse_qs(url.query,keep_blank_values=True)
        assert request.get_header('Authorization') and request.data is None
        assert url.scheme == 'https' and url.netloc == 'fsn1.your-objectstorage.com'
        calls.append(request.get_method())
        if calls == ['GET']:
            assert url.path == '/'+bucket and query == {'prefix':[key], 'max-keys':['2'], 'versions':['']}
            return code, {}, xml
        assert calls in (['GET','HEAD'],['GET','HEAD','HEAD']) and url.path == '/'+bucket+'/'+key
        assert query == ({'versionId':[version_id]} if len(calls) == 2 else {})
        return replies[len(calls)-2]
    return send, calls


def check_version(*, listing=None, replies=None, row=execution, storage=verified_storage, ok=False, status=200):
    send, calls = requests_for(ET.tostring(root if listing is None else listing),
                               replies or [(200,header,b''), (200,header,b'')], status)
    try:
        value = checks.retained_object(client,storage,resource,uuid,row,send)
    except checks.pg.Refused:
        assert not ok
    else:
        assert ok and value == (key,version_id) and calls == ['GET','HEAD','HEAD']


check_version(ok=True)
check_version(status=403)
for path in ('Name','Prefix','IsTruncated','Version/Key','Version/VersionId','Version/IsLatest','Version/Size','Version/LastModified'):
    wrong = deepcopy(root)
    wrong.find(path).text = {'IsTruncated':'true','Version/Size':'101','Version/LastModified':now.isoformat(),
                             'Version/VersionId':'null'}.get(path,'wrong')
    check_version(listing=wrong)
for variant in ('deleted','second-version','absent','duplicate-prefix','stale'):
    wrong = deepcopy(root)
    if variant == 'deleted': ET.SubElement(wrong,'DeleteMarker')
    elif variant == 'second-version': wrong.append(deepcopy(version))
    elif variant == 'absent': wrong.remove(wrong.find('Version'))
    elif variant == 'duplicate-prefix': ET.SubElement(wrong,'Prefix').text = key
    else: wrong.find('Version/LastModified').text = (now-timedelta(days=2)).isoformat()
    check_version(listing=wrong)
for change in [{'uuid':'other'}, {'filename':'/'+key.replace(uuid,'foreign')}, {'filename':'/'+key.replace('tool-','../',1)},
               {'filename':None}, {'filename':'/'+key.replace('pg-dump-tool-','pg-dump-other-')}]:
    check_version(row=dict(execution, **change))
check_version(storage=dict(verified_storage, updated_at=now.isoformat()))
for response in [(404,{},b''),(405,{},b''),(200,dict(header, **{'x-amz-delete-marker':'true'}),b''),
                 (200,dict(header, **{'x-amz-version-id':'replacement'}),b''),
                 (200,dict(header, **{'Content-Length':'99'}),b''),
                 (200,dict(header, **{'Last-Modified':format_datetime(now, usegmt=True)}),b''),
                 (200,dict(header, ETag='"replacement"'),b'')]:
    check_version(replies=[response, (200,header,b'')])
    check_version(replies=[(200,header,b''),response])

send, calls = requests_for(ET.tostring(root),[(200,header,b''),(200,header,b'')])
args = SimpleNamespace(backup_bucket=bucket,backup_key='reader',storage_uuid='my-store',handover='handover',database_receipt='db')
api = SimpleNamespace(request=lambda *args: [dict(config,executions=[execution])],coolify_url=lambda route: route,coolify_token='fixture')
with patch.object(checks.pg.host_fit,'handover',return_value={'recovery':{'max_data_loss_hours':24}}), \
     patch.object(checks.pg,'load_target',return_value=({},api,resource)), \
     patch.object(checks.pg.host_fit.rv,'read_json',return_value={'state':'verified','uuid':uuid}), \
     patch.object(checks.pg,'verify'), patch.object(checks,'check_bucket',return_value=(client,verified_storage)), \
     patch.object(checks.files,'send',side_effect=send):
    code, message = checks.check(args)
    assert code == 0 and version_id in message and key in message and calls == ['GET','HEAD','HEAD']
print('Passed metadata correlation with the retained dump version and refusals for stale, deleted, ambiguous and mismatched versions.')
