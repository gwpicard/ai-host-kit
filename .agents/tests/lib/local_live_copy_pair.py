"""Rehearse the same-server restore and candidate migration against a seeded disposable PostgreSQL."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--host-scripts',type=Path,default=ROOT/'.agents/skills/go-live/scripts')
parser.add_argument('--database-image',required=True)
args=parser.parse_args()
sys.path.insert(0,str(args.host_scripts.resolve()))
import live_copy_node as copy
import local_preview

context=local_preview.output(['docker','context','inspect','--format','{{.Endpoints.docker.Host}}'])
if not os.environ.get('DOCKER_HOST',context).startswith('unix:///'):
    raise SystemExit('Select a local Docker Engine for this disposable fixture.')
run=copy.run
name='ahk-live-copy-fixture-'+uuid4().hex[:12]
base=run(['docker','image','inspect','--format','{{.Id}}',args.database_image])
prior={'001.sql':hashlib.sha256(b'fixture-baseline').hexdigest()}
hashes=dict(prior,**{'002.sql':hashlib.sha256(b'fixture-next').hexdigest()})
pipeline="""#!/bin/sh
set -eu
[ "$1" = migrate ]
psql -w -X -q "$MIGRATION_DATABASE_URL" -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
DO $$BEGIN
  IF (SELECT value FROM public.notes) IS DISTINCT FROM 'fixture-row' THEN RAISE EXCEPTION 'missing original row'; END IF;
END$$;
ALTER TABLE public.notes ADD COLUMN migrated boolean NOT NULL DEFAULT true;
UPDATE public.notes SET value='changed-only-in-copy';
INSERT INTO private.schema_migrations VALUES ('002.sql','CHECKSUM');
COMMIT;
SQL
""".replace('CHECKSUM',hashes['002.sql'])
fixture=source=None
tags=[]
with tempfile.TemporaryDirectory() as work:
    folder=Path(work)
    def candidate(label, script):
        image=name+':'+label
        candidate_file=folder/label
        candidate_file.write_text(script)
        run(['docker','cp',str(candidate_file),fixture+':/candidate'])
        run(['docker','commit','--change','ENTRYPOINT ["/bin/sh","/candidate"]',fixture,image],timeout=300)
        tags.append(image)
        return run(['docker','image','inspect','--format','{{.Id}}',image])
    try:
        # Docker never pulls either image; there is no network on the source
        # and the copy/migrator have a separate, loopback-only network namespace.
        source=run(['docker','run','--name',name+'-source','--detach','--pull=never','--network=none',
                    '--read-only','--user','postgres','--env','PGHOST=/tmp','--tmpfs','/tmp:rw,mode=1777,size=64m',
                    '--tmpfs','/tmp/pg:rw,mode=1777,size=256m','--entrypoint','sh',base,'-c',local_preview.INIT])
        plan=dict(uuid=source,database='fixture_tool',auth=False,schedules=None,hashes=hashes,previous_hashes=prior)
        admin=copy.ScratchDatabase(dict(plan,database='postgres'))
        for wait in range(60):
            try:
                admin.sql('SELECT 1;')
                break
            except sp.CalledProcessError:
                if wait==59: raise
                time.sleep(0.25)
        admin.sql('CREATE DATABASE fixture_tool;')
        database=copy.ScratchDatabase(plan)
        database.provision(folder/'live-roles')
        database.sql("""SET ROLE tool_owner; CREATE SCHEMA private;
                    CREATE TABLE private.schema_migrations(name text,checksum text);
                    INSERT INTO private.schema_migrations VALUES ('001.sql','"""+prior['001.sql']+"""');
                    CREATE TABLE public.notes(value text); INSERT INTO public.notes VALUES ('fixture-row');""")
        fixture=run(['docker','create','--pull=never','--network=none','--entrypoint','sh',base,'-c','true'])
        good=candidate('good',pipeline)
        bad=candidate('failed',pipeline.replace('ALTER TABLE public.notes ADD COLUMN migrated','ALTER TABLE nonexistent ADD COLUMN migrated'))
        for image, ledger, wanted in ((good,prior,'passed'),(bad,prior,'failed'),(good,{'001.sql':'f'*64},'failed')):
            operation=hashlib.sha256(os.urandom(24)).hexdigest()
            result=copy.rehearse(dict(plan,operation=operation,image=image,previous_hashes=ledger),local_preview.INIT,source)
            assert result['rehearsal']==wanted,result
            if wanted=='passed':
                assert result['migrations']==2
            labels='org.ai-host-kit.live-copy='+operation
            assert not run(['docker','ps','-aq','--filter','label='+labels])
            assert database.sql('SELECT value FROM public.notes;')=='fixture-row'
            assert database.table('private.schema_migrations',['name','checksum'])==list(map(list,prior.items()))
            assert database.sql("SELECT count(*) FROM information_schema.columns WHERE table_name='notes' AND column_name='migrated';")=='0'
            print('Observed '+wanted+'; the fixture source row, schema and old ledger remained unchanged; scratch removed.',flush=True)
    finally:
        for cid in (fixture,source):
            if cid:
                run(['docker','rm','--force','--volumes',cid])
        for image in tags:
            run(['docker','image','rm',image])
print('Fresh same-server copies exercised data-dependent success, failed SQL and a mismatched baseline.')
