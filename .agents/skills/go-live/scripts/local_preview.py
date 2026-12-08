"""Start or close one isolated project preview using a local Docker Engine."""
import argparse
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import stat
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'check-live/scripts'))
import tool_request
from tool_health import inspect_observation, MAX_BYTES
import migrate
from pull_request import pull_state
import migration_node as node

# The administrator connects only on the private Unix socket inside this database container.
INIT = """set -eu
umask 077
head -c 48 /dev/urandom | base64 > /tmp/pg/admin
initdb -D /tmp/pg/data -U postgres --pwfile=/tmp/pg/admin --auth-local=trust --auth-host=scram-sha-256 --no-locale >/dev/null
rm /tmp/pg/admin
printf '%s\n' 'host postgres tool_owner,tool_app 0.0.0.0/0 scram-sha-256' >> /tmp/pg/data/pg_hba.conf
exec postgres -D /tmp/pg/data -k /tmp -c listen_addresses='*' -c logging_collector=off
"""
# Only this fixed-destination relay joins the port-publishing network. The
# application and database keep their private network and cannot dial out.
RELAY = """set -eu
printf '%s\\n' '#!/bin/sh' 'exec busybox nc "$PREVIEW_WEB" "$PREVIEW_PORT"' > /tmp/forward
chmod 700 /tmp/forward
exec busybox nc -lk -p 8080 -e /tmp/forward
"""
IMAGE = re.compile(r'sha256:[a-f0-9]{64}')
FULL_ID = re.compile(r'[a-f0-9]{64}')


class WrongTarget(ValueError):
    pass


def output(args, **kw):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                          text=True, timeout=kw.pop('timeout', 15), **kw).stdout.strip()


class Preview:
    def __init__(self, root, folder):
        endpoint = os.environ.get('DOCKER_HOST') or output(['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'])
        if not endpoint.startswith('unix:///'):
            raise ValueError('Select a local Docker socket.')
        self.cli = ['docker', '--host', endpoint]
        self.name = 'ahk-preview-' + folder.name
        self.label = 'org.ai-host-kit.preview=' + hashlib.sha256((str(root)+'/'+folder.name).encode()).hexdigest()

    def cmd(self, *args, **kw):
        return output(self.cli + list(args), **kw)

    def start(self, role, *args, network=None):
        return self.cmd('run','--detach','--pull=never','--name',self.name+'-'+role,'--label',self.label,
                        '--network',network or self.name,'--cap-drop=ALL','--security-opt=no-new-privileges',
                        '--read-only','--log-driver','none','--pids-limit','128','--memory','512m','--cpus','1',*args)

    def close(self):
        # Enumerate by invocation and project label. A reused name never selects a foreign resource.
        for kind in ('container','network'):
            ids = self.cmd(kind,'ls',*(['--all'] if kind == 'container' else []),'--quiet','--no-trunc',
                           '--filter','label='+self.label).splitlines()
            for id in ids:
                if not FULL_ID.fullmatch(id):
                    raise ValueError('Unexpected Docker resource identity.')
                name = self.cmd(kind,'inspect','--format','{{.Name}}',id).lstrip('/')
                owned = {self.name+'-'+role for role in ('db','migrate','web','worker','ingress')} if kind == 'container' else {self.name,self.name+'-ingress'}
                if name not in owned:
                    raise ValueError('The Docker label matches an unexpected resource.')
                if kind == 'container':
                    self.cmd('container','rm','--force','--volumes',id)
                else:
                    self.cmd('network','rm',id)
        return True

    def check_images(self, image, db_image, commit, context):
        for value in (image, db_image):
            if not IMAGE.fullmatch(value):
                raise ValueError('Supply immutable local image IDs.')
        if self.cmd('image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}} '
                    '{{index .Config.Labels "org.ai-host-kit.context"}}',image).split() != [commit,context]:
            raise WrongTarget()
        self.cmd('image','inspect','--format','{{.Id}}',db_image)


