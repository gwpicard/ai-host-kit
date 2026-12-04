"""Remote half of migrate.py. Its only output is the verified counts or a preflight result."""
import base64
import contextlib
import fcntl
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import urllib.request


class MigrationRefused(ValueError):
    def __init__(self, code):
        self.code = code


def require(condition, code=40):
    if not condition:
        raise MigrationRefused(code)


def run(argv, data=None, timeout=30):
    return subprocess.run(argv, input=data, capture_output=True, check=True, text=True,
                          timeout=timeout).stdout.strip()


def scram(password, salt, rounds=4096):
    salted = hashlib.pbkdf2_hmac('sha256', password.encode('ascii'), salt, rounds)
    stored = hashlib.sha256(hmac.digest(salted, b'Client Key', 'sha256')).digest()
    server = hmac.digest(salted, b'Server Key', 'sha256')
    def enc(value):
        return base64.b64encode(value).decode('ascii')
    return f'SCRAM-SHA-256${rounds}:{enc(salt)}${enc(stored)}:{enc(server)}'


def private_file(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'r') as src:
        info = os.fstat(src.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_mode & 0o077 == 0 and info.st_uid == os.geteuid()
                and info.st_size < 4096)
        return src.read().strip()


def put(path, text):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
        out.write(text+'\n')
        out.flush()
        os.fsync(out.fileno())


