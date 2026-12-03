"""Check scratch-only restoration, withheld data and the evidence boundary."""
import argparse
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'.agents/skills/change-live/scripts'))
import restore_drill as drill


def write(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


def refused(fn, message):
    try:
        fn()
    except drill.Refused as exc:
        assert message in str(exc), exc
        return
    raise AssertionError('Expected refusal: '+message)


def sample(root):
    dump,obj = b'PGDMPfixture',secrets.token_bytes(128)
    manifest = dict(tool='trial',place='scratch',row_table='public.files',row_key='id',
                    row_id='01010101-0101-4101-8101-010101010101',row_sha256='1'*64,object_key='files/design',
                    file_sha256=drill.digest(obj),dump_sha256=drill.digest(dump))
    write(root/'database.dump',dump)
    write(root/'object.bin',obj)
    write(root/'restore.json',json.dumps(manifest).encode())
    return manifest,dump,obj


class Fake:
    def __init__(self):
        self.rows = {}
        self.objects = {}
        self.anonymous = 403

    def sql(self, db, query):
        if query.startswith('DELETE '):
            del self.rows[db]
        return self.rows.get(db,b'')

    def restore(self, db, dump):
        self.rows[db]=b'1'*64

    def object(self, method, bucket, key, body, signed):
        slot=bucket,key
        if not signed:
            return self.anonymous,b''
        if method=='PUT':
            self.objects[slot]=body
            return 200,b''
        if method=='DELETE':
            del self.objects[slot]
            return 204,b''
        return (200,self.objects[slot]) if slot in self.objects else (404,b'')


def focused(folder):
    m,dump,obj = sample(folder)
    assert drill.inputs(folder)==(m,dump,obj)
    write(folder/'restore.json',json.dumps(dict(m,row_table='public.files;DROP DATABASE live')).encode())
    refused(lambda:drill.inputs(folder),'Select one schema')
    write(folder/'restore.json',json.dumps(m).encode())
    write(folder/'database.dump',b'PGDMPchanged')
    refused(lambda:drill.inputs(folder),'differs')
    write(folder/'database.dump',dump)
    (folder/'object.bin').chmod(0o644)
    refused(lambda:drill.inputs(folder),'owner-only')
    real = Fake()
    drill.verify_restores(real,m,dump,obj)
    assert set(real.rows)=={'recovered'} and ('first-copy',m['object_key']) not in real.objects
    real = Fake()
    real.anonymous=200
    refused(lambda:drill.verify_restores(real,m,dump,obj),'unexpected status')
    refused(lambda:drill.verify_restores(Fake(),dict(m,row_sha256='3'*64),dump,obj),'row differs')
    refused(lambda:drill.verify_restores(Fake(),dict(m,file_sha256='3'*64),dump,obj),'object differs')
    (folder/'object.bin').chmod(0o600)
    destination = folder/'result.json'
    drill.save(destination,{'saved':True})
    refused(lambda:drill.execute(folder,destination),'new receipt')
    with patch.object(drill,'Scratch',side_effect=drill.Refused('missing services')):
        refused(lambda:drill.execute(folder,folder/'missing.json'),'missing services')
    assert not (folder/'missing.json').exists()
    print('Passed backup digests, selector bounds, withheld file inputs, both scratch restores, private access and evidence refusals.')


def real_run(folder, migrations, installed):
    m,_,obj = sample(folder)
    scratch=drill.Scratch()
    scratch.env['POSTGRES_PASSWORD']=secrets.token_hex(24)
    with scratch.container('source',['--tmpfs','/var/lib/postgresql/data:size=400m','-e','POSTGRES_PASSWORD'],drill.POSTGRES) as pg:
        for attempt in range(60):
            try:
                scratch.docker('exec',pg,'pg_isready','-h','127.0.0.1','-U','postgres')
                break
            except drill.Refused:
                time.sleep(0.5)
        def sql(statement):
            return scratch.docker('exec','-i',pg,'psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U','postgres',
                                  '-d','postgres',data=statement.encode())
        sql('CREATE ROLE tool_app; CREATE ROLE tool_owner; CREATE ROLE tool_auth;')
        if migrations:
            for name in ('001_records.sql','002_files.sql','002_jobs.sql','002_sign_in.sql'):
                sql((migrations/name).read_text())
        else:
            sql('CREATE TABLE public.files (id uuid PRIMARY KEY, owner_id uuid, title text, storage_scope text);')
        sql("INSERT INTO public.files (id,owner_id,title,storage_scope) VALUES ('"+m['row_id']+"',gen_random_uuid(),'Trial',repeat('a',64));")
        m['row_sha256']=sql("SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') FROM public.files t;").decode().strip()
        dump=scratch.docker('exec',pg,'pg_dump','-U','postgres','-Fc','postgres')
    key,password=secrets.token_hex(20),secrets.token_hex(32)
    scratch.env.update(RUSTFS_ACCESS_KEY=key,RUSTFS_SECRET_KEY=password)
    with scratch.container('source-files',['--tmpfs','/data:size=64m,uid=10001,gid=10001',
                           '--tmpfs','/logs:size=8m,uid=10001,gid=10001','-e','RUSTFS_ACCESS_KEY','-e',
                           'RUSTFS_SECRET_KEY','-e','RUSTFS_CONSOLE_ENABLE=false'],drill.RUSTFS,'/data') as container:
        source=drill.LocalServices(scratch,None,container,(key,password))
        for attempt in range(60):
            try:
                if source.object('HEAD','backed-up')[0] == 404:
                    break
            except drill.Refused:
                pass
            time.sleep(0.5)
        drill.expect_object(source,'PUT','backed-up')
        drill.expect_object(source,'PUT','backed-up',m['object_key'],body=obj)
        exported=drill.expect_object(source,'GET','backed-up',m['object_key'])
        assert exported == obj
        write(folder/'object.bin',exported)
    m['dump_sha256']=drill.digest(dump)
    write(folder/'database.dump',dump)
    write(folder/'restore.json',json.dumps(m).encode())
    receipt = folder/'timed.json'
    subprocess.run([sys.executable,str(installed or Path(drill.__file__)),'--backup',str(folder),'--receipt',str(receipt)],check=True)
    result=json.loads(receipt.read_text())
    assert result['row_recovered'] and result['private_file_recovered'] and result['duration_seconds']>0
    assert result['scope']=='local-backup-export' and result['dump_sha256']==m['dump_sha256']
    assert m['row_id'] not in receipt.read_text() and m['object_key'] not in receipt.read_text()
    print('Passed real PostgreSQL and S3 scratch recovery in',result['duration_seconds'],'seconds.')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--real',action='store_true')
    parser.add_argument('--migrations',type=Path)
    parser.add_argument('--installed-script',type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        if args.real:
            real_run(Path(work),args.migrations,args.installed_script)
        else:
            focused(Path(work))