class PreviewDatabase(node.Database):
    def __init__(self, engine, plan):
        super().__init__(plan)
        self.engine = engine

    def sql(self, query):
        return self.engine.cmd('exec','-i',self.uuid,'psql','-X','-qAt','-w','-v','ON_ERROR_STOP=1',
                               '-h','/tmp','-U','postgres','-d',self.name,input=query)


def env_file(folder, name, values):
    path = folder / name
    with path.open('x') as out:
        for key, value in values.items():
            out.write(key+'='+value+'\n')
    return str(path)


def observe(port, path, commit, *, worker_required):
    deadline = time.monotonic() + 30
    last_status = 2
    while True:
        connection = http.client.HTTPConnection('127.0.0.1',port,timeout=2)
        try:
            connection.request('GET',path)
            response = connection.getresponse()
            body = response.read(MAX_BYTES+1)
            last_status = 2
            if len(body) <= MAX_BYTES:
                code, _, running = inspect_observation(response.status,body,commit,worker_required=worker_required)
                last_status = code
                if code == 0 or (running is not None and running != commit):
                    return code, running
        except (OSError,http.client.HTTPException):
            last_status = 2
        finally:
            connection.close()
        if time.monotonic() >= deadline:
            return last_status, None
        time.sleep(0.5)


def local_run(root, folder, request, handover, image, db_image):
    if handover.get('outside_services'):
        raise ValueError('Previews are off for Supabase projects.')
    commit, branch = request['commit'], request['branch']
    ref = 'refs/heads/'+branch
    output(['git','-C',str(root),'check-ref-format',ref])
    if output(['git','-C',str(root),'rev-parse','--verify',ref+'^{commit}']) != commit:
        raise WrongTarget()
    committed, target = migrate.committed_inputs(root,commit)
    # A preview must not inherit production configuration, storage, mail, directory or external services.
    names = {field['name'] for field in committed['config']}
    if (committed != handover or not committed['previews']['wanted'] or committed.get('files')
            or committed.get('email') or target['auth'] or committed['postgres']['extensions']
            or not names.issubset({'DATABASE_URL','MIGRATION_DATABASE_URL','SOURCE_COMMIT','PORT','JOBS_MODE'})
            or committed['processes']['web']['command'] != 'web'
            or (committed['processes'].get('worker') or {}).get('command') not in (None,'worker')):
        raise ValueError('The preview needs services outside this local recipe.')
    engine = Preview(root,folder)
    engine.check_images(image,db_image,commit,target['context'])
    rehearsal = 'could-not-check' if request['migration'] else 'not-needed'
    details = dict(branch=branch, loopback_port=None, running_commit=None, migrations=None)
    if (folder/'closed.json').exists():
        raise ValueError('This preview was closed.')
    tool_request.publish(folder/'preview-attempt.json', {'id':folder.name,'commit':commit})
    keep = False
    try:
        # Docker refuses collisions. The label also recovers resources created before an interrupted response.
        engine.cmd('network','create','--internal','--label',engine.label,engine.name)
        db_id = engine.start('db','--tmpfs','/tmp/pg:rw,mode=1777,size=256m','--tmpfs','/tmp:rw,mode=1777,size=64m',
                             '--user','postgres','--network-alias','preview-db','--entrypoint','sh',db_image,'-c',INIT)
        database = PreviewDatabase(engine,dict(target,uuid=db_id,database='postgres'))
        for attempt in range(60):
            try:
                major = int(database.sql('SHOW server_version_num;')) // 10000
                break
            except subprocess.CalledProcessError:
                if attempt == 59:
                    raise
                time.sleep(0.25)
        if major < committed['postgres']['min_major']:
            raise WrongTarget()
        database.empty()
        with tempfile.TemporaryDirectory() as work:
            private = Path(work)
            store = private/'roles'
            database.provision(store)
            def url(role):
                return 'postgresql://'+role+':'+node.private_file(store/role)+'@preview-db:5432/postgres'
            migration_env = env_file(private,'migrate.env',{'MIGRATION_DATABASE_URL':url('tool_owner')})
            migration = engine.start('migrate','--env-file',migration_env,image,'migrate')
            if engine.cmd('wait',migration,timeout=75) != '0':
                return 'failed', ('failed' if request['migration'] else 'not-needed'), details
            try:
                counts = database.verify(store)
            except (node.MigrationRefused, subprocess.CalledProcessError):
                return 'failed', ('failed' if request['migration'] else 'not-needed'), details
            rehearsal = 'passed' if request['migration'] else 'not-needed'
            details['migrations'] = counts['migrations']
            port = committed['processes']['web']['port']
            runtime = env_file(private,'runtime.env',{'DATABASE_URL':url('tool_app'),'SOURCE_COMMIT':commit,'PORT':str(port)})
            if committed['processes'].get('worker'):
                engine.start('worker','--env-file',runtime,image,'worker')
            engine.start('web','--env-file',runtime,image,'web')
            ingress_network = engine.name+'-ingress'
            engine.cmd('network','create','--label',engine.label,ingress_network)
            relay = engine.start('ingress','--network',engine.name,
                                 '--publish','127.0.0.1::8080','--user','65534:65534',
                                 '--tmpfs','/tmp:rw,exec,mode=1777,size=1m','--env','PREVIEW_WEB='+engine.name+'-web',
                                 '--env','PREVIEW_PORT='+str(port),'--entrypoint','sh',db_image,'-c',RELAY,
                                 network=ingress_network)
            binding = engine.cmd('port',relay,'8080/tcp')
            match = re.fullmatch(r'127\.0\.0\.1:([1-9][0-9]{0,4})',binding)
            if not match:
                raise ValueError('Docker did not publish the preview on loopback.')
            mapped = int(match[1])
            code, running = observe(mapped,committed['health']['path'],commit,
                                    worker_required='worker' in committed['health']['checks'])
            if code:
                return ('failed' if code == 1 else 'could-not-check'), rehearsal, details
            details.update(loopback_port=mapped, running_commit=running)
            keep = True
            return 'passed', rehearsal, details
    finally:
        if not keep:
            engine.close()


