"""Rehearse one migration on a fresh same-server PostgreSQL copy. Return counts only."""
from pathlib import Path
import re
import fcntl
import json
import ipaddress
import os
import subprocess
import tempfile
import time

import migration_node as node

MAX_DATABASE = 128 * 1024 * 1024
ID = re.compile(r'[0-9a-f]{64}')


def run(argv, *, data=None, timeout=30):
    return subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, timeout=timeout, check=True).stdout.strip()


class ScratchDatabase(node.Database):
    def sql(self, query):
        return run(['docker','exec','-i',self.uuid,'psql','-X','-qAt','-w','-v','ON_ERROR_STOP=1',
                    '-h','/tmp','-U','postgres','-d',self.name],data=query)


def copy_database(source, scratch, name):
    # The archive travels only between these two Docker processes on this machine.
    # No archive, row, role password or SQL error is saved to a file or the SSH reply.
    source_command = ['docker','exec','-e','PGOPTIONS=-c default_transaction_read_only=on',
                      source,'pg_dump','--no-password','--format=custom','--lock-wait-timeout=5s','-U','postgres','-d',name]
    dest_command = ['docker','exec','-i',scratch,'pg_restore','--exit-on-error','--create',
                    '--no-password','-h','/tmp','-U','postgres','-d','postgres']
    with subprocess.Popen(source_command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL) as export:
        try:
            restored = subprocess.run(dest_command,stdin=export.stdout,stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL,timeout=100)
        finally:
            export.stdout.close()
            try:
                dumped = export.wait(timeout=5)
            except subprocess.TimeoutExpired:
                export.kill()
                export.wait()
                raise
        if dumped or restored.returncode:
            raise ValueError('The consistent read-only export or isolated restore did not finish.')


def clean(label, name):
    select=['docker','ps','-aq','--no-trunc','--filter','label='+label]
    owned={}
    for cid in run(select).splitlines():
        if not ID.fullmatch(cid):
            raise ValueError('The scratch ownership check failed.')
        found=run(['docker','inspect','--format','{{.Name}}',cid])
        if found not in ('/'+name+'-db','/'+name+'-migrate'):
            raise ValueError('The scratch ownership check failed.')
        owned[found]=cid
    for role in ('migrate','db'):
        cid=owned.get('/'+name+'-'+role)
        if cid:
            run(['docker','rm','--force','--volumes',cid])
    if run(select):
        raise ValueError('The scratch containers could not be removed.')


def locked(operation):
    if not ID.fullmatch(operation):
        raise ValueError('Invalid rehearsal identity.')
    # The handle also serializes an explicit cleanup after an SSH disconnect.
    path='/run/lock/ai-host-kit-live-copy'
    fd=os.open(path,os.O_NOFOLLOW|os.O_CREAT|os.O_RDWR,0o600)
    handle=os.fdopen(fd,'r+')
    try:
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise
    return handle


def attachment_observed(t):
    # Older verified receipts predate database_uuid. Match both running role
    # container addresses to current PostgreSQL connections without reading SQL
    # text, environment settings, connection URLs or role credentials.
    live=node.Database(t)
    attachment,_=live.inspect()
    if attachment!=t['attachment'] or not re.fullmatch('[a-z0-9]{1,64}',t['active_service']):
        return False
    addresses=[]
    for role in ('web','worker'):
        container=role+'-'+t['active_service']
        fmt='{{.Image}} {{.State.Running}} {{index .Config.Labels "com.docker.compose.service"}}'
        if run(['docker','inspect','--type','container','--format',fmt,container]).split()!=[t['active_image'],'true',role]:
            return False
        networks=json.loads(run(['docker','inspect','--type','container','--format','{{json .NetworkSettings.Networks}}',container]))
        shared=[n['IPAddress'] for n in networks.values() if n['NetworkID']==attachment['network']]
        if len(shared)!=1:
            return False
        addresses.append(str(ipaddress.IPv4Address(shared[0])))
    if len(set(addresses))!=2:
        return False
    values=','.join("'"+address+"'::inet" for address in addresses)
    query=("SELECT count(DISTINCT client_addr)=2 FROM pg_catalog.pg_stat_activity "
           "WHERE datname=current_database() AND usename='tool_app' AND client_addr IN ("+values+");")
    return live.sql(query)=='t'


def execute(t, init):
    live = node.Database(t)
    attachment, _ = live.inspect()
    if attachment != t['attachment']:
        raise ValueError('The live database identity changed.')
    with locked(t['operation']):
        return rehearse(t,init,attachment['container'])


