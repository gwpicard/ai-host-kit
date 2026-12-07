"""Rehearse role credential planning, staging, failure and recovery with a temporary host store."""
from contextlib import nullcontext, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'.agents/skills/go-live/scripts'))
import runtime_credentials as stage
import migration_node as node

test = TestCase()
with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    host = root/'protected-db'
    host.mkdir(mode=0o700)
    app_pw = 'sample_app_password_for_this_temporary_database_only'
    auth_pw = 'sample_auth_password_for_this_temporary_database_only'
    for account, value in [('tool_app', app_pw), ('tool_auth', auth_pw)]:
        path = host/account
        path.write_text(value)
        path.chmod(0o600)
    target = dict(uuid='abc123', server='123', commit='a'*40, image='sha256:'+'1'*64,
                  database='sample', database_target={'name':'demo-postgres'}, auth=True, attachment={'network':'exact'})
    place = dict(place={'name':'sample-place'})
    tool = dict(tool={'name':'sample'}, postgres={'sign_in':{'enabled':True}})
    config = [dict(name=n, kind='secret', source='host') for n in ('DATABASE_URL','AUTH_DATABASE_URL')]
    receipt_path = root/'demo-postgres-role-credentials.json'
    role_dir = root/'.ai-host-kit-abc123-runtime-db'
    approval = root/'approval'
    server_modes = []
    fault = None

    def verified(args):
        return tool, config, place, copy.deepcopy(target), {}

    def remote(mode, place, packet):
        server_modes.append(mode)
        if mode == 'credentials-write' and fault == 'before':
            raise TimeoutError()
        result = node.role_credentials(mode, node.Database(packet['migration']), host, packet, group=os.getgid())
        assert app_pw not in json.dumps(result) and auth_pw not in json.dumps(result)
        if mode == 'credentials-write' and fault == 'after':
            raise TimeoutError()
        return result

    def approve(effect, path):
        # The real matching function reads the receipt the normal gate would create.
        path.write_text(json.dumps(dict(effect_sha256=stage.pg.gate.effect_sha(effect), effect=effect['effect'],
                                        words='', approved_at='2026-01-01T00:00:00Z', method='foreground-terminal')))

    def cli(mode=None):
        args = ['runtime_credentials.py','--repair'] + ([mode] if mode else []) + [
            '--repo',work,'--commit',target['commit'],'--image-id',target['image'],'--place',str(root/'place.json')]
        if mode in ('apply','resume'):
            args += ['--approval',str(approval)]
        with patch.object(sys, 'argv', args), redirect_stdout(io.StringIO()) as output:
            try:
                stage.main()
            finally:
                assert app_pw not in output.getvalue() and auth_pw not in output.getvalue()

    with patch.object(stage.runtime_plan, 'verified_target', verified), patch.object(stage.migrate, 'remote', remote), \
         patch.object(stage.pg, 'place_lock', return_value=nullcontext()), patch.object(stage.pg.gate,'approve_effect',approve):
        cli()
        assert server_modes == ['credentials-observe'] and not receipt_path.exists() and not role_dir.exists()
        with patch.dict(config[0],source='person'), test.assertRaises(stage.pg.Refused):
            cli()
        with patch.object(stage.pg.gate, 'approve_effect', side_effect=stage.pg.gate.GateRefused('cancelled')):
            with test.assertRaises(stage.pg.gate.GateRefused):
                cli('apply')
        def drift(effect, path):
            approve(effect, path)
            target['server'] = '999'
        with patch.object(stage.pg.gate,'approve_effect',drift), test.assertRaises(stage.pg.gate.GateRefused):
            cli('apply')
        target['server'] = '123'
        assert 'credentials-write' not in server_modes and not receipt_path.exists()

        fault = 'before'
        with test.assertRaises(TimeoutError):
            cli('apply')
        attempted = receipt_path.read_bytes()
        assert json.loads(attempted)['state'] == 'attempted' and not role_dir.exists()
        with test.assertRaises(stage.pg.Refused):
            cli('apply')
        with test.assertRaises(SystemExit):
            cli('check')
        assert receipt_path.read_bytes() == attempted
        # The remote half disconnects after publishing a correctly bound web file.
        original_write = node.credential_file
        def stop_worker(path, *args, **kwargs):
            if path.parent.name == 'worker' and kwargs.get('write'):
                raise TimeoutError()
            return original_write(path, *args, **kwargs)
        fault = None
        with patch.object(node, 'credential_file', stop_worker), test.assertRaises(TimeoutError):
            cli('resume')
        web = role_dir/'web/settings'
        before = web.stat()
        assert app_pw in web.read_text() and auth_pw in web.read_text()
        assert not (role_dir/'worker/settings').exists()
        with test.assertRaises(SystemExit):
            cli('check')
        fault = 'after'
        with test.assertRaises(TimeoutError):
            cli('resume')
        assert web.stat().st_ino == before.st_ino and web.stat().st_mtime_ns == before.st_mtime_ns
        worker = role_dir/'worker/settings'
        assert worker.read_text().startswith('export DATABASE_URL=postgresql://tool_app:')
        assert app_pw in worker.read_text() and auth_pw not in worker.read_text()
        assert stat.S_IMODE(worker.stat().st_mode) == 0o440 and stat.S_IMODE(role_dir.stat().st_mode) == 0o700
        assert 'MIGRATION' not in worker.read_text() + web.read_text() and not (host/'tool_owner').exists()
        assert receipt_path.read_bytes() == attempted
        fault = None
        before_count = server_modes.count('credentials-write')
        cli('check')
        cli('reconcile')
        assert json.loads(receipt_path.read_text())['state'] == 'verified'
        cli('reconcile')
        with test.assertRaises(stage.pg.Refused):
            cli('resume')
        with test.assertRaises(stage.pg.Refused):
            cli('apply')
        assert server_modes.count('credentials-write') == before_count
        assert all(pw not in receipt_path.read_text()+approval.read_text() for pw in (app_pw,auth_pw))
        with patch.dict(target,uuid='foreign'), test.assertRaises(stage.pg.Refused):
            cli('check')

        saved = receipt_path.read_bytes()
        receipt_path.unlink()
        with test.assertRaises(node.MigrationRefused):
            cli('apply')
        receipt_path.write_bytes(saved)
        worker.chmod(0o644)
        with test.assertRaises(node.MigrationRefused):
            cli('check')
        worker.unlink()
        worker.symlink_to(web)
        with test.assertRaises((node.MigrationRefused, OSError)):
            cli('check')

    no_sign_in = dict(target, uuid='second', auth=False)
    packet = dict(migration=no_sign_in, roles={'web':['DATABASE_URL'],'worker':['DATABASE_URL']},
                  attempt='b'*32, expected={'state':'absent','present':[]})
    with patch.object(node, 'private_file', wraps=node.private_file) as secret_input:
        assert node.role_credentials('credentials-write', node.Database(no_sign_in), host, packet,
                                     group=os.getgid())['state'] == 'verified'
        assert all(call.args[0].name == 'tool_app' for call in secret_input.call_args_list)
    assert 'AUTH_DATABASE_URL' not in (root/'.ai-host-kit-second-runtime-db/web/settings').read_text()

    with patch.object(node.os, 'geteuid', return_value=0), patch.object(node.Database,'inspect',return_value=({'network':'wrong'}, '127.0.0.1')), \
            patch.object(node, 'role_credentials') as writer, test.assertRaises(node.MigrationRefused):
        node.execute('credentials-write', {'migration':target})
    writer.assert_not_called()

print('Verified role boundaries, withheld credentials, changed targets, replay refusal and recovery after partial or completed writes.')
