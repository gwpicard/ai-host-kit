"""Rehearse a trusted, locally exported PostgreSQL backup and private object on scratch containers."""
import argparse
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'host-fit/resources/recipes/coolify-hetzner/scripts'))
from s3_signing import S3

POSTGRES = 'postgres@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73'
RUSTFS = 'rustfs/rustfs@sha256:ed9210d6411d77ffceb70d94b964a3cb7d225983368bc25bebe01e995293dcc2'
MIB = 1024 * 1024


class Refused(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_private(path, limit, minimum=1):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
                and minimum <= info.st_size <= limit, 'Use an owner-only regular backup file within the size limit.')
        data = source.read(limit + 1)
        require(len(data) == info.st_size, 'A selected input changed while reading.')
        return data


def inputs(folder):
    manifest = json.loads(read_private(folder / 'restore.json', 8192))
    names = {'tool','place','row_table','row_key','row_id','row_sha256','object_key','file_sha256','dump_sha256'}
    require(isinstance(manifest, dict) and set(manifest) == names and all(type(v) is str for v in manifest.values()),
            'The recovery manifest has unexpected fields.')
    for field in ('tool','place'):
        require(re.fullmatch(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*', manifest[field]) and len(manifest[field]) <= 64,
                'Use the tool and place names from the hosting records.')
    identifier = r'[a-z][a-z0-9_]{0,62}'
    require(re.fullmatch(identifier + r'\.' + identifier, manifest['row_table'])
            and re.fullmatch(identifier, manifest['row_key'])
            and re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', manifest['row_id']),
            'Select one schema-qualified table, identifier column and UUID value.')
    key = manifest['object_key']
    require(len(key) <= 512 and all(re.fullmatch(r'[A-Za-z0-9_~-][A-Za-z0-9_.~-]*', part) for part in key.split('/')),
            'Select a relative object key without empty or parent segments.')
    require(all(re.fullmatch('[0-9a-f]{64}', manifest[f]) for f in ('row_sha256','file_sha256','dump_sha256')),
            'Each expected digest must be a SHA-256 value.')
    dump = read_private(folder / 'database.dump', 128 * MIB)
    obj = read_private(folder / 'object.bin', 8 * MIB, minimum=0)
    require(dump.startswith(b'PGDMP') and digest(dump) == manifest['dump_sha256'] and digest(obj) == manifest['file_sha256'],
            'The archive or object differs from the selected backup.')
    return manifest, dump, obj


def run(cmd, data=None, env=None, timeout=90):
    reply = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=timeout)
    require(reply.returncode == 0, 'A local Docker or recovery command failed. Command output was withheld.')
    return reply.stdout


class Scratch:
    def __init__(self):
        # Resolve then pin the local Unix socket before creating or removing anything.
        self.env = {k:v for k,v in os.environ.items() if not k.startswith('DOCKER_')}
        self.env['DOCKER_CLI_HINTS'] = 'false'
        socket = run(['docker','context','inspect','--format','{{(index .Endpoints "docker").Host}}'],
                     env=self.env).decode().strip()
        require(socket.startswith('unix:///') and Path(socket[7:]).is_socket(), 'The current Docker context needs a local Unix socket.')
        self.cli = ['docker','--host',socket]
        self.owner = secrets.token_hex(16)
        self.owned_containers = set()

    def docker(self, *args, data=None):
        return run([*self.cli, *args], data, self.env)

    @contextmanager
    def container(self, kind, opts, image, *cmd, join=None):
        name = 'host-restore-' + self.owner + '-' + kind
        label = 'ai-host-kit.restore=' + self.owner
        require(join is None or join in self.owned_containers, 'Only this drill’s isolated container network may be shared.')
        network = 'none' if join is None else 'container:' + join
        try:
            self.docker('create','--pull','never','--name',name,'--label',label,'--network',network,
                        '--memory','600m','--pids-limit','160','--cpus','2','--security-opt','no-new-privileges',
                        *opts,image,*cmd)
            identity = self.docker('inspect','--format','{{.Id}}',name).decode().strip()
            require(re.fullmatch('[0-9a-f]{64}',identity), 'Could not identify the new scratch container.')
            self.docker('start',identity)
            self.owned_containers.add(identity)
            yield identity
        finally:
            # Even a timed-out create may have succeeded. Find only this run's labelled container.
            ids = self.docker('ps','-aq','--no-trunc','--filter','name=^/'+name+'$','--filter','label='+label).decode().split()
            for item in ids:
                require(re.fullmatch('[0-9a-f]{64}',item), 'Could not identify a scratch container for cleanup.')
                self.docker('rm','-fv',item)
                self.owned_containers.discard(item)


