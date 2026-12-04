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
