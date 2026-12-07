"""Fixed Place templates reject unproved IDs and incomplete provider observations."""
# These are synthetic data and local stand-ins, never a person's approval or
# a live recipe result. No cloud, SSH, credentials, Docker or model is used.
import ast
import copy
from datetime import datetime, timezone, timedelta
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from contextlib import contextmanager, redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import place_guided_checks as fixture
import place_operation as operation
import place_operation_runtime as runtime

flow = fixture.flow
CORE_PATH = fixture.ROOT / '.agents/skills/setup-hosting/scripts/operation_plan.py'
spec = importlib.util.spec_from_file_location('place_operation_test_core', CORE_PATH)
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


def internal_reason(error):
    """Describe trusted source comparisons, never exception values or locals."""
    lines = [type(error).__name__]
    trace = error.__traceback__
    skills = fixture.ROOT / '.agents/skills'
    while trace is not None:
        frame = trace.tb_frame
        path = Path(frame.f_code.co_filename)
        if path.is_file() and skills in path.resolve().parents:
            source = path.read_text()
            location = str(path.resolve().relative_to(skills))
            lines.append(f'{location}:{trace.tb_lineno} in {frame.f_code.co_name}')
            # Include the whole condition when a multi-line require refused.
            calls = [node for node in ast.walk(ast.parse(source))
                     if isinstance(node, ast.Call) and node.args
                     and ((isinstance(node.func, ast.Name) and node.func.id == 'require')
                          or (isinstance(node.func, ast.Attribute) and node.func.attr == 'require'))
                     and node.lineno <= trace.tb_lineno <= node.end_lineno]
            for call in calls:
                lines.append('comparison: ' + ast.unparse(call.args[0]))
        trace = trace.tb_next
    return '\n'.join(lines)


def diagnostic_command(place, *args):
    import api
    reasons = []
    report = api.report_refusal
    def capture(error, gate=None):
        reasons.append(internal_reason(error))
        return report(error, gate)
    with patch.object(api, 'report_refusal', side_effect=capture):
        status, text = place.command(*args)
    if status:
        text += '\nInternal refusal diagnostics (source only):\n' + '\n'.join(reasons)
    return status, text


class Provider:
    def __init__(self):
        self.calls = []
        self.team = {'id': 0}
        self.rows = {
            'servers': [{'uuid': 'server-one', 'name': 'localhost', 'ip': 'host.docker.internal'}],
            'servers/server-one': {'uuid': 'server-one', 'name': 'localhost', 'ip': '127.0.0.1'},
            'servers/server-one/destinations': [{'uuid': 'destination-one', 'name': 'coolify', 'type': 'standalone',
                                                'server_uuid': 'server-one', 'network': 'coolify'}],
            'projects/project-one': {'uuid': 'project-one', 'name': 'test-place-infrastructure',
                'environments': [{'uuid': 'production-one', 'name': 'production'}]},
            'projects/project-one/production-one': {'uuid': 'production-one', 'name': 'production', 'id': 1,
                'services': [{'uuid': 'docktail-one', 'name': 'test-place-docktail'}],
                'applications': [], 'postgresqls': [], 'redis': [], 'mongodbs': [], 'mysqls': [], 'mariadbs': []},
            'services/docktail-one': {'uuid': 'docktail-one', 'name': 'test-place-docktail',
                'server': {'uuid': 'server-one'}, 'destination': {'uuid': 'destination-one'},
                'environment_id': 1, 'docker_compose_raw': flow.DOCKTAIL,
                'applications': [{'name': 'docktail', 'image': 'ghcr.io/marvinvr/docktail:1.8.6'}], 'databases': []},
        }

    def coolify_team(self): return copy.deepcopy(self.team)
    def registration_closed(self): return True
    def coolify_version(self): return '4.7.5'
    def coolify_url(self, path): return path
    coolify_token = 'synthetic-only'
    def request(self, method, path, token):
        assert method == 'GET'
        self.calls.append(path)
        return copy.deepcopy(self.rows[path])


class RuntimeProvider(Provider):
    def __init__(self):
        super().__init__()
        self.team['name'] = 'Root Team'
        self.closed = False
        self.projects = []
        self.variables = []
        self.variable_values = {}
        self.writes = []
        self.rows['projects/project-one/production-one']['services'] = []

    def registration_state(self): return 'claimed' if self.closed else 'open'
    def registration_closed(self): return self.closed
    def token_abilities(self): return None
    def firewall_rules(self, _): return []
    def request(self, method, path, token):
        if path == 'projects': return copy.deepcopy(self.projects)
        if path == 'services/docktail-one/envs':
            return [{'key': key, 'value': value, 'is_runtime': True, 'is_preview': False}
                    for key, value in self.variable_values.items()]
        return super().request(method, path, token)
    def create_project(self, name):
        self.writes.append('project')
        self.projects = [{'uuid': 'project-one', 'name': name}]
        return 'project-one'
    def create_service(self, body):
        role = 'docktail' if body['name'].endswith('-docktail') else 'canary'
        uuid = 'docktail-one' if role == 'docktail' else 'register-one'
        self.writes.append(role)
        self.rows['services/' + uuid] = {'uuid': uuid, 'name': body['name'],
            'server': {'uuid': 'server-one'}, 'destination': {'uuid': 'destination-one'},
            'environment_id': 1, 'docker_compose_raw': body['docker_compose_raw'], 'databases': [],
            'applications': [{'name': role, 'image': 'ghcr.io/marvinvr/docktail:1.8.6' if role == 'docktail' else 'traefik/whoami:v1.11.0'}]}
        self.rows['projects/project-one/production-one']['services'].append({'uuid': uuid, 'name': body['name']})
        return uuid
    def service_env_rows(self, uuid, key):
        return [{'is_set': key in self.variables, 'is_runtime': True, 'is_buildtime': True, 'is_preview': False}]
    service_env_state = service_env_rows
    def set_service_variable(self, method, uuid, key, value):
        assert method == 'PATCH' and uuid == 'docktail-one' and value
        self.writes.append(key); self.variables.append(key)
        self.variable_values[key] = value
    def start_service(self, uuid): self.writes.append('start-' + uuid)


