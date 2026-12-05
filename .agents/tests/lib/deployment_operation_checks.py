"""Exercise all seven native deployment steps with synthetic provider state.

No provider, Docker, real credentials or human approval is used. Parent approval
fixtures are test machinery; every actual provider write below is an in-memory
stand-in that asserts the real native durable dispatch claim already exists.
"""
from contextlib import ExitStack, nullcontext, redirect_stdout
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / '.agents/skills/setup-hosting/scripts'), str(ROOT / '.agents/skills/go-live/scripts')]
import deployment_operation as deploy
import operation_plan as op


class Fixture:
    def __init__(self, work):
        self.work = work
        self.writes = []
        self.clock = datetime.now(timezone.utc)
        self.values = {'AWS_ACCESS_KEY_ID': 'synthetic-access', 'AWS_SECRET_ACCESS_KEY': 'synthetic-storage',
                       'SMTP_USER': 'synthetic-mail', 'SMTP_PASSWORD': 'synthetic-password'}
        self.key = b'x' * 32
        self.file_marker = '1' * 64
        self.args = SimpleNamespace(place=work / 'place-record.json', repo=work / 'application',
            commit='a' * 40, image_id='sha256:' + 'b' * 64, config=work / 'runtime.json', runtime_key=[],
            file_key=work / 'application.env', secrets=None, database_receipt=None)
        self.place = {'place': {'name': 'synthetic-place'}, 'infrastructure': {'server_id': 123}}
        self.database = dict(name='demo-postgres', server_uuid='server', project_uuid='project',
                             environment_uuid='environment', destination_uuid='destination')
        self.profile = {'origin': 'https://demo.synthetic.ts.net', 'staff': 'none',
            'storage': {'bucket': 'synthetic-app', 'region': 'fsn1', 'declared': 'uploads'},
            'shared': {'SMTP_HOST': 'smtp.synthetic.test', 'SMTP_PORT': '587',
                       'MAIL_FROM': 'private-sender@synthetic.test'}, 'mail_region': 'any'}
        self.source = {'commit': self.args.commit, 'image': self.args.image_id, 'context': op.fingerprint('context')}
        self.selected = dict(place=self.place, tool={'tool': {'name': 'demo'}}, source=self.source,
            profile=self.profile, database=self.database,
            file_test=dict(bucket='synthetic-app', region='fsn1', declared='uploads', bytes=32,
                lifetime_seconds=60, marker_sha256=hashlib.sha256(deploy.files.marker({'marker': self.file_marker})).hexdigest(),
                object_key=deploy.files.object_key({'marker': self.file_marker})),
            bindings={k: op.fingerprint(k) for k in op.BINDINGS})
        self.selected['bindings']['credentials'] = deploy.deployment_bindings.credential_commitment(self.values, self.key)
        self.fresh_hook = None
        self.database_exists = self.migrated = self.db_credentials = self.settings = False
        self.service_exists = self.running = False
        self.claims = {'create': False, 'start': False}
        self.lost_database = self.lost_service = self.lost_start = False
        self.partial_settings = self.no_expiry = self.wrong_service = False
        self.object = None
        self.api = SimpleNamespace(coolify_write=self.coolify_write, create_service=self.create_service,
                                   start_service=self.start_service)
        self.context = SimpleNamespace(args=self.args, key=self.key, file_marker=self.file_marker, fresh=self.fresh)
        self.db_path = self.args.place.with_name('demo-postgres.json')
        self.migration_path = work / 'demo-postgres-first-migration.json'
        self.credentials_path = work / 'demo-postgres-role-credentials.json'
        self.settings_path = work / 'demo-postgres-runtime-settings.json'
        self.service_path = work / 'demo-deployment.json'
        self.target = dict(uuid='database-one', commit=self.args.commit, image=self.args.image_id,
                           tag='ai-host-kit/demo:' + self.args.commit, database_target=self.database)

    def fresh(self):
        selected = copy.deepcopy(self.selected)
        if self.fresh_hook:
            self.fresh_hook(selected)
        return selected

    def read(self, path):
        return json.loads(Path(path).read_text())

    def write(self, step, name):
        receipt = self.authority.status()[-1]
        assert receipt['step'] == step and receipt['state'] == 'uncertain' and receipt['write_state'] == 'dispatched'
        self.writes.append(name)

    def coolify_write(self, method, route, body):
        assert (method, route, body) == ('POST', 'databases/postgresql', self.database)
        self.write('database', 'database')
        assert not self.database_exists
        self.database_exists = True
        if self.lost_database: raise OSError('Synthetic lost database reply')
        return 'database-one'

    def verify_database(self, place, api, body, receipt):
        assert self.database_exists and place == self.place and body == self.database and receipt['uuid'] == 'database-one'
        return {'health': 'healthy', 'data_storage': 'Docker volume', 'published_ports': 0}

    def select_migration(self, args):
        assert self.database_exists
        return self.place, copy.deepcopy(self.target), self.migration_path

    def migration_remote(self, stage, place, packet):
        assert place == self.place
        if stage == 'plan': return {'ready': True}
        if stage == 'apply':
            self.write('migrate', 'migrate'); assert not self.migrated; self.migrated = True
            return {'roles': 3, 'migrations': 1, 'queues': 1}
        if stage == 'check':
            assert self.migrated
            return {'roles': 3, 'migrations': 1, 'queues': 1}
        if stage == 'credentials-write':
            self.write('database-credentials', 'database-credentials')
            assert self.migrated and not self.db_credentials
            self.db_credentials = True
            return {'state': 'verified', 'present': ['web', 'web/settings', 'worker', 'worker/settings']}
        raise AssertionError('Unexpected migration transport stage')

    def inspect_credentials(self, args):
        assert self.migrated
        receipt = None if args.stage == 'apply' else self.read(self.credentials_path)
        if args.stage == 'apply': assert not self.credentials_path.exists() and not self.db_credentials
        packet = {'migration': copy.deepcopy(self.target), 'attempt': receipt['attempt'] if receipt else None}
        observed = {'state': 'verified' if self.db_credentials else 'absent',
                    'present': ['web', 'web/settings', 'worker', 'worker/settings'] if self.db_credentials else []}
        return self.place, packet, {'selected': 'roles'}, self.credentials_path, receipt, observed

    def select_settings(self, args):
        assert self.db_credentials and self.read(self.credentials_path)['state'] == 'verified'
        receipt = None if args.stage == 'apply' else self.read(self.settings_path)
        if args.stage == 'apply': assert not self.settings_path.exists() and not self.settings
        packet = {'profile': self.profile, 'db_packet': {'migration': copy.deepcopy(self.target)},
                  'binding': op.fingerprint('settings target'), 'attempt': receipt['attempt'] if receipt else None}
        state = 'partial' if self.partial_settings and self.settings else 'verified' if self.settings else 'absent'
        return self.place, packet, ['synthetic-file-stamp'], self.settings_path, receipt, {'state': state}, copy.deepcopy(self.values)

    def exchange_settings(self, mode, place, packet, values=None):
        if mode == 'write':
            self.write('settings', 'settings')
            assert not self.settings and values == self.values
            self.settings = True
            return {'state': 'partial' if self.partial_settings else 'verified'}
        kind = packet['operation']['kind']
        if mode == 'claim-spend':
            assert not self.claims[kind]
            self.claims[kind] = True
        return {'claim': 'spent' if self.claims[kind] else 'unspent'}

    def select_service(self, args):
        assert self.settings and self.read(self.settings_path)['state'] == 'verified'
        body = {'name': 'demo', 'docker_compose_raw': 'reviewed synthetic compose'}
        binding = dict(place='synthetic-place', service='demo', commit=self.args.commit, image_id=self.args.image_id,
                       origin='https://demo.synthetic.ts.net', access='private', definition_sha256=op.fingerprint(body))
        packet = {'db_packet': {'migration': copy.deepcopy(self.target)}}
        receipt = None if args.stage == 'create' else self.read(self.service_path)
        if args.stage == 'create': assert not self.service_exists and not self.service_path.exists()
        else:
            assert self.service_exists and not self.wrong_service
            if args.stage == 'reconcile-create': assert not self.running and not self.claims['start']
            if args.stage == 'start': assert receipt['state'] == 'created' and not self.claims['start']
            if args.stage == 'check': assert self.running and self.claims['start']
        return self.api, self.place, body, binding, self.service_path, receipt, 'service-one' if receipt else None, packet

    def create_service(self, body):
        self.write('create-service', 'create-service')
        assert self.claims['create'] and not self.service_exists
        self.service_exists = True
        if self.lost_service: raise OSError('Synthetic lost service reply')
        return 'service-one'

    def start_service(self, uuid):
        self.write('start-service', 'start-service')
        assert uuid == 'service-one' and self.claims['start'] and not self.running
        self.running = True
        if self.lost_start: raise OSError('Synthetic lost start reply')

    def file_selection(self, context, selected):
        target = dict(tool='demo', place='synthetic-place', bucket='synthetic-app', region='fsn1', lifetime=60)
        app = deploy.files.S3('https://fsn1.your-objectstorage.com', 'fsn1', ('synthetic-access', 'synthetic-storage'))
        return self.place, target, app, app

    def file_send(self, request, limit=4096):
        method = request.get_method()
        query = parse_qs(urlsplit(request.full_url).query)
        auth = request.get_header('Authorization')
        etag = '"' + 'a' * 32 + '"'
        if method == 'HEAD': return (200 if self.object is not None else 404), {}, b''
        if method == 'PUT':
            self.write('files', 'file-put')
            assert self.object is None and len(request.data) == 32 and request.get_header('If-none-match') == '*'
            assert hashlib.sha256(request.data).hexdigest() == self.selected['file_test']['marker_sha256']
            self.object = request.data
            return 200, {}, b''
        if method == 'DELETE':
            self.write('files', 'file-delete')
            assert self.object is not None and request.get_header('If-match') == etag
            self.object = None
            return 204, {}, b''
        assert method == 'GET'
        if self.object is None: return 404, {}, b''
        if auth: return 200, {'ETag': etag}, self.object
        if query:
            issued = datetime.strptime(query['X-Amz-Date'][0], '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
            expired = (self.clock - issued).total_seconds() > 60 and not self.no_expiry
            return (403 if expired else 200), {}, b'' if expired else self.object
        return 403, {}, b''

    def patches(self):
        stack = ExitStack()
        pg = deploy.pg
        stack.enter_context(patch.object(pg, 'place_lock', side_effect=lambda _: nullcontext()))
        stack.enter_context(patch.object(pg, 'load_target', side_effect=lambda *a: (self.place, self.api, self.database)))
        stack.enter_context(patch.object(pg, 'inventory', side_effect=lambda *a: ['database-one'] if self.database_exists else []))
        stack.enter_context(patch.object(pg, 'verify', side_effect=self.verify_database))
        stack.enter_context(patch.object(deploy.runtime_settings.db_stage.migrate, 'select', side_effect=self.select_migration))
        stack.enter_context(patch.object(deploy.runtime_settings.db_stage.migrate, 'remote', side_effect=self.migration_remote))
        stack.enter_context(patch.object(deploy.runtime_settings.db_stage, 'inspect', side_effect=self.inspect_credentials))
        stack.enter_context(patch.object(deploy.runtime_settings, 'selection', side_effect=self.select_settings))
        stack.enter_context(patch.object(deploy.runtime_settings, 'exchange', side_effect=self.exchange_settings))
        stack.enter_context(patch.object(deploy.runtime_service, 'select', side_effect=self.select_service))
        stack.enter_context(patch.object(deploy.runtime_service.runtime_check, 'inspect', return_value=(0, 'matched')))
        stack.enter_context(patch.object(deploy.runtime_service.tool_health, 'observe', return_value=(0, 'matched', self.args.commit)))
        stack.enter_context(patch.object(deploy.runtime_settings.profile, 'staff_scope', return_value='invited email'))
        stack.enter_context(patch.object(deploy, '_file_selection', side_effect=self.file_selection))
        stack.enter_context(patch.object(deploy.files, 'send', side_effect=self.file_send))
        stack.enter_context(patch.object(deploy.files, 'now', side_effect=lambda: self.clock))
        stack.enter_context(patch.object(deploy.files.time, 'sleep', side_effect=lambda seconds: setattr(self, 'clock', self.clock + timedelta(seconds=seconds))))
        return stack

    def open(self):
        self.plan = deploy.make_plan(self.context)
        now = datetime.now(timezone.utc)
        approval = dict(schema_version='1.0', operation_id=self.plan['operation_id'], kind=self.plan['kind'],
            plan_sha256=op.fingerprint(self.plan), review_sha256=op.fingerprint(self.plan['review']),
            approved_at=now.isoformat(), expires_at=self.plan['expires_at'], method='foreground-operation',
            confirmation='approve ' + op.short_hash(op.fingerprint(self.plan)), words='Synthetic native operation fixture')
        store = op.DirectoryClaims(self.work / 'remote')
        def exchange(packet):
            if packet['action'] == 'snapshot': return {'receipts': store.snapshot(packet['operation_id'])}
            if packet['action'] == 'create': store.create(packet['receipt'])
            else: store.replace(packet['expected_sha256'], packet['receipt'])
            return {'sha256': op.fingerprint(packet['receipt'])}
        self.authority = op.OperationAuthority(self.plan, approval, self.work / 'journal', op.RemoteClaims(exchange),
                                              bindings=self.selected['bindings'])

    def through(self, last):
        for step in op.STEPS['deploy-private-v1']:
            deploy.RUNNERS[step](self.context, self.authority)
            if step == last: return


class NativeDeployment(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='native-deployment-')
        self.f = Fixture(Path(self.tmp.name).resolve())
        self.stack = self.f.patches()
        self.f.open()

    def tearDown(self):
        self.stack.close(); self.tmp.cleanup()

    def test_owner_review_discloses_selected_destinations_without_private_sender_or_credentials(self):
        review = self.f.plan['review']
        for selected in ('synthetic-app', 'fsn1', 'smtp.synthetic.test', '587', 'STARTTLS',
                         'sender domain synthetic.test', 'any (unrestricted)', 'Web and worker',
                         'sign-in settings', 'session secret', 'persist on the selected server'):
            self.assertIn(selected, review['data'])
        self.assertIn(self.f.source['image'][7:19], review['target'])
        shown = op.render(self.f.plan)
        for private in (self.f.profile['shared']['MAIL_FROM'], *self.f.values.values()):
            self.assertNotIn(private, shown)
        self.assertEqual([], self.f.writes)

    def test_owner_review_changes_with_selected_mail_residency_and_destinations(self):
        self.f.profile['mail_region'] = 'eu'
        self.f.profile['storage'].update(bucket='other-private-app', region='nbg1')
        self.f.profile['shared']['SMTP_HOST'] = 'mail.other.test'
        review = deploy.make_plan(self.f.context)['review']['data']
        for selected in ('other-private-app', 'nbg1', 'mail.other.test', 'residency is eu',
                         'not independent residency verification'):
            self.assertIn(selected, review)
        self.assertNotIn('(unrestricted)', review)
        self.assertNotIn('private-sender@', review)
        self.assertEqual([], self.f.writes)

    def test_selected_plan_rejects_misleading_review_with_unchanged_bindings(self):
        altered = copy.deepcopy(self.f.plan)
        altered['review']['data'] = 'No application mail or database changes occur.'
        op.validate_plan(altered)
        with self.assertRaises(deploy.pg.Refused):
            deploy.validate_selection(self.f.context, altered)
        self.assertEqual([], self.f.writes)

    def test_selected_plan_rejects_another_resource_slot(self):
        altered = copy.deepcopy(self.f.plan)
        altered['resource_slot'] = 'f' * 64
        op.validate_plan(altered)
        with self.assertRaises(deploy.pg.Refused):
            deploy.validate_selection(self.f.context, altered)
        self.assertEqual([], self.f.writes)

    def test_selected_plan_rejects_changed_request_with_same_commitments(self):
        altered = copy.deepcopy(self.f.plan)
        altered['steps'][0]['inputs']['database']['name'] = 'different-database'
        op.validate_plan(altered)
        with self.assertRaises(deploy.pg.Refused):
            deploy.validate_selection(self.f.context, altered)
        self.assertEqual([], self.f.writes)

    def test_bad_cli_arguments_do_not_echo_pasted_values(self):
        import contextlib
        for arguments in (['synthetic-pasted-private-value'],
                          ['status', '--step', 'synthetic-pasted-private-value']):
            captured = io.StringIO()
            with contextlib.redirect_stderr(captured), self.assertRaises(SystemExit) as stopped:
                deploy.main(arguments)
            self.assertEqual(2, stopped.exception.code)
            self.assertNotIn('synthetic-pasted-private-value', captured.getvalue())
            self.assertEqual([], self.f.writes)

    def test_all_seven_steps_use_one_parent_with_actual_file_expiry_and_cleanup(self):
        rows = deploy.run(self.f.context, self.f.authority)
        self.assertEqual(list(op.STEPS['deploy-private-v1']), [r['step'] for r in rows])
        self.assertTrue(all(r['state'] == 'completed' for r in rows))
        self.assertEqual(['database', 'migrate', 'file-put', 'file-delete', 'database-credentials',
                          'settings', 'create-service', 'start-service'], self.f.writes)
        self.assertIsNone(self.f.object)
        self.assertGreaterEqual((self.f.clock - datetime.fromisoformat(self.f.plan['created_at'])).total_seconds(), 60)
        self.assertEqual('verified', self.f.read(self.f.service_path)['state'])
        self.assertTrue(self.f.read(self.f.service_path)['checks']['health']['database'] == 'ok')
        self.assertFalse(any('approval' in p.name for p in self.f.work.iterdir()))
        before = list(self.f.writes)
        deploy.run(self.f.context, self.f.authority)
        self.assertEqual(before, self.f.writes)

    def test_binding_drift_after_begin_prevents_database_dispatch(self):
        count = [0]
        def change(selected):
            count[0] += 1
            if count[0] >= 2: selected['bindings']['source'] = op.fingerprint('changed source')
        self.f.fresh_hook = change
        with self.assertRaises(op.OperationRefused): deploy.run_database(self.f.context, self.f.authority)
        self.assertEqual([], self.f.writes)
        self.assertEqual('not-sent', self.f.authority.status()[-1]['write_state'])

    def test_lost_database_identity_stays_uncertain_and_never_recreates(self):
        self.f.lost_database = True
        with self.assertRaises(OSError): deploy.run_database(self.f.context, self.f.authority)
        with self.assertRaises(op.OperationRefused): deploy.run(self.f.context, self.f.authority)
        with self.assertRaises(deploy.pg.Refused): deploy.reconcile(self.f.context, self.f.authority)
        self.assertEqual(['database'], self.f.writes)

    def test_lost_service_create_reply_can_be_read_back_without_another_create(self):
        self.f.through('settings'); self.f.lost_service = True
        with self.assertRaises(OSError): deploy.run_create_service(self.f.context, self.f.authority)
        deploy.reconcile(self.f.context, self.f.authority)
        deploy.run(self.f.context, self.f.authority)
        self.assertEqual(1, self.f.writes.count('create-service'))
        self.assertEqual(1, self.f.writes.count('start-service'))

    def test_lost_start_reply_checks_actual_running_state_without_restarting(self):
        self.f.through('create-service'); self.f.lost_start = True
        with self.assertRaises(OSError): deploy.run_start_service(self.f.context, self.f.authority)
        deploy.reconcile(self.f.context, self.f.authority)
        self.assertIsNone(self.f.authority.next_step())
        self.assertEqual(1, self.f.writes.count('start-service'))

    def test_partial_settings_cannot_be_passed_or_automatically_retransferred(self):
        self.f.through('database-credentials'); self.f.partial_settings = True
        with self.assertRaises(deploy.pg.Refused): deploy.run_settings(self.f.context, self.f.authority)
        with self.assertRaises(deploy.pg.Refused): deploy.reconcile(self.f.context, self.f.authority)
        with self.assertRaises(op.OperationRefused): deploy.run(self.f.context, self.f.authority)
        self.assertEqual(1, self.f.writes.count('settings'))

    def test_failed_file_expiry_is_not_a_pass_even_when_matching_bytes_are_removed(self):
        self.f.through('migrate'); self.f.no_expiry = True
        with self.assertRaises(deploy.pg.Refused): deploy.run_files(self.f.context, self.f.authority)
        self.assertIsNone(self.f.object)
        self.assertEqual('uncertain', self.f.authority.status()[-1]['state'])
        with self.assertRaises(deploy.pg.Refused): deploy.reconcile(self.f.context, self.f.authority)
        self.assertEqual(1, self.f.writes.count('file-put'))

    def test_unapproved_values_selected_for_transfer_refuse_before_a_settings_claim(self):
        self.f.through('database-credentials')
        actual = self.f.select_settings
        def substituted(args):
            result = list(actual(args)); result[-1]['SMTP_PASSWORD'] = 'another synthetic value'; return result
        with patch.object(deploy.runtime_settings, 'selection', side_effect=substituted):
            with self.assertRaises(deploy.pg.Refused): deploy.run_settings(self.f.context, self.f.authority)
        self.assertEqual('settings', self.f.authority.next_step())
        self.assertNotIn('settings', self.f.writes)

    def test_missing_dedicated_file_key_stops_before_any_provider_selection(self):
        args = copy.copy(self.f.args); args.file_key = None
        context = deploy.DeploymentContext(args, self.f.key, self.f.file_marker)
        with patch.object(deploy.runtime_settings.db_stage.migrate, 'committed_inputs') as select:
            with self.assertRaises(deploy.pg.Refused): context.fresh()
            select.assert_not_called()

    def test_foreign_parent_receipts_are_rejected_before_outputs_or_reconciliation_writes(self):
        paths = {'database': self.f.db_path, 'migrate': self.f.migration_path,
                 'files': deploy._file_paths(self.f.context, self.f.authority)[1],
                 'database-credentials': self.f.credentials_path, 'settings': self.f.settings_path,
                 'create-service': self.f.service_path, 'start-service': self.f.service_path}
        for step in op.STEPS['deploy-private-v1']:
            deploy.RUNNERS[step](self.f.context, self.f.authority)
            with self.subTest(step=step):
                path = paths[step]
                original = path.read_bytes()
                receipt = json.loads(original)
                self.assertEqual(self.f.plan['operation_id'], receipt['operation_id'])
                receipt['operation_id'] = 'f' * 32
                path.write_text(json.dumps(receipt))
                foreign = path.read_bytes()
                before = list(self.f.writes)
                with self.assertRaises(deploy.pg.Refused): deploy.reconcile(self.f.context, self.f.authority)
                self.assertEqual(foreign, path.read_bytes())
                self.assertEqual(before, self.f.writes)
                path.write_bytes(original)

    def test_swapped_database_parent_stops_migration_before_a_native_claim(self):
        self.f.through('database')
        receipt = self.f.read(self.f.db_path); receipt['operation_sha256'] = 'f' * 64
        self.f.db_path.write_text(json.dumps(receipt))
        with self.assertRaises(deploy.pg.Refused): deploy.run_migration(self.f.context, self.f.authority)
        self.assertEqual('migrate', self.f.authority.next_step())
        self.assertEqual(['database'], self.f.writes)

    def profile(self):
        value = {k: str(getattr(self.f.args, k)) for k in ('repo', 'commit', 'image_id', 'place', 'config', 'file_key')}
        value['runtime_key'] = [str(self.f.work / 'application.env')]
        value['secrets'] = None
        path = self.f.work / 'guide-profile.json'
        path.write_text(json.dumps(value)); path.chmod(0o600)
        return path

    def test_closed_profile_and_private_key_refuse_commands_or_unsafe_paths(self):
        path = self.profile()
        valid = deploy.read_profile(path)
        self.assertIsInstance(valid['repo'], Path)
        value = json.loads(path.read_text()); value['command'] = 'unreviewed provider action'
        path.write_text(json.dumps(value))
        with self.assertRaises(deploy.pg.Refused): deploy.read_profile(path)
        private = self.f.work / 'private'; private.mkdir(mode=0o700)
        key = private / 'binding.key'
        first = deploy._binding_key(key, create=True)
        self.assertEqual(32, len(first)); self.assertEqual(first, deploy._binding_key(key))
        self.assertEqual(0o600, key.stat().st_mode & 0o777)
        key.chmod(0o644)
        with self.assertRaises(deploy.pg.Refused): deploy._binding_key(key)
        repo = self.f.work / 'checkout'; repo.mkdir(); (repo / '.git').mkdir()
        with self.assertRaises(deploy.pg.Refused): deploy._binding_key(repo / 'binding.key', create=True)

    def test_status_with_missing_records_reports_only_missing_without_provider_work(self):
        profile = self.profile(); captured = io.StringIO()
        with patch.object(deploy, 'DeploymentContext') as context, redirect_stdout(captured):
            code = deploy.main(['status', '--profile', str(profile), '--evidence', str(self.f.work / 'not-created')])
        self.assertEqual(2, code); context.assert_not_called()
        self.assertIn('operation: missing', captured.getvalue())
        self.assertNotIn('synthetic-password', captured.getvalue())
        self.assertFalse((self.f.work / 'not-created').exists())

    def test_one_profile_guide_invokes_one_native_review_and_all_seven_steps(self):
        profile = self.profile()
        evidence = self.f.work / 'guide-evidence'
        reviews = []

        def context_factory(args, key, marker):
            self.f.args = args; self.f.key = key; self.f.file_marker = marker
            self.f.context.args = args; self.f.context.key = key; self.f.context.file_marker = marker
            self.f.selected['bindings']['credentials'] = deploy.deployment_bindings.credential_commitment(self.f.values, key)
            self.f.selected['file_test']['marker_sha256'] = hashlib.sha256(deploy.files.marker({'marker': marker})).hexdigest()
            self.f.selected['file_test']['object_key'] = deploy.files.object_key({'marker': marker})
            return self.f.context

        def native_review(plan, destination, gate):
            reviews.append(plan['operation_id'])
            at = datetime.now(timezone.utc)
            a = dict(schema_version='1.0', operation_id=plan['operation_id'], kind=plan['kind'],
                     plan_sha256=op.fingerprint(plan), review_sha256=op.fingerprint(plan['review']),
                     approved_at=at.isoformat(), expires_at=plan['expires_at'], method='foreground-operation',
                     confirmation='approve ' + op.short_hash(op.fingerprint(plan)), words='Synthetic guide fixture')
            op._write_private(destination, a, exclusive=True)

        def make_authority(context, plan, approval):
            remote_store = op.DirectoryClaims(self.f.work / 'guide-remote')
            def exchange(packet):
                if packet['action'] == 'snapshot': return {'receipts': remote_store.snapshot(packet['operation_id'])}
                if packet['action'] == 'create': remote_store.create(packet['receipt'])
                else: remote_store.replace(packet['expected_sha256'], packet['receipt'])
                return {'sha256': op.fingerprint(packet['receipt'])}
            self.f.authority = op.OperationAuthority(plan, approval, context.args.journal,
                op.RemoteClaims(exchange), bindings=context.fresh()['bindings'])
            return self.f.authority

        captured = io.StringIO()
        with patch.object(deploy, 'DeploymentContext', side_effect=context_factory), \
             patch.object(deploy.operation_plan, 'approve', side_effect=native_review), \
             patch.object(deploy, '_authority', side_effect=make_authority), \
             patch.object(deploy, '_confirm_resume') as confirm, redirect_stdout(captured):
            code = deploy.main(['guide', '--profile', str(profile), '--evidence', str(evidence)])
        self.assertEqual(0, code); self.assertEqual(1, len(reviews)); confirm.assert_not_called()
        self.assertEqual(7, len(self.f.authority.status()))
        self.assertEqual('verified', self.f.read(self.f.service_path)['state'])
        self.assertNotIn('synthetic-password', captured.getvalue())
        self.assertEqual(0o600, (evidence / 'binding.key').stat().st_mode & 0o777)


if __name__ == '__main__':
    unittest.main()