def rehearse(t, init, source):
    label = 'org.ai-host-kit.live-copy='+t['operation']
    if not ID.fullmatch(t['operation']) or not ID.fullmatch(source):
        raise ValueError('Invalid rehearsal identity.')
    name = 'ahk-live-copy-'+t['operation'][:24]
    live = node.Database(dict(t,uuid=source))
    if live.name in ('postgres','template0','template1'):
        raise ValueError('Select the tool’s own database.')
    if int(live.sql('SELECT pg_database_size(current_database());')) > MAX_DATABASE:
        raise ValueError('This database exceeds the bounded rehearsal recipe.')
    pg_image = run(['docker','inspect','--format','{{.Image}}',source])
    if not re.fullmatch('sha256:[0-9a-f]{64}',pg_image):
        raise ValueError('The source database image could not be identified.')
    def image_volumes(image):
        return json.loads(run(['docker','image','inspect','--format','{{json .Config.Volumes}}',image])) or {}
    pg_data='/var/lib/postgresql/data'
    candidate_volumes=image_volumes(t['image'])
    if set(image_volumes(pg_image))-{pg_data} or set(candidate_volumes)-{pg_data}:
        raise ValueError('This image declares an unsupported persistent volume.')
    if run(['docker','ps','-aq','--filter','label='+label]):
        raise ValueError('This invocation already has scratch containers.')
    create = ['docker','run','--detach','--pull=never','--label',label,'--read-only','--cap-drop=ALL',
              '--security-opt=no-new-privileges','--log-driver','none','--memory=768m','--pids-limit=128','--cpus=1']
    try:
        db_id = run(create+['--name',name+'-db','--network=none','--user','postgres',
                    '--tmpfs','/tmp:rw,mode=1777,size=64m','--tmpfs','/tmp/pg:rw,mode=1777,size=384m',
                    '--tmpfs',pg_data+':rw,size=4m',
                    '--entrypoint','sh',pg_image,'-c',init])
        if not ID.fullmatch(db_id) or db_id==source:
            raise ValueError('The scratch database was not distinct.')
        admin = ScratchDatabase(dict(t,uuid=db_id,database='postgres'))
        for attempt in range(60):
            try:
                if int(admin.sql('SHOW server_version_num;')) // 10000 != 17:
                    raise ValueError('The rehearsal requires PostgreSQL 17.')
                break
            except subprocess.CalledProcessError:
                if attempt==59:
                    raise
                time.sleep(0.25)
        database = ScratchDatabase(dict(t,uuid=db_id))
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            store = folder/'roles'
            # Global roles are created on the maintenance connection before
            # pg_restore creates the tool database. Bind their verification
            # record to the restored tool database from the start.
            admin.provision(store,verification_target=database.fingerprint())
            copy_database(source,db_id,database.name)
            # Restoring with --create keeps database ownership, grants, encoding,
            # locale and database settings. Refuse an environment mismatch before
            # running the candidate. Keep all observed values on this server.
            metadata = """SELECT json_build_array(current_setting('server_version_num'),
                pg_encoding_to_char(d.encoding),d.datcollate,d.datctype,d.datlocprovider,
                to_jsonb(d)->'datlocale',d.datcollversion,current_setting('TimeZone'),
                current_setting('default_table_access_method'),current_setting('standard_conforming_strings'))
                FROM pg_catalog.pg_database d WHERE d.datname=current_database();"""
            if database.sql(metadata)!=live.sql(metadata):
                raise ValueError('The restored database environment differs from the current source.')
            prior = database.table('private.schema_migrations',['name','checksum'])
            if (not prior or dict(prior)!=t['previous_hashes'] or len(dict(prior))!=len(prior)
                    or any(t['hashes'].get(name)!=checksum for name,checksum in prior)
                    or len(prior)>=len(t['hashes'])):
                return {'rehearsal':'failed'}
            # Pass only the fresh copy's restricted account into the candidate.
            settings = folder/'migration.env'
            node.put(settings,'MIGRATION_DATABASE_URL=postgresql://tool_owner:'+
                                node.private_file(store/'tool_owner')+'@127.0.0.1:5432/'+database.name)
            cid = run(create+['--name',name+'-migrate','--network=container:'+db_id,
                              '--env-file',str(settings),*(['--tmpfs',pg_data+':rw,size=4m'] if candidate_volumes else []),
                              t['image'],'migrate'])
            if run(['docker','wait',cid],timeout=75)!='0':
                return {'rehearsal':'failed'}
            try:
                counts=database.verify(store)
            except node.MigrationRefused:
                return {'rehearsal':'failed'}
            return dict(rehearsal='passed',migrations=counts['migrations'])
    finally:
        clean(label,name)
