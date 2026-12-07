"""Private S3 acceptance with a stateful storage stand-in and independent signature vectors."""
from contextlib import nullcontext, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'.agents/skills/go-live/scripts'))
import files

test = TestCase()
stamp = '20260101T000000Z'
client = files.S3('https://fsn1.your-objectstorage.com','fsn1',('test-access','synthetic-private-value'))
# Fixed vectors generated independently with botocore S3SigV4QueryAuth and S3SigV4Auth.
query = client.request('GET','app-files','probe.bin',issued=stamp,expires=60)
assert parse_qs(urlsplit(query.full_url).query)['X-Amz-Signature'] == [
    '286c612b763a9c971963d0ea6e6c25fcbde29a627654677f5aeebba7e30beb99']
put = client.request('PUT','app-files','probe.bin',issued=stamp,body=b'fixture',headers={
    'content-type':'application/octet-stream','cache-control':'no-store','if-none-match':'*'})
assert put.get_header('Authorization').endswith('9778886e97cfdabdcaee968c7eef848f67f19c4ac9897ca456a2fc86f51bee91')


class Store:
    def __init__(self):
        self.objects = {}
        self.date = datetime(2026,1,1,tzinfo=timezone.utc)
        self.state_status = 403
        self.version = b''
        self.public = False
        self.writes = []
        self.race = False

    def advance(self,seconds):
        self.date += timedelta(seconds=seconds)

    def send(self,req):
        u = urlsplit(req.full_url)
        assert u.netloc == 'fsn1.your-objectstorage.com'
        method = req.get_method()
        if u.path.startswith('/state-bucket'):
            assert method == 'HEAD'
            return self.state_status,{},b''
        bucket,_,key = u.path[1:].partition('/')
        assert bucket == 'app-files'
        if not key:
            if u.query == 'location=':
                return 200,{},b'<LocationConstraint>fsn1</LocationConstraint>'
            if u.query == 'versioning=':
                return 200,{},b'<VersioningConfiguration>'+self.version+b'</VersioningConfiguration>'
            assert method == 'HEAD'
            return 200,{},b''
        data = self.objects.get(key)
        if method == 'HEAD':
            return (200 if data is not None else 404),{},b''
        if method == 'PUT':
            assert req.get_header('If-none-match') == '*'
            self.writes.append(method)
            if self.race:
                self.objects[key] = b'another writer'
            if key in self.objects:
                return 412,{},b''
            self.objects[key] = req.data
            return 200,{},b''
        if data is None:
            return 404,{},b''
        etag = '"'+hashlib.md5(data,usedforsecurity=False).hexdigest()+'"'
        if method == 'DELETE':
            self.writes.append(method)
            if req.get_header('If-match') != etag:
                return 412,{},b''
            del self.objects[key]
            return 204,{},b''
        if u.query:
            params = parse_qs(u.query)
            issued = datetime.strptime(params['X-Amz-Date'][0],'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
            if (self.date-issued).total_seconds() > int(params['X-Amz-Expires'][0]):
                return 403,{},b''
        elif not req.get_header('Authorization') and not self.public:
            return 403,{},b''
        return 200,{'ETag':etag},data


with tempfile.TemporaryDirectory() as work:
    folder = Path(work)
    store = Store()
    place_path = folder/'place.json'
    handover_path = folder/'handover.json'
    plan = folder/'plan.json'
    key = folder/'file-key'
    key.write_text('AWS_ACCESS_KEY_ID=test-access\nAWS_SECRET_ACCESS_KEY=synthetic-private-value\n')
    key.chmod(0o600)
    handover = json.loads((ROOT/'.agents/tests/fixtures/contracts/handover/valid.json').read_text())
    handover['files']['buckets'][0]['link_minutes'] = 1
    handover_path.write_text(json.dumps(handover))
    place = dict(phase='place',place=dict(name='demo',provider='Hetzner'),
                 encrypted_state=dict(location='s3://state-bucket/state'))
    backend = dict(bucket='state-bucket', key='state',region='fsn1',endpoints=dict(s3=client.endpoint),
                   workspace_key_prefix='places', use_path_style=True,skip_credentials_validation=True,
                   skip_region_validation=True, skip_requesting_account_id=True,skip_metadata_api_check=True,
                   skip_s3_checksum=True,shared_credentials_files=['/dev/null'],shared_config_files=['/dev/null'],use_lockfile=True)
    (folder/'place-progress.json').write_text(json.dumps(dict(record=place,config=dict(backend=backend),
                                                        choice_path=str(place_path),applied=True)))
    def cli(mode, name='plan', actual='app-files'):
        dest=folder/(name+'.json')
        args=['files.py','--repair',mode,'--handover',str(handover_path),'--place',str(place_path),'--declared','uploads',
              '--bucket',actual,'--region','fsn1','--file-key',str(key),'--plan',str(dest)]
        if mode!='plan':
            args+=['--approval',str(folder/'approval')]
        with patch.object(sys,'argv',args), redirect_stdout(io.StringIO()):
            files.main()
        return dest

    def approve(review,path):
        path.write_text(files.pg.gate.effect_sha(review))

    def match(review,path):
        assert files.pg.gate.effect_sha(review) == path.read_text()

    def attempt(name):
        return json.loads((folder/(name+'.json.attempt.json')).read_text())

    with patch.object(files,'send',store.send), patch.object(files,'now',lambda:store.date), \
         patch.object(files.time,'sleep',store.advance), patch.object(files.pg.host_fit,'read',return_value=place), \
         patch.object(files.pg,'place_lock',return_value=nullcontext()), patch.object(files.pg.gate,'approve_effect',approve), \
         patch.object(files.pg.gate,'match_effect',match):
        store.state_status=200
        with test.assertRaises(files.pg.Refused):
            cli('plan')
        store.state_status=403
        store.version=b'<Status>Enabled</Status>'
        with test.assertRaises(files.pg.Refused):
            cli('plan')
        store.version=b''
        cli('plan')
        assert not store.writes
        key.write_text(key.read_text().replace('test-access','other-access'))
        with test.assertRaises(files.pg.Refused):
            cli('apply')
        key.write_text(key.read_text().replace('other-access','test-access'))
        with patch.object(files.pg.gate,'approve_effect',side_effect=files.pg.gate.GateRefused('cancelled')):
            with test.assertRaises(files.pg.gate.GateRefused):
                cli('apply')
        assert not store.writes
        cli('apply')
        assert attempt('plan')['state']=='verified' and attempt('plan')['expired_denied']
        assert store.writes==['PUT','DELETE'] and not store.objects
        with test.assertRaises(files.pg.Refused):
            cli('apply')
        assert 'X-Amz-' not in plan.read_text() and 'test-access' not in plan.read_text()
        cli('plan','collision')
        store.race=True
        with test.assertRaises(files.pg.Refused):
            cli('apply','collision')
        with test.assertRaises(files.pg.Refused):
            cli('cleanup','collision')
        assert store.writes[-1]=='PUT' and list(store.objects.values())==[b'another writer']
        store.race=False
        store.public=True
        cli('plan','public')
        with test.assertRaises(files.pg.Refused):
            cli('apply','public')
        assert attempt('public')['state']=='incomplete' and attempt('public')['removed']
        store.public=False
        handover['files']['buckets'][0]['link_minutes']=15
        handover_path.write_text(json.dumps(handover))
        cli('plan','later')
        cli('apply','later')
        assert attempt('later')['state']=='awaiting-expiry' and len(store.objects)==2
        store.advance(902)
        cli('finish','later')
        assert attempt('later')['state']=='verified' and list(store.objects.values())==[b'another writer']
print('Verified S3 signatures, scoped reads, private access, expiry, exact approval, collision and cleanup.')
