"""Drive one hosted preview reservation with simulated GitHub, Coolify and Hetzner reads."""

from contextlib import ExitStack, nullcontext
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.agents/skills'
sys.path.insert(0, str(skills / 'go-live/scripts'))
import hosted_preview_database as preview

pg = preview.pg
test = TestCase()
commit = hashlib.sha1(b'preview test revision').hexdigest()
pr = dict(state='OPEN', headRefOid=commit, number=12, id='PR_example')
tool = dict(
    tool={'name': 'test-app'},
    previews={'wanted': True, 'data': 'separate-database', 'review_note': 'Use synthetic records'},
)
live = dict(
    name='test-app-postgres',
    postgres_db='test_app',
    is_public=False,
    instant_deploy=True,
    image=pg.IMAGE,
    environment_uuid='prod',
    project_uuid='project',
    server_uuid='server',
    destination_uuid='dest',
)
place = {'place': {'name': 'kit-test'}, 'infrastructure': {'server_id': 12, 'tailnet_ipv4': '100.100.100.10'}}
claims = {}


class Provider(pg.API):
    def __init__(self, selected=place, target=live):
        self.target = target
        super().__init__(selected, '', 'fixture')
        self.rows = []
        self.env = dict(uuid='previews', name='previews', id=3)
        self.writes = 0
        self.lost = True
        self.container_exists = False

    def request(self, method, url, token):
        assert method == 'GET'
        route = url.split('/api/v1/', 1)[1]
        if route == 'projects/' + self.target['project_uuid'] + '/previews':
            return dict(self.env, postgresqls=self.rows)
        if route == 'databases/independent':
            return self.rows[0]
        raise AssertionError(route)

    def send(self, req, timeout):
        assert timeout == 30 and req.get_method() == 'POST' and req.full_url.endswith('/databases/postgresql')
        body = json.loads(req.data)
        assert not self.rows and body['is_public'] is False and body['instant_deploy'] is False
        assert body['name'] != live['name'] and body['postgres_db'] != live['postgres_db']
        assert body['environment_uuid'] == self.env['uuid'] and 'postgres_password' not in body
        self.writes += 1
        self.rows.append(
            dict(
                body,
                uuid='independent',
                environment_id=3,
                status='exited:unhealthy',
                public_port=None,
                destination={
                    'uuid': self.target['destination_uuid'],
                    'server': {'uuid': self.target['server_uuid']},
                },
            )
        )
        if self.lost:
            raise TimeoutError('simulated lost reply')
        response = io.BytesIO(b'{"uuid":"independent"}')
        response.status = 201
        return response

    def stopped(self, selected, uuid):
        assert selected == self.record and uuid == 'independent'
        pg.require(not self.container_exists, 'container started')


def marker(place_record, slot, digest, stage, *, purpose):
    assert purpose == 'preview'
    slot = (place_record['infrastructure']['server_id'], slot)
    if stage == 'spend':
        pg.require(slot not in claims, 'claim already spent')
        claims[slot] = digest
    else:
        pg.require(claims.get(slot) == digest, 'marker mismatch')