class LocalServices:
    def __init__(self, scratch, pg, store, pair):
        self.scratch, self.pg, self.store = scratch, pg, store
        self.s3 = S3('http://127.0.0.1:9000','us-east-1',pair)

    def sql(self, db, sql):
        return self.scratch.docker('exec','-i',self.pg,'psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U','postgres',
                                   '-d',db, data=sql.encode()).strip()

    def restore(self, db, dump):
        self.sql('postgres','CREATE DATABASE '+db+';')
        self.scratch.docker('exec','-i',self.pg,'pg_restore','-U','postgres','--exit-on-error','--single-transaction',
                            '-d',db,data=dump)

    def object(self, method, bucket, key='', body=None, signed=True):
        request = self.s3.request(method,bucket,key,body=body)
        args = ['exec','-i',self.store,'curl','--disable','--noproxy','*','--silent','--max-time','15',
                '--max-filesize',str(8*MIB),'--write-out','\n%{http_code}','--request',method]
        if method == 'HEAD':
            args.extend(['--head','--output','/dev/null'])
        for name,value in request.header_items() if signed else []:
            args.extend(['--header',name+': '+value])
        if body is not None:
            args.extend(['--data-binary','@-'])
        reply, status = self.scratch.docker(*args,request.full_url,data=body).rsplit(b'\n',1)
        return int(status), reply


def expect_object(services, method, bucket, key='', body=None, expect=200, signed=True):
    status, data = services.object(method,bucket,key,body,signed)
    require(status == expect, 'The scratch object store returned an unexpected status.')
    return data


def wait_ready(services):
    for attempt in range(60):
        try:
            if services.scratch.docker('exec',services.pg,'pg_isready','-h','127.0.0.1','-U','postgres'):
                # A missing bucket confirms the authenticated S3 API is ready.
                if services.object('HEAD','scratch-readiness')[0] == 404:
                    return
        except Refused:
            pass
        time.sleep(0.5)
    raise Refused('A scratch service did not become ready.')


def verify_restores(services, m, dump, obj):
    schema, table = m['row_table'].split('.')
    relation = f'"{schema}"."{table}"'
    selector = f'WHERE "{m["row_key"]}"::text = \'{m["row_id"]}\''
    query = f"SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') FROM {relation} AS t {selector};"
    for db,bucket in [('trial','first-copy'),('recovered','recovered-copy')]:
        services.restore(db,dump)
        require(services.sql(db,query) == m['row_sha256'].encode(), 'The selected restored row differs from its export digest.')
        expect_object(services,'PUT',bucket)
        expect_object(services,'PUT',bucket,m['object_key'],body=obj)
        restored = expect_object(services,'GET',bucket,m['object_key'])
        require(digest(restored) == m['file_sha256'], 'The restored object differs from its export digest.')
        expect_object(services,'GET',bucket,m['object_key'],expect=403,signed=False)
        if db == 'trial':
            services.sql(db,f'DELETE FROM {relation} {selector};')
            require(services.sql(db,query) == b'', 'The selected row remained after the scratch deletion.')
            expect_object(services,'DELETE',bucket,m['object_key'],expect=204)
            expect_object(services,'GET',bucket,m['object_key'],expect=404)


def save(path, result):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(json.dumps(result, indent=2).encode()+b'\n')
            out.flush()
            os.fsync(out.fileno())
            os.link(temporary,path)
        finally:
            temporary.unlink(missing_ok=True)


def execute(folder, receipt):
    m,dump,obj = inputs(folder)
    require(not os.path.lexists(receipt), 'Use a new receipt path.')
    scratch = Scratch()
    start = time.monotonic()
    key = secrets.token_hex(20)
    password = secrets.token_hex(32)
    scratch.env.update(RUSTFS_ACCESS_KEY=key,RUSTFS_SECRET_KEY=password,POSTGRES_PASSWORD=secrets.token_hex(24))
    with ExitStack() as stack:
        pg = stack.enter_context(scratch.container('database', ['--tmpfs','/var/lib/postgresql/data:size=400m',
                                  '-e','POSTGRES_PASSWORD'], POSTGRES))
        s3 = stack.enter_context(scratch.container('objects', ['--tmpfs','/data:size=64m,uid=10001,gid=10001',
                                 '--tmpfs','/logs:size=8m,uid=10001,gid=10001','-e','RUSTFS_ACCESS_KEY','-e',
                                 'RUSTFS_SECRET_KEY','-e','RUSTFS_CONSOLE_ENABLE=false'], RUSTFS,'/data'))
        services = LocalServices(scratch,pg,s3,(key,password))
        wait_ready(services)
        services.sql('postgres','CREATE ROLE tool_app; CREATE ROLE tool_owner; CREATE ROLE tool_auth;')
        verify_restores(services,m,dump,obj)
    result = dict(scope='local-backup-export',tool=m['tool'],place=m['place'],result='passed',
                  dump_sha256=m['dump_sha256'],file_sha256=m['file_sha256'],row_sha256=m['row_sha256'],
                  at=datetime.now(timezone.utc).isoformat(),duration_seconds=round(time.monotonic()-start,3),
                  row_recovered=True,private_file_recovered=True)
    save(receipt,result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backup',type=Path,required=True)
    parser.add_argument('--receipt',type=Path,required=True)
    args = parser.parse_args()
    try:
        execute(args.backup,args.receipt)
    except Refused as exc:
        sys.exit('Restore rehearsal stopped: '+str(exc))
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        sys.exit('Could not complete the local restore rehearsal. Input and command output withheld.')
    print('Restored and verified the row and private file on separate scratch targets. Saved the elapsed time.')
