"""Rehearse the migration CLI using a committed application and a disposable place stand-in."""
from contextlib import redirect_stdout, nullcontext
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'.agents/skills/go-live/scripts'))
import migrate as stage
import migration_node as node
import runtime_plan

test = TestCase()
with tempfile.TemporaryDirectory() as work:
    repo = Path(work)
    doc = json.loads((ROOT/'.agents/tests/fixtures/contracts/handover/valid.json').read_text())
    doc['postgres']['sign_in'].update(owner='tool_owner', runtime_role='tool_auth', migration='db/migrations/sign_in.sql')
    doc['config'].append(dict(name='MIGRATION_DATABASE_URL',kind='secret',phase='runtime',source='host'))
    doc['config'].append(dict(name='BUILD_ONLY', kind='setting', phase='build', source='host'))
    doc['config'][0]['description'] = 'Description intentionally absent from inventory'
    (repo/'hosting').mkdir()
    (repo/'hosting/handover.json').write_text(json.dumps(doc))
    (repo/'Dockerfile').write_text('FROM scratch\n')
    path = repo/'db/migrations/sign_in.sql'
    path.parent.mkdir(parents=True)
    path.write_text('SELECT 1;\n')

    def git(*args):
        return subprocess.check_output(['git','-C',work,*args], text=True).strip()

    git('init','-q')
    git('add','.')
    git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','Fixture')
    revision = git('rev-parse','HEAD')
    path.write_text('changed working copy')
    _, target = stage.committed_inputs(repo,revision)
    assert target['hashes'] == {'sign_in.sql':hashlib.sha256(b'SELECT 1;\n').hexdigest()}
    assert target['auth'] and target['schedules'] == ['nightly-sync']

    place = dict(place=dict(name='demo'), infrastructure=dict(server_id=123, tailnet_ipv4='100.64.0.1'))
    body = dict(name='demo-postgres', postgres_db='demo')
    db_receipt = repo/'database.json'
    db_receipt.write_text(json.dumps(dict(uuid='db',target=body)))
    attachment = dict(container='1'*64,network='2'*64)
    evidence = dict(roles=3,queues=2,migrations=1)
    approval = repo/'approval'
    receipt = repo/'demo-postgres-first-migration.json'

    def cli(mode, image='a'*64):
        args = ['migrate.py','--repair',mode,'--repo',work,'--commit',revision,'--place',str(repo/'place.json'),
                '--image-id','sha256:'+image,'--database-receipt',str(db_receipt)]
        if mode == 'apply':
            args.extend(['--approval',str(approval)])
        with patch.object(sys,'argv',args), redirect_stdout(io.StringIO()):
            stage.main()

    def first_runtime(image='a'*64):
        args = ['runtime_plan.py', '--repo', work, '--commit', revision, '--place', str(repo/'place.json'),
                '--image-id', 'sha256:'+image, '--database-receipt', str(db_receipt)]
        with patch.object(sys, 'argv', args), redirect_stdout(io.StringIO()) as output:
            runtime_plan.main()
        return json.loads(output.getvalue())

    with test.assertRaises(stage.pg.Refused):
        runtime_plan.runtime_config(dict(doc, access='public'))
    with test.assertRaises(stage.pg.Refused):
        runtime_plan.runtime_config(dict(doc, config=doc['config'] + [doc['config'][0]]))
    with test.assertRaises(stage.pg.Refused):
        runtime_plan.runtime_config(dict(doc, processes=dict(doc['processes'], worker=None)))

    def remote(mode, place, target):
        assert target['hashes'] and target['database'] == 'demo' and target['uuid'] == 'db'
        calls.append(mode)
        if mode == 'identify':
            return attachment.copy()
        return dict(empty=True) if mode == 'plan' else evidence

    def approve(effect, path):
        path.write_text(stage.pg.gate.effect_sha(effect))

    def match(effect, path):
        if stage.pg.gate.effect_sha(effect) != path.read_text():
            raise stage.pg.gate.GateRefused('changed')

    calls = []
    with patch.object(stage.pg,'load_target',return_value=(place,None,body)), patch.object(stage.pg,'verify'), \
         patch.object(stage.pg,'place_lock',return_value=nullcontext()), patch.object(stage,'remote',remote), \
         patch.object(stage.pg.gate,'approve_effect',approve), patch.object(stage.pg.gate,'match_effect',match):
        cli('plan')
        assert calls == ['identify','plan'] and not receipt.exists()
        with patch.object(stage.pg.gate,'approve_effect',side_effect=stage.pg.gate.GateRefused('cancelled')):
            with test.assertRaises(stage.pg.gate.GateRefused):
                cli('apply')
        def drift(effect,path):
            approve(effect,path)
            attachment['network'] = '3'*64
        with patch.object(stage.pg.gate,'approve_effect',drift):
            with test.assertRaises(stage.pg.gate.GateRefused):
                cli('apply')
        assert 'apply' not in calls and not receipt.exists()
        cli('apply')
        assert calls.count('apply') == 1 and json.loads(receipt.read_text())['verification'] == evidence
        with test.assertRaises(stage.pg.Refused):
            cli('apply')
        cli('check')
        with test.assertRaises(stage.pg.Refused):
            cli('check',image='b'*64)
        before = receipt.read_bytes()
        first_call = len(calls)
        plan = first_runtime()
        assert first_runtime() == plan and receipt.read_bytes() == before
        assert calls[first_call:] == ['identify', 'check', 'identify', 'check']
        assert plan['web'] == {'command': 'web', 'container_port': 3000} and plan['worker'] == {'command': 'worker'}
        assert plan['commit'] == revision and plan['image_id'] == 'sha256:' + 'a'*64
        assert plan['server'] == '123' and plan['database_uuid'] == 'db' and plan['migration_check'] == evidence
        rows = plan['runtime_config_declarations']
        assert rows == sorted([{k:e[k] for k in ('name','kind','source')} for e in doc['config']
                               if e['phase'] == 'runtime' and e['name'] != 'MIGRATION_DATABASE_URL'],
                              key=lambda row: row['name'])
        assert plan['migration_only_config'] == [dict(name='MIGRATION_DATABASE_URL', kind='secret', source='host')]
        assert 'Description intentionally absent' not in json.dumps(plan) and 'BUILD_ONLY' not in json.dumps(plan)
        with test.assertRaises(stage.pg.Refused):
            first_runtime(image='b'*64)
        with patch.dict(place['infrastructure'], server_id=456), test.assertRaises(stage.pg.Refused):
            first_runtime()
        def drifted_database(mode, place, target):
            if mode == 'check':
                raise stage.pg.Refused('Migration ledger changed')
            return remote(mode, place, target)
        with patch.object(stage, 'remote', drifted_database), test.assertRaises(stage.pg.Refused):
            first_runtime()
        receipt.unlink()
        with test.assertRaises(ValueError):
            first_runtime()
        def dropped(mode, place, target):
            if mode == 'apply':
                raise TimeoutError
            return remote(mode,place,target)
        with patch.object(stage,'remote',dropped):
            with test.assertRaises(TimeoutError):
                cli('apply')
        assert json.loads(receipt.read_text())['state'] == 'attempted'
        with test.assertRaises(stage.pg.Refused):
            first_runtime()
        with test.assertRaises(stage.pg.Refused):
            cli('apply')
        cli('check')
        assert json.loads(receipt.read_text())['state'] == 'attempted'
        def incomplete(mode, place, target):
            if mode == 'check':
                raise stage.pg.Refused('missing queues')
            return remote(mode,place,target)
        with patch.object(stage,'remote',incomplete):
            with test.assertRaises(stage.pg.Refused):
                cli('reconcile')
        assert json.loads(receipt.read_text())['state'] == 'attempted'
        cli('reconcile')
        assert json.loads(receipt.read_text())['state'] == 'verified'
        assert calls.count('apply') == 1

    # A changed attachment stops the remote operation before opening the credential store.
    target.update(database='demo',uuid='db',attachment=attachment)
    with patch.object(node.Database,'inspect',return_value=({'network':'changed'},'127.0.0.1')), \
         patch.object(node.Database,'provision') as provision:
        with test.assertRaises(ValueError):
            node.execute('apply',target)
        provision.assert_not_called()

    db = node.Database(target)
    # Exercise remote identity and database authentication preflight before any writes.
    target.update(server='123', tag='fixture:revision', image='sha256:'+'5'*64, commit=revision)
    target['context'] = '6'*64
    net = '4'*64
    context = target['context']
    network_auth = 't'
    def docker(argv):
        template = argv[argv.index('--format')+1]
        if 'Config.Labels' in template:
            return ' '.join([target['image'], revision, context])
        if 'NetworkSettings' in template:
            return json.dumps({'bridge':{'NetworkID':net,'IPAddress':'172.22.0.2'}})
        if 'State.Health' in template:
            return 'healthy 0 volume:true'
        return {'{{.Driver}}':'bridge','{{.Id}}':'5'*64}[template]
    def sql(query):
        if 'pg_hba_file_rules' in query:
            return network_auth
        assert 'current_database()' in query
        return 'demo'
    with patch.object(node,'run',docker), patch.object(db,'sql',sql), patch.object(node.urllib.request,'build_opener') as opener:
        opener.return_value.open.side_effect = lambda *a, **k: io.BytesIO(b'123')
        assert db.inspect() == ({'container':'5'*64,'network':net}, '172.22.0.2')
        network_auth = 'f'
        with test.assertRaises(node.MigrationRefused) as refused:
            db.inspect()
        assert refused.exception.code == 41
        context = 'other-image'
        with test.assertRaises(node.MigrationRefused) as refused:
            db.inspect()
        assert refused.exception.code == 40
    with patch.object(db,'verify_roles'), patch.object(db,'table',side_effect=[
        [['sign_in.sql',target['hashes']['sign_in.sql']]], [['other-queue']]]):
        with test.assertRaises(ValueError):
            db.verify(repo)
    with patch.object(db,'verify_roles'), patch.object(db,'table',return_value=[['sign_in.sql','changed']]):
        with test.assertRaises(ValueError):
            db.verify(repo)
print('Verified commit, target and image binding, cancellation, uncertain writes, SQL checksum and queue checks.')