class Database:
    def __init__(self, plan):
        self.plan = plan
        self.uuid = plan['uuid']
        self.sql_container = self.uuid
        self.name = plan['database']
        require(re.fullmatch(r'[A-Za-z0-9-]{1,64}', self.uuid) and re.fullmatch(r'[a-z][a-z0-9_]{0,62}', self.name))
        self.roles = ['tool_owner','tool_app'] + (['tool_auth'] if plan['auth'] else [])
        self.members = ','.join("'"+r+"'" for r in self.roles)

    def sql(self, query):
        return run(['docker', 'exec', '-i', self.sql_container, 'psql', '-X', '-w', '-qAt',
                    '-v', 'ON_ERROR_STOP=1', '-U', 'postgres', '-d', self.name], query)

    def inspect(self):
        plan = self.plan
        metadata = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with metadata.open('http://169.254.169.254/hetzner/v1/metadata/instance-id', timeout=5) as response:
            require(response.read(64).decode('ascii').strip() == plan['server'])
        labels = '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.ai-host-kit.context"}}'
        require(run(['docker','image','inspect','--format',labels,plan['tag']]).split() ==
                [plan['image'], plan['commit'], plan['context']])
        fmt = ('{{.State.Health.Status}} {{len .HostConfig.PortBindings}} '
               '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Type}}:{{.RW}}{{end}}{{end}}')
        require(run(['docker','inspect','--type','container','--format',fmt,self.uuid]) == 'healthy 0 volume:true')
        attachment = json.loads(run(['docker','inspect','--format','{{json .NetworkSettings.Networks}}', self.uuid]))
        require(len(attachment) == 1)
        endpoint = next(iter(attachment.values()))
        network = endpoint['NetworkID']
        require(re.fullmatch('[0-9a-f]{64}', network) and
                run(['docker','network','inspect','--format','{{.Driver}}',network]) == 'bridge')
        address = str(ipaddress.IPv4Address(endpoint['IPAddress']))
        require(self.sql('SELECT current_database();') == self.name)
        # Containers on the bridge cannot match a loopback-only trust rule.
        require(self.sql("""SELECT NOT EXISTS(SELECT FROM pg_hba_file_rules WHERE error IS NOT NULL OR
            (type LIKE 'host%' AND auth_method NOT IN ('scram-sha-256','md5','reject')
             AND NOT coalesce((address='127.0.0.1' AND netmask='255.255.255.255')
                      OR (address='::1' AND netmask='ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'),false)));""") == 't', 41)
        container = run(['docker','inspect','--type','container','--format','{{.Id}}',self.uuid])
        require(re.fullmatch('[0-9a-f]{64}', container))
        return dict(container=container, network=network), address

    def empty(self):
        require(self.sql("SELECT NOT EXISTS(SELECT FROM pg_namespace WHERE nspname !~ '^pg_' AND "
                         "nspname NOT IN ('public','information_schema')) AND NOT EXISTS(SELECT FROM "
                         "pg_class WHERE relnamespace='public'::regnamespace) AND NOT EXISTS(SELECT FROM "
                         "pg_type WHERE typnamespace='public'::regnamespace) AND NOT EXISTS(SELECT FROM "
                         "pg_proc WHERE pronamespace='public'::regnamespace) AND NOT EXISTS(SELECT FROM "
                         "pg_roles WHERE rolname IN ('tool_owner','tool_app','tool_auth'));") == 't', 42)

    def provision(self, store, *, verification_target=None):
        # The directory also serialises initial deployment by different clients on this server.
        store.mkdir(mode=0o700)
        put(store/'target', verification_target or self.fingerprint())
        statements = ['BEGIN;']
        for role in self.roles:
            password = secrets.token_urlsafe(36)
            put(store/role, password)
            verifier = scram(password, os.urandom(16))
            statements.append(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
                              f"NOREPLICATION NOBYPASSRLS PASSWORD '{verifier}';")
        statements += ['REVOKE ALL ON SCHEMA public FROM PUBLIC;', 'ALTER SCHEMA public OWNER TO tool_owner;',
                       f'REVOKE ALL ON DATABASE "{self.name}" FROM PUBLIC;',
                       f'GRANT CONNECT ON DATABASE "{self.name}" TO '+', '.join(self.roles)+';',
                       f'GRANT CREATE ON DATABASE "{self.name}" TO tool_owner;', 'COMMIT;']
        self.sql('\n'.join(statements))

    def fingerprint(self):
        return hashlib.sha256(json.dumps(self.plan, sort_keys=True, separators=(',',':')).encode()).hexdigest()

    def migrate(self, store, network, address):
        with tempfile.NamedTemporaryFile(mode='w', dir='/run') as env:
            password = private_file(store/'tool_owner')
            env.write(f'MIGRATION_DATABASE_URL=postgresql://tool_owner:{password}@{address}:5432/{self.name}\n')
            env.flush()
            run(['docker','run','--rm','--name','ai-host-kit-migrate-'+self.uuid,'--pull','never',
                 '--network',network,'--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                 '--env-file',env.name,self.plan['image'],'migrate'], timeout=210)

    def verify_roles(self, store):
        info = store.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0
                and private_file(store/'target') == self.fingerprint())
        rows = self.sql(f"""SET search_path=pg_catalog;
            SELECT rolname,rolpassword FROM pg_authid r WHERE rolname IN ({self.members})
            AND rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolreplication OR rolbypassrls)
            AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
            AND has_database_privilege(oid,current_database(),'CONNECT')
            AND has_database_privilege(oid,current_database(),'CREATE') = (rolname='tool_owner')
            AND NOT has_database_privilege(oid,current_database(),'TEMP')
            AND (rolname='tool_owner')=(SELECT nspowner=r.oid FROM pg_namespace WHERE nspname='public')
            AND (rolname='tool_owner' OR (NOT EXISTS (SELECT FROM pg_shdepend WHERE refclassid='pg_authid'::regclass
                 AND refobjid=r.oid AND deptype='o') AND NOT EXISTS (SELECT FROM pg_namespace n
                 WHERE nspname !~ '^pg_' AND nspname<>'information_schema' AND has_schema_privilege(r.oid,n.oid,'CREATE'))));""")
        found = set()
        for row in rows.splitlines():
            role, verifier = row.split('|')
            require(role in self.roles)
            match = re.fullmatch(r'SCRAM-SHA-256\$4096:([A-Za-z0-9+/=]+)\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+', verifier)
            require(match and hmac.compare_digest(verifier, scram(private_file(store/role),base64.b64decode(match[1]))))
            found.add(role)
        require(found == set(self.roles), 45)

    def table(self, name, columns):
        # Read only actual heap tables with built-in text columns. A tool can create
        # views or foreign tables in its own schemas; never run those as postgres.
        expected = ','.join("'"+c+"'" for c in columns)
        query = rf"""BEGIN READ ONLY; SET LOCAL search_path=pg_catalog;
            LOCK TABLE ONLY {name} IN ACCESS SHARE MODE;
            SELECT count(*)={len(columns)} AS readable FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
                JOIN pg_am m ON m.oid=c.relam WHERE c.oid='{name}'::regclass AND c.relkind='r'
                AND m.amname='heap' AND a.attname IN ({expected}) AND a.atttypid='text'::regtype
                AND a.attgenerated='' AND NOT a.attisdropped \gset
        """
        # A failed type check must stop before executing the SELECT on the object.
        query += "\n\\if :readable\nSELECT json_build_array("+','.join(columns)+") FROM ONLY "+name+";\n"
        query += "\\else\nSELECT 1/0;\n\\endif\nCOMMIT;\n"
        return [json.loads(row) for row in self.sql(query).splitlines()]

    def verify(self, store):
        self.verify_roles(store)
        ledger = self.table('private.schema_migrations', ['name','checksum'])
        require(len(ledger) == len(self.plan['hashes']) and dict(ledger) == self.plan['hashes'], 46)
        queues = []
        if self.plan['schedules'] is not None:
            queues = [row[0] for row in self.table('job_queue.queue', ['name'])]
            require(set(self.plan['schedules']).issubset(queues), 46)
        return dict(migrations=len(ledger), roles=len(self.roles), queues=len(queues))


def credential_file(path, expected, group, mode, write=False):
    if write:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(expected)
            os.fchown(stream.fileno(), -1, group)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
                and info.st_gid == group and stat.S_IMODE(info.st_mode) == mode
                and stream.read(len(expected) + 1) == expected, 47)