class Checks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='host-place-operation-offline-')
        self.addCleanup(self.temp.cleanup)
        self.place = fixture.Place(Path(self.temp.name) / 'place', discovered=False)
        self.state = self.place.read()
        self.api = Provider()

    def test_complete_order_and_typed_parent_references(self):
        target = operation.initial_target(self.state)
        steps = operation.templates(flow, self.state, target)
        self.assertEqual(tuple(s['id'] for s in steps), operation.STEPS)
        self.assertEqual(steps[2]['inputs']['arguments']['project_uuid'],
                         {'$output': {'step': 'project', 'field': 'project_uuid', 'type': 'identity'}})
        self.assertEqual(steps[1]['inputs']['credential_binding'], operation.reference('claim', 'credential_binding'))
        self.assertEqual(steps[0]['outputs']['team_id'], 'identity')
        self.assertNotIn('COOLIFY_TEAM_TOKEN', json.dumps(steps))

    def test_initial_state_refuses_uncertainty_completed_or_inherited_ids(self):
        for field, value in [('uncertain', 'claim'), ('done', ['claim']), ('server_uuid', 'unproved')]:
            changed = dict(self.state, **{field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                operation.initial_target(changed)

    def test_target_change_cannot_reuse_compiled_templates(self):
        target = operation.initial_target(self.state)
        changed = copy.deepcopy(self.state)
        changed['config']['canary_name'] = 'another-service'
        with self.assertRaises(ValueError): operation.templates(flow, changed, target)

    def test_hmac_commitment_changes_with_key_consumer_or_value(self):
        first = operation.credential_binding(b'a' * 32, {'consumer': 'synthetic-value'})
        for key, values in [(b'b' * 32, {'consumer': 'synthetic-value'}),
                            (b'a' * 32, {'another': 'synthetic-value'}),
                            (b'a' * 32, {'consumer': 'changed-synthetic'})]:
            self.assertNotEqual(first, operation.credential_binding(key, values))

    def test_numeric_identity_refuses_boolean_and_noncanonical_text(self):
        self.assertEqual(operation.number_identity(0), '0')
        with self.assertRaises(ValueError): operation.number_identity(False)
        for value in ('00', '-1', 'team-zero'):
            with self.assertRaises(ValueError):
                operation.checked_outputs('claim', dict(team_id=value, server_uuid='server-one',
                    destination_uuid='destination-one', credential_binding='a' * 64))

    def test_progress_ids_need_matching_completed_outputs(self):
        observed = dict(team_id='0', server_uuid='server-one', destination_uuid='destination-one', credential_binding='a' * 64)
        changed = dict(self.state, done=['claim'], server_uuid='server-one', destination_uuid='destination-one')
        completed = {'claim': observed}
        self.assertEqual(operation.initial_state(changed, completed), self.state)
        with self.assertRaises(ValueError): operation.state_outputs(changed, {})
        changed['server_uuid'] = 'forged'
        with self.assertRaises(ValueError): operation.state_outputs(changed, completed)

    def test_localhost_has_independent_identity_and_unique_destination(self):
        self.assertEqual(operation.localhost(self.api), {'server_uuid': 'server-one', 'destination_uuid': 'destination-one'})
        self.api.rows['servers/server-one']['ip'] = '192.0.2.1'
        with self.assertRaises(ValueError): operation.localhost(self.api)
        self.api = Provider()
        self.api.rows['servers/server-one/destinations'] *= 2
        with self.assertRaises(ValueError): operation.localhost(self.api)
        for field in ('server_uuid', 'network'):
            api = Provider()
            api.rows['servers/server-one/destinations'][0][field] = 'another-target'
            with self.subTest(field=field), self.assertRaises(ValueError): operation.localhost(api)

    def test_project_readback_binds_team_name_and_production_identity(self):
        self.api.rows['projects/project-one/production-one']['services'] = []
        outputs = operation.project(self.api, '0', 'test-place-infrastructure', 'project-one')
        self.assertEqual(outputs, {'project_uuid': 'project-one', 'environment_uuid': 'production-one', 'environment_id': '1'})
        self.assertIn('projects/project-one/production-one', self.api.calls)
        for mutation in ('team', 'name', 'duplicate', 'environment'):
            api = Provider()
            api.rows['projects/project-one/production-one']['services'] = []
            if mutation == 'team': api.team['id'] = 1
            elif mutation == 'name': api.rows['projects/project-one']['name'] = 'another-project'
            elif mutation == 'duplicate': api.rows['projects/project-one']['environments'] *= 2
            else: api.rows['projects/project-one/production-one']['uuid'] = 'another-production'
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                operation.project(api, '0', 'test-place-infrastructure', 'project-one')

    def test_service_readback_binds_complete_definition_and_independent_container(self):
        body = dict(project_uuid='project-one', name='test-place-docktail', instant_deploy=False,
                    server_uuid='server-one', destination_uuid='destination-one', docker_compose_raw=flow.DOCKTAIL)
        project = {'project_uuid': 'project-one', 'environment_uuid': 'production-one', 'environment_id': '1'}
        observations = []
        def observer(*args): observations.append(args); return {'verified': True}
        self.assertEqual(operation.service(self.api, '0', body, project, 'docktail-one', observer, running=False),
                         {'service_uuid': 'docktail-one'})
        self.assertEqual(observations, [('docktail-one', 'docktail', 'ghcr.io/marvinvr/docktail:1.8.6', False)])
        for mutation in ('compose', 'destination', 'ports', 'duplicate', 'container'):
            api = Provider()
            if mutation == 'compose': api.rows['services/docktail-one']['docker_compose_raw'] += '\n'
            elif mutation == 'destination': api.rows['services/docktail-one']['destination']['uuid'] = 'another-destination'
            elif mutation == 'ports': api.rows['services/docktail-one']['applications'][0]['ports'] = '80:80'
            elif mutation == 'duplicate': api.rows['projects/project-one/production-one']['services'] *= 2
            callback = (lambda *args: {'verified': False}) if mutation == 'container' else observer
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                operation.service(api, '0', body, project, 'docktail-one', callback, running=False)

    def native(self):
        bindings = {key: 'a' * 64 for key in core.BINDINGS}
        bindings['target'] = operation.fingerprint(operation.initial_target(self.state))
        now = datetime.now(timezone.utc)
        plan = operation.build_plan(flow, core, self.state, bindings, created_at=now.isoformat())
        approval = dict(schema_version='1.0', operation_id=plan['operation_id'], kind=plan['kind'],
            plan_sha256=core.fingerprint(plan), review_sha256=core.fingerprint(plan['review']),
            approved_at=plan['created_at'], expires_at=plan['expires_at'], method='foreground-operation',
            confirmation='approve ' + core.short_hash(core.fingerprint(plan)), words='Synthetic offline fixture only')
        authority = core.OperationAuthority(plan, approval, Path(self.temp.name).resolve() / 'local',
            core.DirectoryClaims(Path(self.temp.name).resolve() / 'remote-stand-in'), bindings=bindings, now=now)
        return authority, bindings

    def test_native_parent_authority_rejects_changed_late_team_and_token(self):
        authority, bindings = self.native()
        inputs = operation.actual_inputs(flow, self.state, 'claim', {})
        authority.begin('claim', inputs, bindings=bindings)
        authority.dispatched('claim', inputs, bindings=bindings)
        output = dict(team_id='0', credential_binding='b' * 64, **operation.localhost(self.api))
        authority.complete('claim', output, evidence_sha256=core.fingerprint(output))
        self.state.update(done=['claim'], server_uuid='server-one', destination_uuid='destination-one')
        for team_id, token in [('1', 'b' * 64), ('0', 'c' * 64)]:
            actual = operation.actual_inputs(flow, self.state, 'project', {'claim': output},
                observed_team=team_id, observed_credential_binding=token)
            with self.subTest(team_id=team_id), self.assertRaises(core.OperationRefused):
                authority.begin('project', actual, bindings=bindings)
        self.assertEqual(len(authority.status()), 1)

    def test_resource_slot_is_stable_across_profile_changes_but_not_target_changes(self):
        slot = operation.resource_slot(self.state)
        changed = copy.deepcopy(self.state)
        changed['config']['canary_name'] = 'another-name'
        self.assertEqual(operation.resource_slot(changed), slot)
        changed['record']['infrastructure']['server_id'] += 1
        self.assertNotEqual(operation.resource_slot(changed), slot)

    def runtime_case(self, exercise, *, prepare=True):
        provider = RuntimeProvider()
        gate = self.place.gate
        self.place.protected(**{name: 'synthetic-only' for name in runtime.INITIAL_CREDENTIALS}, COOLIFY_TEAM_TOKEN='synthetic-team')
        evidence = Path(self.temp.name).resolve() / 'evidence'
        evidence.mkdir(mode=0o700)
        args = SimpleNamespace(operation=str(evidence / 'operation.json'), approval=None,
                               progress=str(self.place.progress), secrets=None)
        remote = core.DirectoryClaims(evidence / 'remote-stand-in')
        approvals = []
        confirmations = []

        def exchange(packet):
            if packet['action'] == 'snapshot': return {'receipts': remote.snapshot(packet['operation_id'])}
            if packet['action'] == 'create': remote.create(packet['receipt'])
            else: remote.replace(packet['expected_sha256'], packet['receipt'])
            return {'sha256': core.fingerprint(packet['receipt'])}

        transport = SimpleNamespace(OperationSSH=lambda *args: exchange, TransportRefused=ValueError)
        def fixed_bindings(flow, selected_gate, state, completed, key, values):
            original = operation.initial_state(state, completed)
            result = {k: 'a' * 64 for k in core.BINDINGS}
            result['target'] = core.fingerprint(operation.initial_target(original))
            result['credentials'] = operation.credential_binding(key, values)
            return result

        def approve(plan, path, selected_gate):
            approvals.append(plan['operation_id'])
            core._write_private(path, dict(schema_version='1.0', operation_id=plan['operation_id'], kind=plan['kind'],
                plan_sha256=core.fingerprint(plan), review_sha256=core.fingerprint(plan['review']),
                approved_at=plan['created_at'], expires_at=plan['expires_at'], method='foreground-operation',
                confirmation='approve ' + core.short_hash(core.fingerprint(plan)), words='Synthetic offline fixture only'), exclusive=True)

        def hidden(selected_gate, label):
            if 'type exactly "claimed' in label:
                confirmations.append('claim'); provider.closed = True
                return 'claimed test-place'
            return 'synthetic-team'

        @contextmanager
        def terminal(): yield SimpleNamespace()
        def typed(tty, label, **kwargs):
            confirmations.append('continue' if kwargs['expected'] == 'continue' else 'team')
            return kwargs['expected']

        with patch.object(runtime, 'modules', return_value=(core, transport)), \
             patch.object(runtime, 'bindings', side_effect=fixed_bindings), \
             patch.object(runtime, 'API', return_value=provider), \
             patch.object(runtime, 'hidden_value', side_effect=hidden), \
             patch.object(runtime, 'container_observer', return_value=lambda *args: {'verified': True}), \
             patch.object(runtime.Session, 'canary', return_value=(lambda _: {'ports': ['tcp:443']}, lambda: True)), \
             patch.object(flow, 'reopen_claim'), patch.object(core, 'approve', side_effect=approve), \
             patch.object(flow, 'approval_gate', return_value=gate), \
             patch.object(gate, 'terminal', terminal), patch.object(gate, 'typed', side_effect=typed), \
             patch('console_pages.claim_pages'), patch('secret_checks.docktail_pair'), redirect_stdout(io.StringIO()) as output:
            session = runtime.Session(flow, fixture.stages.flow.load_reader(), gate, args)
            if prepare:
                session.plan()
                session.open(reviewing=True)
                session.open()
            exercise(session, provider, approvals, confirmations, evidence)
            for value in ('synthetic-only', 'synthetic-team'):
                self.assertNotIn(value, output.getvalue())

    def test_native_session_completes_nine_stages_under_one_parent_without_child_approvals(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            session.run()
            self.assertEqual(self.place.read()['done'], flow.STEPS)
            self.assertIsNone(self.place.read()['uncertain'])
            self.assertEqual(len(session.authority.status()), 9)
            self.assertEqual(len(approvals), 1)
            self.assertEqual(confirmations, ['claim', 'team'])
            self.assertEqual(len(provider.writes), 7)
            self.assertEqual(len(list(evidence.glob('*approval.json'))), 1)
            before = self.place.progress.read_bytes()
            session.run()
            self.assertEqual(before, self.place.progress.read_bytes())
            self.assertEqual(len(provider.writes), 7)
        self.runtime_case(exercise)

    def test_cold_claim_waits_for_owner_then_reloads_fresh_instance_token(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            from api import hidden_value as protected_input
            ready = {'owner': False, 'pre_owner_reads': 0, 'old_token_reads': 0, 'claim_prompts': 0}
            settings = Path(self.place.read()['config']['secrets'])
            # The earlier Place's token exists when the operation is reviewed.
            self.assertIn('COOLIFY_TEAM_TOKEN=synthetic-team', settings.read_text())
            def owner_input(gate, label):
                if 'type exactly "claimed' in label:
                    ready['claim_prompts'] += 1
                    settings.write_text(settings.read_text().replace('COOLIFY_TEAM_TOKEN=synthetic-team',
                                                                  'COOLIFY_TEAM_TOKEN=fresh-instance-fixture'))
                    ready['owner'] = True
                    provider.closed = True
                    confirmations.append('claim')
                    return 'claimed test-place'
                return protected_input(gate, label)
            def selected_api(record, cloud, token=None):
                provider.coolify_token = token
                return provider
            def read_team():
                if not ready['owner']:
                    ready['pre_owner_reads'] += 1
                    raise HTTPError('http://fixture.invalid/api/v1/team', 401, 'Synthetic unclaimed instance', {}, None)
                if provider.coolify_token != 'fresh-instance-fixture':
                    ready['old_token_reads'] += 1
                    raise HTTPError('http://fixture.invalid/api/v1/team', 401, 'Synthetic old token', {}, None)
                return dict(provider.team)
            with patch.object(runtime, 'hidden_value', side_effect=owner_input), \
                 patch.object(runtime, 'API', side_effect=selected_api), \
                 patch.object(provider, 'coolify_team', side_effect=read_team):
                session.run()
            self.assertEqual(ready, {'owner': True, 'pre_owner_reads': 0, 'old_token_reads': 0, 'claim_prompts': 1})
            self.assertEqual(self.place.read()['done'], flow.STEPS)
            self.assertIsNone(self.place.read()['uncertain'])
            self.assertEqual(len(approvals), 1)
            self.assertEqual(confirmations, ['claim', 'team'])
        self.runtime_case(exercise)

    def test_native_guide_cli_prepares_reviews_and_runs_without_hand_built_stage_arguments(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            status, text = self.place.command('guide', '--operation', session.path)
            self.assertEqual(status, 0, text)
            self.assertIn('The native Place operation completed', text)
            self.assertEqual(self.place.read()['done'], flow.STEPS)
            self.assertEqual(len(approvals), 1)
            self.assertEqual(len(list(evidence.glob('*approval.json'))), 1)
            self.assertEqual(confirmations, ['claim', 'team'])
        self.runtime_case(exercise, prepare=False)

    def test_bare_native_guide_uses_private_automatic_storage_and_resumes_same_operation(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            home = evidence / 'owner-home'
            with patch.object(runtime.Path, 'home', return_value=home):
                status, text = diagnostic_command(self.place, 'guide', '--operation')
                self.assertEqual(status, 0, text)
                folder = home / '.local/share/ai-host-kit/operations' / operation.resource_slot(self.state)
                self.assertTrue((folder / 'plan.json').is_file())
                self.assertEqual((folder / 'plan.json.key').stat().st_mode & 0o777, 0o600)
                self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
                self.assertEqual(len(approvals), 1)
                before = self.place.progress.read_bytes()
                status, text = diagnostic_command(self.place, 'guide', '--operation')
                self.assertEqual(status, 0, text)
                self.assertEqual(self.place.progress.read_bytes(), before)
                self.assertEqual(len(approvals), 1)
                self.assertEqual(len(provider.writes), 7)
                self.assertEqual(confirmations, ['claim', 'team'])
        self.runtime_case(exercise, prepare=False)

    def test_native_cli_diagnostics_name_record_comparison_without_values(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            verify = runtime.Session.verify
            secret = 'synthetic-diagnostic-secret'
            def edit(active, step, *args, **kwargs):
                result = verify(active, step, *args, **kwargs)
                if step == 'record':
                    state = self.place.read()
                    state['config']['canary_name'] = secret
                    flow.save(self.place.progress, state)
                return result
            with patch.object(runtime.Session, 'verify', edit):
                status, text = diagnostic_command(self.place, 'guide', '--operation', session.path)
            self.assertNotEqual(status, 0)
            self.assertIn('Stopped: setup inputs, approval or transport failed; values withheld', text)
            self.assertIn('Internal refusal diagnostics (source only):\nRefused\n', text)
            self.assertIn('in completion_check', text)
            self.assertIn('comparison: self.state() == expected', text)
            self.assertNotIn(secret, text)
            self.assertEqual(self.place.read()['uncertain'], 'record')
            # Even an arbitrary exception message is excluded from diagnostics.
            try:
                raise ValueError(secret)
            except ValueError as error:
                self.assertEqual(internal_reason(error), 'ValueError')
        self.runtime_case(exercise, prepare=False)

    def test_lost_project_reply_without_identifier_stays_held_without_resending(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            create = provider.create_project
            def lost(name): create(name); raise OSError('synthetic lost reply')
            with patch.object(provider, 'create_project', side_effect=lost):
                with self.assertRaises(OSError): session.run()
            self.assertEqual(self.place.read()['uncertain'], 'project')
            self.assertEqual(provider.writes.count('project'), 1)
            with self.assertRaises(ValueError): session.run()
            with self.assertRaises(ValueError): session.reconcile()
            self.assertEqual(provider.writes.count('project'), 1)
            self.assertEqual(self.place.read()['done'], ['claim'])
            self.assertEqual(len(approvals), 1)
        self.runtime_case(exercise)

    def test_known_service_reply_persisted_before_failed_readback_reconciles_exact_id(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            verify = session.verify
            def lost(step, *args, **kwargs):
                if step == 'docktail': raise OSError('synthetic interrupted read-back')
                return verify(step, *args, **kwargs)
            with patch.object(session, 'verify', side_effect=lost):
                with self.assertRaises(OSError): session.run()
            self.assertEqual(self.place.read()['uncertain'], 'docktail')
            pending = session.pending_path('docktail')
            self.assertEqual(json.loads(pending.read_text())['uuid'], 'docktail-one')
            self.assertEqual(pending.stat().st_mode & 0o777, 0o600)
            retained = pending.read_bytes()
            changed = json.loads(retained); changed['uuid'] = 'another-service'
            flow.save(pending, changed)
            with self.assertRaises(ValueError): session.reconcile()
            pending.write_bytes(retained)  # Restore synthetic evidence only.
            provider.rows['services/docktail-one']['docker_compose_raw'] += '\nchanged'
            with self.assertRaises(ValueError): session.reconcile()
            self.assertEqual(provider.writes.count('docktail'), 1)
            self.assertEqual(self.place.read()['uncertain'], 'docktail')
            # Restore the synthetic provider fixture, never a production repair.
            provider.rows['services/docktail-one']['docker_compose_raw'] = flow.DOCKTAIL
            session.reconcile(); session.run()
            self.assertEqual(provider.writes.count('docktail'), 1)
            self.assertEqual(self.place.read()['done'], flow.STEPS)
        self.runtime_case(exercise)

    def test_unaccepted_project_request_cannot_adopt_foreign_same_name_project(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            with patch.object(provider, 'create_project', side_effect=OSError('synthetic unaccepted request')):
                with self.assertRaises(OSError): session.run()
            provider.projects = [{'uuid': 'project-one', 'name': 'test-place-infrastructure'}]
            provider.rows['projects/project-one/production-one']['services'] = [{'uuid': 'foreign-tool', 'name': 'foreign-tool'}]
            with self.assertRaises(ValueError): session.reconcile()
            self.assertEqual(provider.writes, [])
            self.assertEqual(self.place.read()['done'], ['claim'])
            self.assertEqual(self.place.read()['uncertain'], 'project')
            self.assertFalse(session.pending_path('project').exists())
        self.runtime_case(exercise)

    def test_known_project_reply_persisted_before_readback_failure_reconciles_exact_id(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            verify = session.verify
            def lost(step, *args, **kwargs):
                if step == 'project': raise OSError('synthetic interrupted read-back')
                return verify(step, *args, **kwargs)
            with patch.object(session, 'verify', side_effect=lost):
                with self.assertRaises(OSError): session.run()
            pending = session.pending_path('project')
            self.assertEqual(json.loads(pending.read_text())['uuid'], 'project-one')
            self.assertEqual(pending.stat().st_mode & 0o777, 0o600)
            session.reconcile(); session.run()
            self.assertEqual(provider.writes.count('project'), 1)
            self.assertEqual(self.place.read()['done'], flow.STEPS)
        self.runtime_case(exercise)

    def test_lost_oauth_reply_needs_actual_value_equality_not_set_flags(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            write = provider.set_service_variable
            def lost(*args): write(*args); raise OSError('synthetic lost credential reply')
            with patch.object(provider, 'set_service_variable', side_effect=lost):
                with self.assertRaises(OSError): session.run()
            name = 'TAILSCALE_OAUTH_CLIENT_ID'
            self.assertEqual(self.place.read()['uncertain'], 'oauth-id')
            provider.variable_values[name] = 'masked-provider-value'
            with self.assertRaises(ValueError): session.reconcile()
            self.assertEqual(provider.writes.count(name), 1)
            self.assertEqual(self.place.read()['uncertain'], 'oauth-id')
            provider.variable_values[name] = 'synthetic-only'
            session.reconcile(); session.run()
            self.assertEqual(provider.writes.count(name), 1)
            self.assertEqual(self.place.read()['done'], flow.STEPS)
        self.runtime_case(exercise)

    def test_changed_credential_between_begin_and_dispatch_sends_no_project_write(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            begin = session.authority.begin
            def change(step, *args, **kwargs):
                result = begin(step, *args, **kwargs)
                if step == 'project':
                    settings = Path(self.place.read()['config']['secrets'])
                    settings.write_text(settings.read_text().replace('HETZNER_PROJECT_TOKEN=synthetic-only',
                                                                    'HETZNER_PROJECT_TOKEN=changed-synthetic'))
                return result
            with patch.object(session.authority, 'begin', side_effect=change):
                with self.assertRaises(ValueError): session.run()
            self.assertEqual(self.place.read()['uncertain'], 'project')
            self.assertNotIn('project', provider.writes)
            self.assertEqual(session.authority.status()[-1]['write_state'], 'not-sent')
        self.runtime_case(exercise)

    def test_identical_credentials_from_another_profile_reference_need_new_review(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            begin = session.authority.begin
            def change(step, *args, **kwargs):
                result = begin(step, *args, **kwargs)
                if step == 'project':
                    settings = Path(self.place.read()['config']['secrets'])
                    alternative = settings.with_name('another-profile.env')
                    alternative.write_bytes(settings.read_bytes()); alternative.chmod(0o600)
                    session.args.secrets = str(alternative)
                return result
            with patch.object(session.authority, 'begin', side_effect=change):
                with self.assertRaises(ValueError): session.run()
            self.assertNotIn('project', provider.writes)
            self.assertEqual(self.place.read()['uncertain'], 'project')
        self.runtime_case(exercise)

    def test_existing_unused_parent_requires_visible_continuation_before_claim(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            restarted = runtime.Session(flow, session.reader, session.gate, session.args)
            restarted.open()
            with patch.object(session.gate, 'typed', return_value=''):
                with self.assertRaises(ValueError): restarted.run()
            self.assertEqual(provider.writes, [])
            self.assertEqual(restarted.authority.status(), [])
            self.assertEqual(self.place.read()['done'], [])
            captured = io.StringIO()
            with redirect_stdout(captured): restarted.run()
            self.assertIn('Earlier approval time:', captured.getvalue())
            self.assertIn('Synthetic offline fixture only', captured.getvalue())
            self.assertEqual(confirmations, ['continue', 'claim', 'team'])
            self.assertEqual(len(approvals), 1)
        self.runtime_case(exercise)

    def test_dependency_digest_refuses_links_empty_and_oversized_files(self):
        root = Path(self.temp.name).resolve()
        source = root / 'helper.py'; source.write_text('fixture helper bytes')
        self.assertEqual(len(runtime.dependency_digest(source)), 64)
        linked = root / 'linked.py'; linked.symlink_to(source)
        with self.assertRaises(OSError): runtime.dependency_digest(linked)
        empty = root / 'empty.py'; empty.write_bytes(b'')
        with self.assertRaises(ValueError): runtime.dependency_digest(empty)
        large = root / 'large.py'
        with large.open('wb') as output: output.truncate(2097153)
        with self.assertRaises(ValueError): runtime.dependency_digest(large)

    def test_manifest_binds_reader_requirements_and_recipe_lock_and_rejects_redirects(self):
        root = Path(self.temp.name).resolve() / 'installed'
        recipe = root / 'recipes/coolify-hetzner'
        scripts = recipe / 'scripts'; scripts.mkdir(parents=True)
        gate_folder = root / 'setup-hosting/scripts'; gate_folder.mkdir(parents=True)
        resources = gate_folder.parent / 'resources'; resources.mkdir()
        lock = recipe / 'tofu/hetzner-server/.terraform.lock.hcl'; lock.parent.mkdir(parents=True)
        lock.write_text('fixture provider lock')
        runtime_path = scripts / 'place_operation_runtime.py'; runtime_path.write_text('fixture runtime')
        gate_path = gate_folder / 'approval_gate.py'; gate_path.write_text('fixture gate')
        reader = resources / 'record_validation.py'; reader.write_text('fixture reader before')
        (resources / 'schema-requirements.txt').write_text('fixture requirements')
        (resources / 'operation-plan.schema.json').write_text('{"type":"object"}')
        selected_gate = SimpleNamespace(__file__=str(gate_path))
        with patch.object(runtime, '__file__', str(runtime_path)):
            before = runtime.implementation(selected_gate)
            self.assertIn('resources/record_validation.py', before)
            self.assertIn('resources/schema-requirements.txt', before)
            self.assertIn('recipe/tofu/hetzner-server/.terraform.lock.hcl', before)
            reader.write_text('fixture reader after')
            after = runtime.implementation(selected_gate)
            self.assertNotEqual(before['resources/record_validation.py'], after['resources/record_validation.py'])
            self.assertNotEqual(core.fingerprint(before), core.fingerprint(after))
            redirected = resources / 'redirected'; redirected.symlink_to(scripts, target_is_directory=True)
            with self.assertRaises(ValueError): runtime.implementation(selected_gate)

    def test_changed_project_between_begin_and_dispatch_sends_no_service_write(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            begin = session.authority.begin
            def change(step, *args, **kwargs):
                result = begin(step, *args, **kwargs)
                if step == 'docktail':
                    provider.rows['projects/project-one/production-one']['uuid'] = 'another-environment'
                return result
            with patch.object(session.authority, 'begin', side_effect=change):
                with self.assertRaises(ValueError): session.run()
            self.assertEqual(self.place.read()['uncertain'], 'docktail')
            self.assertNotIn('docktail', provider.writes)
            self.assertEqual(session.authority.status()[-1]['write_state'], 'not-sent')
        self.runtime_case(exercise)

    def test_completed_receipt_repairs_interrupted_progress_without_repeating_write(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            advance = session.advance
            def lost(step, output):
                if step == 'project': raise OSError('synthetic progress save interruption')
                return advance(step, output)
            with patch.object(session, 'advance', side_effect=lost):
                with self.assertRaises(OSError): session.run()
            self.assertEqual(self.place.read()['uncertain'], 'project')
            self.assertEqual(session.authority.status()[-1]['state'], 'completed')
            session.run()
            self.assertEqual(self.place.read()['done'], flow.STEPS)
            self.assertEqual(provider.writes.count('project'), 1)
            self.assertEqual(len(approvals), 1)
        self.runtime_case(exercise)

    def test_remote_completion_repairs_only_original_local_mirror_without_resend(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            replace = session.authority.journal.replace
            def lost(expected, receipt):
                if receipt['step'] == 'project' and receipt['state'] == 'completed':
                    raise OSError('synthetic local mirror interruption')
                return replace(expected, receipt)
            with patch.object(session.authority.journal, 'replace', side_effect=lost):
                with self.assertRaises(OSError): session.run()
            self.assertEqual(self.place.read()['uncertain'], 'project')
            with self.assertRaises(ValueError): session.run()
            session.reconcile(); session.run()
            self.assertEqual(self.place.read()['done'], flow.STEPS)
            self.assertEqual(provider.writes.count('project'), 1)
        self.runtime_case(exercise)

    def test_progress_edit_after_record_readback_cannot_complete_or_clear_uncertainty(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            verify = session.verify
            def edit(step, *args, **kwargs):
                result = verify(step, *args, **kwargs)
                if step == 'record':
                    state = self.place.read(); state['config']['canary_name'] = 'edited-after-readback'
                    flow.save(self.place.progress, state)
                return result
            with patch.object(session, 'verify', side_effect=edit):
                with self.assertRaises(ValueError): session.run()
            state = self.place.read()
            self.assertEqual(state['uncertain'], 'record')
            self.assertEqual(state['done'], flow.STEPS[:-1])
            self.assertEqual(state['config']['canary_name'], 'edited-after-readback')
            self.assertEqual(session.authority.status()[-1]['state'], 'uncertain')
        self.runtime_case(exercise)

    def test_progress_edit_during_reconciliation_is_not_overwritten(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            verify = session.verify
            def lost(step, *args, **kwargs):
                if step == 'project': raise OSError('synthetic interrupted read-back')
                return verify(step, *args, **kwargs)
            with patch.object(session, 'verify', side_effect=lost):
                with self.assertRaises(OSError): session.run()
            verify = session.verify
            def edit(*args, **kwargs):
                result = verify(*args, **kwargs)
                state = self.place.read(); state['config']['canary_name'] = 'edited-during-reconcile'
                flow.save(self.place.progress, state)
                return result
            with patch.object(session, 'verify', side_effect=edit):
                with self.assertRaises(ValueError): session.reconcile()
            self.assertEqual(self.place.read()['uncertain'], 'project')
            self.assertEqual(self.place.read()['config']['canary_name'], 'edited-during-reconcile')
            self.assertEqual(session.authority.status()[-1]['state'], 'uncertain')
            self.assertEqual(provider.writes.count('project'), 1)
        self.runtime_case(exercise)

    def test_choice_edit_after_record_readback_cannot_be_recorded_as_complete(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            verify = session.verify
            def edit(step, *args, **kwargs):
                result = verify(step, *args, **kwargs)
                if step == 'record':
                    record = json.loads(self.place.choice.read_text())
                    record['place']['organisation'] = 'edited-after-readback'
                    flow.save(self.place.choice, record)
                return result
            with patch.object(session, 'verify', side_effect=edit):
                with self.assertRaises(ValueError): session.run()
            self.assertEqual(self.place.read()['uncertain'], 'record')
            self.assertEqual(self.place.read()['done'], flow.STEPS[:-1])
            self.assertEqual(session.authority.status()[-1]['state'], 'uncertain')
            self.assertEqual(json.loads(self.place.choice.read_text())['place']['organisation'], 'edited-after-readback')
        self.runtime_case(exercise)

    def test_expired_operation_creates_no_step_claim_and_sends_no_write(self):
        def exercise(session, provider, approvals, confirmations, evidence):
            expiry = datetime.fromisoformat(session.plan_record['expires_at'])
            session.authority.clock = lambda: expiry + timedelta(seconds=1)
            with self.assertRaises(ValueError): session.run()
            self.assertEqual(session.authority.status(), [])
            self.assertEqual(provider.writes, [])
            self.assertEqual(self.place.read()['done'], [])
            self.assertIsNone(self.place.read()['uncertain'])
        self.runtime_case(exercise)

    def test_private_binding_key_refuses_substitution_and_unsafe_permissions(self):
        folder = Path(self.temp.name).resolve() / 'keys'
        folder.mkdir(mode=0o700)
        path = folder / 'binding.key'
        self.assertEqual(runtime.key_file(path, self.place.gate, create=True, material=b'a' * 32), b'a' * 32)
        with self.assertRaises(FileExistsError): runtime.key_file(path, self.place.gate, create=True)
        path.chmod(0o644)
        with self.assertRaises(ValueError): runtime.key_file(path, self.place.gate)
        path.chmod(0o600)
        link = folder / 'symlink.key'; link.symlink_to(path)
        with self.assertRaises(OSError): runtime.key_file(link, self.place.gate)
        folder.chmod(0o755)
        with self.assertRaises(ValueError): runtime.key_file(path, self.place.gate)
        folder.chmod(0o700)
        self.assertEqual(path.read_bytes(), b'a' * 32)

    def test_native_guide_without_terminal_prepares_nothing_and_makes_no_reads(self):
        @contextmanager
        def absent():
            raise self.place.gate.InputRefused('Approval needs your foreground terminal.')
            yield
        destination = Path(self.temp.name).resolve() / 'not-created' / 'operation.json'
        with patch.object(flow, 'approval_gate', return_value=self.place.gate), \
             patch.object(self.place.gate, 'terminal', absent), \
             patch.object(runtime, 'API', side_effect=AssertionError('No provider call permitted')):
            status, text = self.place.command('guide', '--operation', destination)
        self.assertNotEqual(status, 0)
        self.assertFalse(destination.parent.exists())
        self.assertIn('foreground terminal', text)

    def test_fixed_container_observer_refuses_ports_mounts_route_and_daemon_failure(self):
        request = {'action': 'snapshot', 'service_uuid': 'register-one', 'role': 'canary',
                   'image': 'traefik/whoami:v1.11.0', 'running': True, 'service_name': 'place-canary'}
        container = {'State': {'Running': True}, 'Config': {'Image': request['image'],
            'Env': ['PRIVATE_VALUE=synthetic-never-print'], 'Labels': {
                'docktail.service.enable': 'true', 'docktail.service.name': 'place-canary',
                'docktail.service.port': '80', 'docktail.service.service-port': '443',
                'docktail.service.protocol': 'http'}}, 'HostConfig': {'PortBindings': {},
                'NetworkMode': 'register-one', 'PublishAllPorts': False},
            'NetworkSettings': {'Ports': {'80/tcp': None}, 'Networks': {'register-one': {'NetworkID': 'n1'}}}, 'Mounts': []}
        def observe(packet, node, *, metadata=b'101', inspect_exit=0, list_exit=0, driver='bridge'):
            class Response:
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def read(self, limit): return metadata
            opener = SimpleNamespace(open=lambda *args, **kwargs: Response())
            def docker(command, **kwargs):
                if command[1] == 'network':
                    return SimpleNamespace(returncode=0, stdout=json.dumps([{'Name': 'register-one', 'Id': 'n1', 'Driver': driver}]).encode())
                if command[2] == 'inspect': return SimpleNamespace(returncode=inspect_exit, stdout=json.dumps([node]).encode())
                return SimpleNamespace(returncode=list_exit, stdout=b'')
            out = io.StringIO()
            with patch('urllib.request.build_opener', return_value=opener), patch('subprocess.run', side_effect=docker), \
                 patch.object(fixture.sys, 'argv', ['observer', '101']), \
                 patch.object(fixture.sys, 'stdin', io.StringIO(json.dumps(packet))), redirect_stdout(out):
                try: exec(runtime.CONTAINER_OBSERVER, {})
                except SystemExit as error: return error.code, out.getvalue()
            return 0, out.getvalue()
        code, result = observe(request, container)
        self.assertEqual(code, 0); self.assertEqual(json.loads(result), {'verified': True})
        self.assertNotIn('synthetic-never-print', result)
        for kind in ('ports', 'mounts', 'route'):
            changed = copy.deepcopy(container)
            if kind == 'ports': changed['HostConfig']['PortBindings'] = {'80/tcp': [{'HostPort': '80'}]}
            elif kind == 'mounts': changed['Mounts'] = [{'Destination': '/extra'}]
            else: changed['Config']['Labels']['docktail.service.name'] = 'another-service'
            with self.subTest(kind=kind): self.assertNotEqual(observe(request, changed)[0], 0)
        for mode in ('host', 'none', 'container:another', 'bridge'):
            changed = copy.deepcopy(container); changed['HostConfig']['NetworkMode'] = mode
            with self.subTest(mode=mode): self.assertNotEqual(observe(request, changed)[0], 0)
        changed = copy.deepcopy(container); changed['HostConfig']['PublishAllPorts'] = True
        self.assertNotEqual(observe(request, changed)[0], 0)
        changed = copy.deepcopy(container); changed['NetworkSettings']['Networks']['another'] = {'NetworkID': 'other'}
        self.assertNotEqual(observe(request, changed)[0], 0)
        changed = copy.deepcopy(container); changed['NetworkSettings']['Networks']['register-one']['NetworkID'] = 'foreign'
        self.assertNotEqual(observe(request, changed)[0], 0)
        self.assertNotEqual(observe(request, container, driver='overlay')[0], 0)
        self.assertNotEqual(observe(request, container, metadata=b'999')[0], 0)
        stopped = dict(request, running=False)
        self.assertEqual(observe(stopped, container, inspect_exit=1)[0], 0)
        self.assertNotEqual(observe(stopped, container, inspect_exit=1, list_exit=1)[0], 0)


if __name__ == '__main__': unittest.main()