def exercise(folder):
    api = Provider()
    place_path = folder / 'place-record.json'
    live_path = folder / 'live.json'
    live_path.write_text(json.dumps({'uuid': 'live-db', 'state': 'verified', 'target': live}))
    args = SimpleNamespace(
        repo=folder,
        place=place_path,
        pull_request=12,
        commit=commit,
        preview_environment='previews',
        live_database=live_path,
        preview_place=None,
        preview_secrets=None,
        secrets=None,
        approval=folder / 'approved',
    )

    def stage(name):
        args.stage = name
        preview.execute(args)

    def verified(p, a, body, receipt):
        pg.require((p, a, body, receipt['uuid']) == (place, api, live, 'live-db'), 'wrong live')

    with ExitStack() as stack:

        def mock(obj, name, **kwargs):
            return stack.enter_context(patch.object(obj, name, **kwargs))

        pulls = mock(preview, 'pull_state', return_value=('fixture/tool', pr))
        mock(preview, 'committed_handover', return_value=tool)
        target_loader = mock(pg, 'load_target', return_value=(place, api, live))
        mock(pg, 'verify', side_effect=verified)
        mock(pg, 'place_lock', return_value=nullcontext())
        mock(preview, 'claim_marker', side_effect=marker)
        mock(preview, 'stopped_on_server', side_effect=api.stopped)
        mock(api.opener, 'open', side_effect=api.send)
        approve = mock(
            pg.gate, 'approve_effect', side_effect=lambda e, p: p.write_text(pg.gate.effect_sha(e))
        )
        mock(
            pg.gate,
            'match_effect',
            side_effect=lambda e, p: pg.require(p.read_text() == pg.gate.effect_sha(e), 'changed'),
        )
        for field, rejected in [('preview_environment', 'prod'), ('commit', 'b' * 40)]:
            previous = getattr(args, field)
            setattr(args, field, rejected)
            with test.assertRaises(pg.Refused):
                stage('plan')
            setattr(args, field, previous)
        for state in ('CLOSED', 'MERGED'):
            with patch.dict(pr, state=state), test.assertRaises(pg.Refused):
                stage('plan')
        with patch.dict(tool['previews'], data='shared-database'), test.assertRaises(pg.Refused):
            stage('plan')
        with patch.dict(api.env, name='Production'), test.assertRaises(pg.Refused):
            stage('plan')
        stage('plan')
        (path,) = folder.glob('*.plan.json')
        saved = pg.host_fit.rv.read_json(path)
        assert saved['binding']['live_uuid'] == 'live-db' and not api.writes
        with patch.object(pg.gate, 'approve_effect', side_effect=pg.Refused('cancelled')), test.assertRaises(
            pg.Refused
        ):
            stage('reserve')
        assert not api.writes and not claims
        pulls.side_effect = [
            ('fixture/tool', pr),
            ('fixture/tool', pr),
            ('fixture/tool', dict(pr, headRefOid='b' * 40)),
        ]
        with test.assertRaises(pg.Refused):
            stage('reserve')
        pulls.side_effect = None
        assert not list(folder.glob('*.reservation.json'))
        with test.assertRaises(TimeoutError):
            stage('reserve')
        (attempt,) = folder.glob('*.reservation.json')
        assert json.loads(attempt.read_text())['state'] == 'attempted' and api.writes == 1
        with test.assertRaises(pg.Refused):
            stage('reserve')
        assert approve.called and len(claims) == 1
        for changes in (
            dict(uuid='live-db'),
            dict(description='foreign operation'),
            dict(environment_id=99),
            dict(destination={'uuid': 'dest', 'server': {'uuid': 'elsewhere'}}),
            dict(destination={'uuid': 'foreign', 'server': {'uuid': 'server'}}),
            dict(postgres_db=live['postgres_db']),
            dict(is_public=True),
            dict(public_port=5432),
            dict(ports_mappings='5432:5432'),
            dict(status='running:healthy'),
        ):
            with patch.dict(api.rows[0], changes), test.assertRaises(pg.Refused):
                stage('check')
        api.rows.append(dict(api.rows[0], uuid='multiple'))
        with test.assertRaises(pg.Refused):
            stage('check')
        api.rows.pop()
        api.container_exists = True
        with test.assertRaises(pg.Refused):
            stage('check')
        api.container_exists = False
        with patch.dict(pr, state='CLOSED'):
            stage('check')
        stage('check')
        recovered = json.loads(attempt.read_text())
        assert recovered['uuid'] == 'independent' and recovered['state'] == 'reserved' and api.writes == 1
        previous = api.rows.pop()
        alternate = folder / 'separate-operator'
        alternate.mkdir()
        shutil.copy2(path, alternate / path.name)
        args.place = alternate / place_path.name
        with test.assertRaises(pg.Refused):
            stage('reserve')
        assert api.writes == 1
        api.rows.append(previous)
        args.place = place_path
        api.rows.clear()
        api.lost = False
        with patch.dict(pr, number=13, id='PR_second'):
            args.pull_request = 13
            stage('plan')
            stage('reserve')
            (normal,) = folder.glob('preview-pr-13-*.reservation.json')
            assert pg.host_fit.rv.read_json(normal)['state'] == 'reserved'
            assert api.writes == 2 and len(claims) == 2
        second_place = {
            'place': {'name': 'preview-site'},
            'infrastructure': {'server_id': 13, 'tailnet_ipv4': '100.100.100.13'},
        }
        second_target = dict(
            live, project_uuid='preview-project', server_uuid='other-server', destination_uuid='other-dest'
        )
        second_api = Provider(second_place, second_target)
        second_api.lost = False
        mock(second_api.opener, 'open', side_effect=second_api.send)
        args.preview_secrets = folder / 'preview-credentials'
        with test.assertRaises(pg.Refused):
            stage('plan')
        args.preview_place = alternate / 'separate-place.json'
        with test.assertRaises(pg.Refused):
            stage('plan')

        def choose(target_args, handover):
            if target_args.place == place_path:
                assert target_args.secrets is None
                return place, api, live
            assert target_args.place == args.preview_place and target_args.secrets == args.preview_secrets
            return second_place, second_api, second_target

        target_loader.side_effect = choose
        mock(preview, 'stopped_on_server', side_effect=second_api.stopped)
        with patch.dict(pr, number=14, id='PR_other_place'):
            args.pull_request = 14
            stage('plan')
            stage('reserve')
            (remote_plan,) = alternate.glob('preview-pr-14-*.plan.json')
            binding = pg.host_fit.rv.read_json(remote_plan)['binding']
            assert binding['place_sha256'] != binding['live_place_sha256']
            assert binding['live_server'] == 12 and binding['preview_server'] == 13
            assert second_api.writes == 1 and api.writes == 2
            assert not list(folder.glob('preview-pr-14-*'))
        for invalid in [
            dict(instant_deploy=True),
            dict(is_public=True),
            dict(description='forged'),
            dict(name='live'),
        ]:
            with test.assertRaises(pg.Refused):
                api.coolify_write('POST', 'databases/postgresql', dict(preview.body_for(saved), **invalid))