def checked_directory(path, mode, group=None):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == mode
            and (group is None or group == info.st_gid), 47)


def role_credentials(stage, db, store, packet, group=1000):
    # The migration store is private, stable and already exists. The lock also
    # serialises operators arriving from different copies of the local receipt.
    directory = store.with_name('.ai-host-kit-' + db.uuid + '-runtime-db')
    roles = packet['roles']
    expected_roles = {'web':['DATABASE_URL'], 'worker':['DATABASE_URL']}
    if db.plan['auth']:
        expected_roles['web'].append('AUTH_DATABASE_URL')
    require(roles == expected_roles, 47)
    attempt = packet['attempt']
    require(attempt is None or re.fullmatch('[0-9a-f]{32}', attempt), 47)
    def settings(role):
        entries = []
        for name in roles[role]:
            account = 'tool_app' if name == 'DATABASE_URL' else 'tool_auth'
            password = private_file(store/account)
            require(re.fullmatch(r'[A-Za-z0-9_-]{32,100}', password), 47)
            entries.append(f'export {name}=postgresql://{account}:{password}@{db.uuid}:5432/{db.name}\n')
        return ''.join(entries).encode('ascii')

    expected = {role: settings(role) for role in roles}
    marker = (db.fingerprint() + '\n' + str(attempt) + '\n').encode('ascii')
    def observe():
        if not os.path.lexists(directory):
            return {'state':'absent', 'present':[]}
        require(attempt is not None, 47)
        checked_directory(directory, 0o700)
        require({p.name for p in directory.iterdir()} <= {'attempt','web','worker'}, 47)
        credential_file(directory/'attempt', marker, directory.stat().st_gid, 0o600)
        present = []
        for role in sorted(roles):
            folder = directory/role
            if os.path.lexists(folder):
                checked_directory(folder, 0o750, group)
                require({p.name for p in folder.iterdir()} <= {'settings'}, 47)
                present.append(role)
                if os.path.lexists(folder/'settings'):
                    credential_file(folder/'settings', expected[role], group, 0o440)
                    present.append(role+'/settings')
        return {'state':'verified' if len(present) == 4 else 'partial', 'present':present}

    with contextlib.ExitStack() as cleanup:
        fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        cleanup.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_SH if stage == 'credentials-observe' else fcntl.LOCK_EX))
        observation = observe()
        if stage == 'credentials-observe':
            return observation
        require(stage == 'credentials-write' and attempt is not None and observation == packet['expected']
                and observation['state'] in ('absent','partial'), 47)
        if observation['state'] == 'absent':
            directory.mkdir(mode=0o700)
            credential_file(directory/'attempt', marker, directory.stat().st_gid, 0o600, write=True)
        for role in roles:
            folder = directory/role
            if role not in observation['present']:
                folder.mkdir(mode=0o700)
                os.chown(folder, -1, group)
                folder.chmod(0o750)
            if role+'/settings' not in observation['present']:
                credential_file(folder/'settings', expected[role], group, 0o440, write=True)
        for folder in (directory/'web', directory/'worker', directory, directory.parent):
            descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        return observe()


def execute(stage, plan, *, database_class=Database):
    credentials = stage in ('credentials-observe', 'credentials-write')
    packet = plan if credentials else None
    if credentials:
        plan = packet['migration']
    db = database_class(plan)
    attachment, address = db.inspect()
    if stage == 'identify':
        return attachment
    require(attachment == plan['attachment'])
    store = Path('/root') / ('.ai-host-kit-'+db.uuid+'-db')
    if credentials:
        require(os.geteuid() == 0, 47)
        db.verify(store)
        return role_credentials(stage, db, store, packet)
    if stage == 'check':
        return db.verify(store)
    require(stage in ('plan', 'apply') and not os.path.lexists(store), 43)
    db.empty()
    if stage == 'plan':
        return dict(empty=True)
    os.umask(0o077)
    db.provision(store)
    db.migrate(store, attachment['network'], address)
    return db.verify(store)


if __name__ == '__main__':
    try:
        print(json.dumps(execute(sys.argv[1], json.load(sys.stdin))))
    except MigrationRefused as exc:
        sys.exit(exc.code)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        sys.exit('Could not complete the migration. Raw output is withheld.')