def track_pull(root, folder, request, number):
    repo, pull = pull_state(root,number)
    if pull['state'] != 'OPEN' or pull['headRefOid'] != request['commit'] or pull['headRefName'] != request['branch']:
        raise ValueError('The open pull request does not match the preview branch and commit.')
    tool_request.publish(folder/'pull-request.json',dict(id=pull['id'],number=number,repo=repo,commit=request['commit']))


def run(project, exchange, image, db_image, pull_number=None):
    retained = None
    def operation(root, folder, request, handover, record):
        nonlocal retained
        details = dict(branch=request['branch'], loopback_port=None, running_commit=None, migrations=None)
        rehearsal = 'could-not-check' if request['migration'] else 'not-needed'
        try:
            if pull_number is not None:
                track_pull(root,folder,request,pull_number)
            status, rehearsal, details = local_run(root,folder,request,handover,image,db_image)
        except WrongTarget:
            status = 'failed'
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, node.MigrationRefused):
            status = 'could-not-check'
        ref = exchange+'/evidence.json'
        result = dict(action='preview',status=status,commit=request['commit'],migration=request['migration'],
                      evidence=ref,rehearsal=dict(status=rehearsal,evidence=ref))
        if status == 'passed':
            retained = (root, folder)
            result['location'] = ref
        return result, details
    try:
        return tool_request.answer(project,exchange,action='preview',operation=operation)
    except BaseException:
        if retained is not None:
            Preview(*retained).close()
        raise


