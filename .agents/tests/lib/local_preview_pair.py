"""Rehearse both released commands with two commits and a separate control database."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'.agents/skills/go-live/scripts'))
import local_preview as preview

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--reader',required=True, type=Path)
parser.add_argument('--host-scripts',type=Path, default=ROOT/'.agents/skills/go-live/scripts')
parser.add_argument('--database-image',required=True)
args = parser.parse_args()
endpoint = os.environ.get('DOCKER_HOST') or preview.output(['docker','context','inspect','--format','{{.Endpoints.docker.Host}}'])
assert endpoint.startswith('unix:///')
docker = ['docker','--host',endpoint]
base = preview.output(docker+['image','inspect','--format','{{.Id}}',args.database_image])
name = 'preview-proof-'+uuid4().hex[:12]
entry = '''#!/bin/sh
set -eu
case "$1" in
migrate)
  psql -w -X -v ON_ERROR_STOP=1 "$MIGRATION_DATABASE_URL" -f /app/db/migrations/001_records.sql >/dev/null
  digest=$(sha256sum /app/db/migrations/001_records.sql | cut -d' ' -f1)
  psql -w -X -v ON_ERROR_STOP=1 "$MIGRATION_DATABASE_URL" -c "CREATE SCHEMA private;
    CREATE TABLE private.schema_migrations(name text, checksum text);
    INSERT INTO private.schema_migrations VALUES ('001_records.sql','$digest');" >/dev/null ;;
web) exec busybox nc -lk -p "$PORT" -e /app/site/cgi-bin/health ;;
*) exit 42 ;;
esac
'''
health = '''#!/bin/sh
while IFS= read -r line; do [ "$line" = "$(printf '\\r')" ] && break; done
value=$(psql "$DATABASE_URL" -w -X -qAt -c 'SELECT value FROM preview_marker' 2>/dev/null)
if test "$value" = preview; then
  body=$(printf '{"status":"ok","database":"ok","jobs":"ok","commit":"%s"}' "$SOURCE_COMMIT")
else
  body='{"status":"unhealthy","database":"unavailable","jobs":"unknown"}'
fi
printf 'HTTP/1.0 200 OK\\r\\nContent-Type: application/json\\r\\nContent-Length: %s\\r\\n\\r\\n%s' "${#body}" "$body"
'''
def cli(cmd, code=0, **kwargs):
    r = sp.run([str(s) for s in cmd],capture_output=True,check=False,text=True,timeout=kwargs.pop("timeout",140),**kwargs)
    if r.returncode != code:
        raise AssertionError(f'{Path(str(cmd[0])).name} {cmd[1]} exited {r.returncode}, expected {code}: {r.stdout[:200]} {r.stderr[:300]}')
    return r.stdout.strip()

with tempfile.TemporaryDirectory() as work:
    private = Path(work).resolve()
    root = private/'project'
    root.mkdir()
    def git(*args):
        return cli(['git','-C',root,*args])
    git('init','-b','main')
    git('config','user.name','Local preview proof')
    git('config','user.email','proof@example.invalid')
    fixtures = ROOT/'.agents/tests/fixtures/contracts'
    handover = json.loads((fixtures/'handover/valid.json').read_text())
    for key in ('files','jobs','email'):
        handover.pop(key,None)
    handover['sign_in']={'staff':None,'outsiders':'none'}
    handover['postgres'].pop('sign_in',None)
    handover['postgres']['roles'].pop('auth',None)
    handover['processes']['worker']=None
    handover['health'].update(path='/cgi-bin/health',checks=['database'])
    handover['config']=[{'name':n,'kind':'secret','source':'host','phase':'runtime'} for n in ('DATABASE_URL','MIGRATION_DATABASE_URL')]
    (root/'hosting').mkdir()
    (root/'hosting/handover.json').write_text(json.dumps(handover))
    preview.tool_request.host_fit.handover(root/'hosting/handover.json')
    shutil.copyfile(fixtures/'host-record/valid.json',root/'hosting/host-record.json')
    (root/'Dockerfile').write_text(f'FROM {args.database_image}\nCOPY . /app\nENTRYPOINT ["/app/entry.sh"]\n')
    (root/'entry.sh').write_text(entry)
    (root/'entry.sh').chmod(0o755)
    cgi = root/'site/cgi-bin/health'
    cgi.parent.mkdir(parents=True)
    cgi.write_text(health)
    cgi.chmod(0o755)
    sql=root/'db/migrations/001_records.sql'
    sql.parent.mkdir(parents=True)
    sql.write_text("CREATE TABLE preview_marker(value text); INSERT INTO preview_marker VALUES ('preview'); GRANT USAGE ON SCHEMA public TO tool_app; GRANT SELECT ON preview_marker TO tool_app;\n")
    git('add','.')
    git('commit','-m','Initial fixture with a private database')
    control_commit=git('rev-parse','HEAD')
    git('switch','-c','feature/preview')
    (root/'revision').write_text('second release\n')
    git('add','revision')
    git('commit','-m','Preview a different revision')
    commit=git('rev-parse','HEAD')
    assert control_commit!=commit
    tags=[]
    control=None
    exchanges=[]
    def build(revision):
        source=sp.check_output(['git','-C',root,'archive','--format=tar',revision])
        context=hashlib.sha256(source).hexdigest()
        tag=name+':'+revision[:12]
        # Assemble the fixture directly from the same Git archive on the local daemon.
        # The base is already installed. No builder or registry participates.
        container=cli(docker+['create','--pull=never','--network=none',
                      '--label','org.opencontainers.image.revision='+revision,
                      '--label','org.ai-host-kit.context='+context,'--entrypoint','/app/entry.sh',base])
        try:
            nested=sp.check_output(['git','-C',root,'archive','--format=tar','--prefix=app/',revision])
            sp.run(docker+['cp','-',container+':/'],input=nested,check=True,stdout=sp.DEVNULL,timeout=30)
            cli(docker+['commit',container,tag],timeout=600)
        finally:
            cli(docker+['rm','--volumes',container])
        tags.append(tag)
        return cli(docker+['image','inspect','--format','{{.Id}}',tag])
    def prepare(action,commit,branch=None,migration=True):
        return cli(['node',args.reader,'prepare-'+action,root,*([branch] if branch else []),commit,str(migration).lower()])
    def start(ex,image,code=0):
        exchanges.append(ex)
        command = [sys.executable,args.host_scripts/'local_preview.py','start','--project',root,'--exchange',ex,
                   '--image',image,'--database-image',base]
        try:
            cli(command,code)
        except AssertionError:
            evidence_path=root/ex/'evidence.json'
            if evidence_path.exists():
                evidence=json.loads(evidence_path.read_text())
                print({key:evidence.get(key) for key in ('status','rehearsal','migrations','loopback_port','running_commit')},flush=True)
            raise
        return json.loads(cli(['node',args.reader,'read-preview',root,ex],code))
    def close(ex):
        cli([sys.executable,args.host_scripts/'local_preview.py','close','--project',root,'--exchange',ex])
        assert json.loads((root/ex/'closed.json').read_text())['closed']
    def held(commit,ex,reason,migration=True):
        release=prepare('release',commit,migration=migration)
        cli([sys.executable,args.host_scripts/'release_check.py','--project',root,'--exchange',release,'--preview',ex],3)
        seen=json.loads(cli(['node',args.reader,'read-release',root,release],3))
        assert seen['status']=='held' and seen['reason']==reason
    def control_sql(query):
        return cli(docker+['exec','-i',control,'psql','-X','-qAt','-v','ON_ERROR_STOP=1','-h','/tmp','-U','postgres','-c',query])
    try:
        # The control carries its own sentinel and never joins a preview network.
        control=cli(docker+['run','-d','--pull=never','--network','none','--user','postgres','--name',name+'-control',
                    '--tmpfs','/tmp:rw,mode=1777,size=64m','--tmpfs','/tmp/pg:rw,mode=1777,size=256m',
                    '--read-only','--entrypoint','sh',base,'-c',preview.INIT])
        for attempt in range(60):
            try:
                control_sql("CREATE TABLE control_marker(value text); INSERT INTO control_marker VALUES ('original');")
                break
            except AssertionError:
                if attempt==59: raise
                time.sleep(0.25)
        print('Control database ready. Assembling the preview revision.',flush=True)
        image=build(commit)
        ex=prepare('preview',commit,'feature/preview')
        print('Reading the isolated preview through the two kit commands.',flush=True)
        seen=start(ex,image)
        assert seen['rehearsal']=='passed' and seen['commit']==commit
        port=int(seen['address'].split(':')[-1])
        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
        conn.request('GET','/cgi-bin/health')
        assert json.load(conn.getresponse())['commit']==commit
        conn.close()
        resource='ahk-preview-'+Path(ex).name
        assert cli(docker+['network','inspect','--format','{{.Internal}}',resource])=='true'
        assert cli(docker+['port',resource+'-db'])==''
        assert cli(docker+['port',resource+'-web'])==''
        assert cli(docker+['network','inspect','--format','{{len .Containers}}',resource+'-ingress'])=='1'
        assert cli(docker+['port',resource+'-ingress','8080/tcp']) == '127.0.0.1:'+str(port)
        intact="SELECT value, to_regclass('public.preview_marker') IS NULL FROM control_marker;"
        assert control_sql(intact)=='original|t'
        held(commit,ex,'rehearsal-could-not-check')
        second=prepare('preview',commit,'feature/preview')
        assert json.loads(cli(['node',args.reader,root/second/'request.json',root/ex/'response.json'],1))['read']=='refused'
        close(ex)
        close(ex)
        assert json.loads(cli(['node',args.reader,'read-preview',root,ex],1))['read']=='refused'
        print('Checking unavailable and failed rehearsals.',flush=True)
        missing=start(second,'sha256:'+'1'*64,2)
        assert missing['rehearsal']=='could-not-check'
        held(commit,second,'rehearsal-could-not-check')
        git('switch','-c','feature/broken')
        sql.write_text('CREATE TABLE broken(;\n')
        git('add','db/migrations/001_records.sql')
        git('commit','-m','Exercise a failed migration')
        broken=git('rev-parse','HEAD')
        bad=prepare('preview',broken,'feature/broken')
        assert start(bad,build(broken),1)['rehearsal']=='failed'
        held(broken,bad,'rehearsal-failed')
        held(broken,ex,'rehearsal-could-not-check')
        assert control_sql(intact)=='original|t'
        print('Two Git revisions, separate PostgreSQL databases, the loopback preview, commit and migration evidence, three held releases, mixed-invocation refusal and repeatable cleanup passed.')
    finally:
        for ex in exchanges:
            close(ex)
            engine=preview.Preview(root,root/ex)
            for kind in ('container','network'):
                assert not engine.cmd(kind,'ls',*(['--all'] if kind=='container' else []),'--quiet','--filter','label='+engine.label)
        if control: cli(docker+['rm','--force','--volumes',control])
        for tag in tags: cli(docker+['image','rm',tag])
