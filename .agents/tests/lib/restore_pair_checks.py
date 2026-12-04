"""Exercise independent original-row observation and private export binding without a running provider."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.agents/skills'
sys.path.insert(0, str(skills / 'change-live/scripts'))
import restore_pair as pair
import restore_source_node as observation_node

def refuse(operation):
    try:
        operation()
    except (pair.pg.Refused, pair.drill.Refused, ValueError, OSError):
        return
    raise AssertionError('conflicting evidence passed')


def write(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)


def exercise(work):
    db, fp, digest = pair.db, pair.pg.fingerprint, pair.drill.digest
    tool = dict(tool={'name': 'demo'}, residency='eu')
    place = dict(place={'name':'test-place'}, infrastructure={'server_id':12,'tailnet_ipv4':'100.100.100.102'})
    now = datetime.now(timezone.utc).replace(microsecond=0)
    row_id, owner = '00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-000000000002'
    source = dict(key='files/' + row_id, region='fsn1', bucket='app-bucket', modified=format_datetime(now - timedelta(hours=4), usegmt=True))
    plan = dict(tool='demo', place='test-place', handover_sha256=fp(tool), place_sha256=fp(place),
                bucket='backup-bucket', region='fsn1', storage='storage-4', capture_region='eu', source=source,
                capture_id='0' * 32)
    write(work / 'plan.json', plan)
    args = SimpleNamespace(handover='handover', place='place', database_receipt='verified', local_region='eu', deployment_receipt=None)
    receipt = {'state':'verified', 'uuid':'db-1'}
    row_digest = digest(b'independently read row')
    with (patch.object(pair.pg.host_fit, 'handover', return_value=tool),
          patch.object(pair.pg, 'load_target', return_value=(place, object(), {'postgres_db':'demo_db'})),
          patch.object(pair.pg.host_fit.rv, 'read_json', return_value=receipt),
          patch.object(pair.pg, 'verify'),
          patch.object(pair.subprocess, 'run', return_value=SimpleNamespace(returncode=0,stdout=(row_digest + '|' + owner).encode())) as ssh):
        observation = pair.observed_row(args, work)
        command = ssh.call_args.args[0]
        assert command[:2] == ['tailscale','ssh'] and 'BEGIN READ ONLY' in command[-1]
        assert row_id in command[-1] and 'storage_scope' in command[-1] and 'postgres' in command[-1]
        assert observation['owner_id'] == owner and observation['row_sha256'] == row_digest
        expected_scope = digest(b'["s3","https://fsn1.your-objectstorage.com","fsn1","app-bucket"]')
        assert observation['storage_scope'] == expected_scope
        ssh.return_value.stdout = b'unexpected extra rows'
        refuse(lambda: pair.observed_row(args, work))
    write(work / 'source-row.json', observation)
    dump, obj = b'PGDMPdemo', b'object contents'
    for name, blob in [(db.DUMP, dump), ('object.bin', obj)]:
        path = work / name
        path.write_bytes(blob)
        path.chmod(0o600)
    selected = {k: plan[k] for k in ('tool','place','handover_sha256','place_sha256','bucket','region')}
    selected.update(storage_uuid='storage-4', database_uuid='db-1', version='db-version', local_region='eu',
                    residency='eu', destination=str(work / db.DUMP), size=len(dump),
                    started_at=(now - timedelta(hours=2)).isoformat(), finished_at=(now - timedelta(hours=1)).isoformat())
    database = dict(selection_sha256=fp(selected), bytes=len(dump), dump_sha256=digest(dump))
    write(work / db.PLAN, selected)
    write(work / db.RECEIPT, database)
    backup = dict(version='file-version', binding=fp(plan), backup_key=pair.file.backup_key(plan),
                  source_read_at=now.isoformat(), sha256=digest(obj))
    exported = dict(backup=fp(backup), sha256=digest(obj), local_region='eu',
                    destination_sha256=fp(str(work / 'object.bin')))
    write(work / 'backup.json', backup)
    write(work / 'file-restore-receipt.json', exported)
    result = pair.prepare(work, 'eu')
    assert result['object_key'] == 'files/' + result['row_id'] and result['row_sha256'] == row_digest
    assert result['file_sha256'] == digest(obj) and result['dump_sha256'] == digest(dump)
    refuse(lambda: pair.prepare(work, 'other'))
    for filename, original, changes in (
        ('source-row.json', observation, {'database_uuid':'other', 'storage_scope':'a'*64, 'row_id':owner}),
        (db.PLAN, selected, {'place':'another', 'storage_uuid':'elsewhere','destination':'elsewhere'}),
        ('backup.json', backup, {'version':'other', 'source_read_at':(now-timedelta(days=1)).isoformat()}),
        ('file-restore-receipt.json', exported, {'destination_sha256':'a'*64,'local_region':'other'}),
    ):
        for k, v in changes.items():
            write(work / filename, dict(original, **{k:v}))
            refuse(lambda: pair.prepare(work, 'eu'))
            write(work / filename, original)
    (work / 'object.bin').write_bytes(b'another object')
    refuse(lambda: pair.prepare(work, 'eu'))


def live_clients():
    db, image, service = 'resource', 'image', 'service'
    web, worker = 'web-service','worker-service'
    addresses = {db:'10.0.0.3',web:'10.0.0.4',worker:'10.0.0.5'}
    peers = {addresses[web],addresses[worker]}
    selected = {'network':'net-id','image':image}
    def fields(args):
        if args[1] == 'exec':
            assert args[2] == db and 'pg_stat_activity' in args[-1] and "usename='tool_app'" in args[-1]
            return '\n'.join(sorted(peers))
        name=args[-1]
        network=selected['network'] if name == worker else 'net-id'
        tag=selected['image'] if name == web else image
        return '|'.join((name,tag,'true',json.dumps({'network':{'NetworkID':network,'IPAddress':addresses[name]}})))
    with patch.object(observation_node,'fields',side_effect=fields):
        assert observation_node.connections(db,service,image,'trial')
        peers.remove(addresses[worker])
        assert not observation_node.connections(db,service,image,'trial')
        peers.add(addresses[worker])
        selected['network']='unrelated'
        assert not observation_node.connections(db,service,image,'trial')
        selected['network']='net-id'
        selected['image']='different'
        assert not observation_node.connections(db,service,image,'trial')


live_clients()
with tempfile.TemporaryDirectory() as folder:
    exercise(Path(folder))
print('Passed source row and storage scope, cross-trial and location refusals, version binding and content checks.')