def generic_tool(repo):
    git = ['git', '-C', str(repo)]

    def run(*args):
        return subprocess.check_output(git + list(args), stderr=subprocess.DEVNULL).decode().strip()

    run('init', '--quiet')
    run('config', 'user.name', 'Fixture')
    run('config', 'user.email', 'fixture@example.invalid')
    run('config', 'core.hooksPath', '/dev/null')
    handover_file = repo / 'hosting/handover.json'
    handover_file.parent.mkdir()
    original = json.loads((ROOT / '.agents/tests/fixtures/contracts/handover/valid.json').read_text())
    handover_file.write_text(json.dumps(original))
    run('add', '--', 'hosting/handover.json')
    run('commit', '--quiet', '-m', 'Original handover without starter migration files')
    head = run('rev-parse', 'HEAD')
    handover_file.write_text('invalid worktree contents')
    assert preview.committed_handover(repo, head) == original
    handover_file.unlink()
    handover_file.symlink_to('somewhere-else')
    run('add', '--', 'hosting/handover.json')
    run('commit', '--quiet', '-m', 'Redirected handover')
    with test.assertRaises(pg.Refused):
        preview.committed_handover(repo, run('rev-parse', 'HEAD'))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as generic:
        generic_tool(Path(generic))
    with tempfile.TemporaryDirectory() as work:
        exercise(Path(work))
    with patch.object(pg, 'tailscale_env', return_value={}), patch.object(preview.subprocess, 'run') as ssh:
        fixture_place = {'infrastructure': {'server_id': 12, 'tailnet_ipv4': '100.100.100.10'}}
        for rc, response in ((1, b''), (0, b'0123456789abcdef')):
            ssh.return_value = SimpleNamespace(returncode=rc, stdout=response)
            with test.assertRaises(pg.Refused):
                preview.stopped_on_server(fixture_place, 'independent')
        ssh.return_value = SimpleNamespace(returncode=0, stdout=b'')
        preview.stopped_on_server(fixture_place, 'independent')
        args = ssh.call_args.args[0]
        assert args[:3] == ['tailscale', 'ssh', 'root@100.100.100.10'] and 'docker ps -aq' in args[3]

    print(
        'Passed PR-bound stopped reservation, live resource exclusion, access approval, response loss and cross-operator retry checks.'
    )
