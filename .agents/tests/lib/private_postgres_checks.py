"""Rehearse the database CLI and its server-side checks without provider writes."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / '.agents/skills/go-live/scripts'))
import postgres as stage
import place as place_module
from place_fixture_locks import isolate

isolate(place_module)

test = TestCase()
place = {'place': {'name':'test'}, 'infrastructure': {'server_id':123, 'tailnet_ipv4':'100.64.0.1'}}
body = dict(name='notes-postgres', postgres_db='notes', image=stage.IMAGE, project_uuid='project',
            server_uuid='server', destination_uuid='destination', environment_uuid='prod',
            is_public=False, instant_deploy=True)


class Coolify:
    coolify_token = 'fixture'

    def __init__(self):
        self.rows = []
        self.database = dict(uuid='database', **body)
        self.writes = 0

    def coolify_url(self, route):
        return route

    def request(self, method, route, token):
        assert method == 'GET'
        if route == 'projects/project/prod':
            return dict(uuid='prod', postgresqls=self.rows)
        assert route == 'databases/database'
        return self.database

    def coolify_write(self, method, route, data):
        assert method == 'POST' and route == 'databases/postgresql' and data == body
        self.writes += 1
        self.rows.append(dict(uuid='database', name=body['name']))
        return 'database'


# Coolify can return a credential-bearing connection string alongside the UUID.
transport = stage.API(place, '', 'fixture')
with patch.object(transport.opener, 'open') as send:
    reply = send.return_value.__enter__.return_value
    reply.status = 201
    reply.read.return_value = b'{"uuid":"database","internal_db_url":"fixture-value"}'
    assert transport.coolify_write('POST', 'databases/postgresql', body) == 'database'
    request = send.call_args.args[0]
    assert json.loads(request.data) == body and request.full_url.endswith('/api/v1/databases/postgresql')
    with test.assertRaises(stage.Refused):
        transport.coolify_write('POST', 'databases/postgresql', dict(body, ports_mappings='5432:5432'))
    with test.assertRaises(stage.Refused):
        transport.coolify_write('POST', 'databases/postgresql', dict(body, is_public=True))
    assert send.call_count == 1


with tempfile.TemporaryDirectory() as work:
    directory = Path(work)
    receipt = directory / 'notes-postgres.json'
    api = Coolify()
    target = place, api, body

    def run(stage_name, *extra):
        args = ['postgres.py','--repair', stage_name, '--place', str(directory/'place.json'), *extra]
        with patch.object(sys, 'argv', args), redirect_stdout(io.StringIO()):
            stage.main()

    approval = directory / 'approval'
    with patch.object(stage, 'load_target', return_value=target):
        run('plan')
        assert not receipt.exists() and api.writes == 0
        with patch.object(stage.gate, 'approve_effect', side_effect=stage.gate.GateRefused('cancelled')):
            with test.assertRaises(stage.gate.GateRefused):
                run('create', '--approval', str(approval))
        assert not receipt.exists() and api.writes == 0

        def approve(review, path):
            path.write_text(stage.gate.effect_sha(review))

        def match(review, path):
            if stage.gate.effect_sha(review) != path.read_text():
                raise stage.gate.GateRefused('changed')

        with patch.object(stage.gate, 'approve_effect', approve), patch.object(stage.gate, 'match_effect', match):
            with patch.object(stage, 'load_target', side_effect=[target, (place, api, dict(body, postgres_db='other'))]):
                with test.assertRaises(stage.gate.GateRefused):
                    run('create', '--approval', str(approval))
            assert not receipt.exists() and api.writes == 0
            sql = subprocess.CompletedProcess([], 0, stdout=b'170012\n')
            with patch.object(stage.subprocess, 'run', return_value=sql):
                run('create', '--approval', str(approval))
                saved = receipt.read_bytes()
                assert json.loads(saved)['state'] == 'verified' and api.writes == 1
                run('check')
                assert receipt.read_bytes() == saved and api.writes == 1
                with test.assertRaises(stage.Refused):
                    run('create', '--approval', str(approval))
                with test.assertRaises(stage.Refused):
                    stage.create(api, body, directory/'other.json')
                api.database['is_public'] = True
                with test.assertRaises(stage.Refused):
                    run('check')
                api.database['is_public'] = False
                api.rows = []
                with test.assertRaises(stage.Refused):
                    run('check')

    uncertain = directory / 'uncertain.json'
    with patch.object(api, 'coolify_write', side_effect=TimeoutError) as send:
        with test.assertRaises(TimeoutError):
            stage.create(api, body, uncertain)
        assert json.loads(uncertain.read_text()) == dict(state='attempted', target=body)
        with test.assertRaises(FileExistsError):
            stage.create(api, body, uncertain)
        assert send.call_count == 1

    # Exercise the actual remote shell, including the wait for the first container.
    def executable(name, script):
        path = directory / name
        path.write_text('#!/bin/sh\nset -eu\n' + script)
        path.chmod(0o755)
    executable('curl', 'echo 123\n')
    executable('docker', '''
case "$*" in
  "inspect --type container database") test "$MODE" != absent ;;
  *PortBindings*) if test "$MODE" = public; then echo 1; else echo 0; fi ;;
  *PublishAllPorts*) if test "$MODE" = publish-all; then echo true; else echo false; fi ;;
  *NetworkMode*) case "$MODE" in host|none) echo "$MODE" ;; *) echo bridge ;; esac ;;
  *Mounts*) if test "$MODE" = bind; then echo bind:true; else echo volume:true; fi ;;
  *State.Health.Status*) if test "$MODE" = starting; then echo starting; else echo healthy; fi ;;
  "exec database psql -X -w -U postgres -d notes -Atc SHOW server_version_num") echo 170012 ;;
  *) exit 99 ;;
esac
''')
    for mode, status in [('absent', 1), ('public', 41), ('publish-all', 41), ('host', 41),
                         ('none', 41), ('bind', 42), ('starting', 1), ('ready', 0)]:
        env = dict(os.environ, PATH=work+':'+os.environ['PATH'], MODE=mode)
        result = subprocess.run(['sh', '-c', stage.PROBE, 'probe', '123', 'database', 'notes'],
                                env=env, capture_output=True)
        assert result.returncode == status, (mode, result.returncode)
        if mode == 'ready':
            assert result.stdout.strip() == b'170012'

print('Verified database approval, duplicate and uncertain writes, target membership, private ports and storage.')