def close(project, exchange, *, if_finished=False):
    root = project.resolve(strict=True)
    if not re.fullmatch(re.escape(tool_request.PREFIX)+tool_request.UUID,exchange):
        raise ValueError('Select a prepared preview.')
    folder = root/exchange
    if folder.resolve(strict=True) != folder:
        raise ValueError('The exchange is redirected.')
    lock = os.open(folder,os.O_RDONLY)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ('invocation.json','request.json'):
            path = folder / name
            if path.resolve(strict=True) != path:
                raise ValueError('The preview files are redirected.')
        invocation = tool_request.host_fit.rv.read_json(folder/'invocation.json')
        raw = (folder/'request.json').read_bytes()
        request = json.loads(raw)
        if (invocation['id'] != folder.name or invocation['request_sha256'] != hashlib.sha256(raw).hexdigest()
                or request['action'] != 'preview'):
            raise ValueError('The exchange is not a matching preview.')
        if if_finished:
            path = folder/'pull-request.json'
            if path.resolve(strict=True) != path:
                raise ValueError('Select the original pull request binding.')
            tracked = tool_request.host_fit.rv.read_json(path)
            repo, pull = pull_state(root,tracked['number'])
            if repo != tracked['repo'] or pull['id'] != tracked['id'] or tracked['commit'] != request['commit']:
                raise ValueError('The pull request identity has changed.')
            if pull['state'] == 'OPEN' and pull['headRefOid'] == tracked['commit']:
                return False
        Preview(root,folder).close()
        if not (folder/'closed.json').exists():
            tool_request.publish(folder/'closed.json',{'id':folder.name,'closed':True})
        return True
    finally:
        os.close(lock)


def watch(project, exchange):
    # A filesystem lock disappears with the process. A restarted watcher
    # resumes the same invocation, and a second watcher exits immediately.
    root = project.resolve(strict=True)
    if not re.fullmatch(re.escape(tool_request.PREFIX)+tool_request.UUID, exchange):
        raise ValueError('Select a prepared preview.')
    folder = root/exchange
    tracking = folder/'pull-request.json'
    if tracking.resolve(strict=True) != tracking or not tracking.is_file():
        raise ValueError('Select a tracked local pull request preview.')
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(folder/'watch.lock',flags,0o600),'r+') as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError('The preview watcher lock must be a regular file.')
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        while not (folder/'closed.json').exists():
            try:
                if close(root,exchange,if_finished=True):
                    return
            except (OSError,ValueError,KeyError,subprocess.SubprocessError):
                if not folder.exists():
                    # The review worktree was removed while this watcher held
                    # the original identity. Its labelled local services can
                    # still be retired without the exchange files.
                    try:
                        Preview(root,folder).close()
                        return
                    except (OSError,ValueError,subprocess.SubprocessError):
                        pass
            time.sleep(60)


def start_watcher(project, exchange):
    subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'watch','--project',str(project.resolve()),
                      '--exchange',exchange],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL,start_new_session=True)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['start','close','close-if-finished','watch'])
    parser.add_argument('--project',required=True,type=Path)
    parser.add_argument('--exchange',required=True)
    parser.add_argument('--pull-request',type=int)
    parser.add_argument('--image')
    parser.add_argument('--database-image')
    args = parser.parse_args()
    try:
        if args.stage == 'watch':
            watch(args.project,args.exchange)
        elif args.stage != 'start':
            closed = close(args.project,args.exchange,if_finished=args.stage=='close-if-finished')
            print('Closed the local preview.' if closed else 'The pull request is still open at this commit.')
        else:
            code, summary = run(args.project,args.exchange,args.image,args.database_image,args.pull_request)
            if code == 0 and args.pull_request is not None:
                try:
                    start_watcher(args.project,args.exchange)
                except OSError:
                    close(args.project,args.exchange)
                    raise
            print(summary)
            sys.exit(code)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        sys.exit('Could not complete the local preview. Inspect the invocation and close any remaining resources.')
