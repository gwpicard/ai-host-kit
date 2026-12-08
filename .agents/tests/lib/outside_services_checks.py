"""Check Supabase declarations, private container selection and the recovery exception offline."""
# Guards recovery consent binding, secret build exclusion, legacy declarations and approval-time changes.
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / '.agents/skills/go-live/scripts'))
sys.path.insert(0, str(ROOT / '.agents/skills/check-live/scripts'))
import supabase_runtime as runtime
import record_host
import tool_health
import local_preview
import hosted_preview_database
host_fit = runtime.host_fit


def fixture():
    return json.loads((ROOT / '.agents/tests/fixtures/contracts/handover/supabase.json').read_text())


class Outside(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='ahk-outside-test-')
        self.work = Path(self.tmp.name).resolve()
        self.tool = fixture()
        self.acceptance = dict(words='I accept that Supabase owns recovery.', by='A person', at='2026-12-08T10:00:00Z')
        value = self.address_record()
        value['gaps'][0].update(status='accepted', acceptance=self.acceptance)
        self.reviews = host_fit.bind_recovery(value, 'supabase.recovery', self.tool)

    def tearDown(self):
        self.tmp.cleanup()

    def file(self, name, value):
        path = self.work / name
        path.write_text(json.dumps(value))
        return path

    def test_contract_compatibility_and_setting_names(self):
        host_fit.checked('handover', self.tool)
        legacy = host_fit.handover(ROOT / '.agents/tests/fixtures/contracts/handover/valid-1-1.json')
        legacy['config'].append(dict(legacy['config'][0]))
        host_fit.checked('handover', legacy)
        unlisted = copy.deepcopy(self.tool)
        unlisted['config'].append(dict(unlisted['config'][-1]))
        host_fit.checked('handover', unlisted)
        cases = []
        bad = copy.deepcopy(self.tool); bad['outside_services'][0]['config_names'].append('ABSENT_SETTING'); cases.append(bad)
        bad = copy.deepcopy(self.tool); bad['config'].append(dict(bad['config'][0])); cases.append(bad)
        bad = copy.deepcopy(self.tool); bad['config'][0]['phase'] = 'runtime'; cases.append(bad)
        bad = copy.deepcopy(self.tool); bad['config'][0]['kind'] = 'secret'; cases.append(bad)
        bad = copy.deepcopy(self.tool); bad['config'][2].update(kind='setting', phase='build'); cases.append(bad)
        for bad in cases:
            with self.assertRaises(ValueError):
                host_fit.checked('handover', bad)

    def test_current_reader_names_the_update_for_an_old_schema(self):
        path = self.file('handover.json', self.tool)
        original = host_fit.rv.read_json
        schema = original(host_fit.RESOURCES / host_fit.rv.SCHEMAS['handover'])
        schema['properties'].pop('outside_services')
        def read(path):
            return schema if str(path).endswith('handover.schema.json') else original(path)
        output = io.StringIO()
        with patch.object(host_fit.rv, 'read_json', side_effect=read), contextlib.redirect_stdout(output):
            self.assertEqual(1, host_fit.rv.validate('handover', path))
        self.assertIn('newer AI Host Kit with schema 1.2 support', output.getvalue())

    def test_service_secrets_are_runtime_secrets_even_when_unlisted(self):
        for name in ('SUPABASE_SECRET_KEY', 'SUPABASE_SERVICE_ROLE_KEY', 'CUSTOM_SECRET_VALUE', 'CUSTOM_SERVICE_ROLE'):
            for kind, phase in (('setting', 'build'), ('secret', 'build'), ('setting', 'runtime')):
                with self.subTest(name=name, kind=kind, phase=phase):
                    bad = copy.deepcopy(self.tool)
                    bad['outside_services'][0]['config_names'].remove('SUPABASE_SECRET_KEY')
                    bad['config'][2].update(name=name, kind=kind, phase=phase)
                    with self.assertRaises(ValueError):
                        host_fit.checked('handover', bad)
            valid = copy.deepcopy(self.tool)
            valid['outside_services'][0]['config_names'].remove('SUPABASE_SECRET_KEY')
            valid['config'][2].update(name=name)
            host_fit.checked('handover', valid)

    def test_recovery_acceptance_binds_tool_service_and_handover(self):
        record = self.address_record()
        record['gaps'][0].update(status='accepted', acceptance=copy.deepcopy(self.acceptance))
        other = copy.deepcopy(self.tool); other['tool']['name'] = 'another-tool'
        transplanted = copy.deepcopy(record); transplanted['tool'] = other['tool']['name']
        with self.assertRaisesRegex(ValueError, 'does not match'):
            host_fit.record_for_write(transplanted, handover=other, recovery_reviews=self.reviews)
        draft = self.file('transplanted.json', transplanted)
        host_fit.save_recovery_reviews(draft, self.reviews)
        output = self.work/'refused.json'
        result = subprocess.run([sys.executable, '-B', str(Path(record_host.__file__)),
                                 '--draft', str(draft),
                                 '--handover', str(self.file('other.json', other)), '--output', str(output)],
                                capture_output=True, text=True)
        self.assertNotEqual(0, result.returncode)
        self.assertIn('does not match this tool, service and handover', result.stderr)
        self.assertFalse(output.exists())
        host_fit.checked('host-record', record)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            host_fit.record_for_write(record, handover=self.tool)
        for key in ('tool', 'service'):
            bad = copy.deepcopy(self.reviews)
            bad['bindings'][0]['review'][key] = 'https://user:fixture@example.invalid'
            with self.assertRaises(ValueError):
                host_fit.checked('recovery-review', bad)
        for key in ('tool', 'service', 'handover_sha256'):
            bad = copy.deepcopy(self.reviews)
            bad['bindings'][0]['review'][key] = 'a'*64 if key == 'handover_sha256' else 'another'
            with self.assertRaisesRegex(ValueError, 'does not match'):
                host_fit.record_for_write(record, handover=self.tool, recovery_reviews=bad)
        for key in ('words', 'by', 'at'):
            bad = copy.deepcopy(record)
            bad['gaps'][0]['acceptance'][key] = '2026-12-09T10:00:00Z' if key == 'at' else 'Another answer'
            with self.assertRaisesRegex(ValueError, 'does not match'):
                host_fit.record_for_write(bad, handover=self.tool, recovery_reviews=self.reviews)
        bad = copy.deepcopy(record); bad['place'] = 'other-place'
        with self.assertRaisesRegex(ValueError, 'does not match'):
            host_fit.record_for_write(bad, handover=self.tool, recovery_reviews=self.reviews)
        for bad in (dict(self.reviews, bindings=[]), dict(self.reviews, bindings=self.reviews['bindings'] * 2)):
            with self.assertRaises(ValueError):
                host_fit.record_for_write(record, handover=self.tool, recovery_reviews=bad)
        edits = []
        edited = copy.deepcopy(self.tool); edited['outside_services'][0]['region'] = 'us-east-1'; edits.append(edited)
        edited = copy.deepcopy(self.tool); edited['outside_services'][0]['migrations']['command'] = 'scripts/other.sh'; edits.append(edited)
        edited = copy.deepcopy(self.tool); edited['config'][2]['name'] = 'OTHER_SECRET'; edited['outside_services'][0]['config_names'][-1] = 'OTHER_SECRET'; edits.append(edited)
        edited = copy.deepcopy(self.tool); edited['recovery']['max_data_loss_hours'] = 12; edits.append(edited)
        for index, edited in enumerate(edits):
            with self.subTest(edit=index):
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    host_fit.record_for_write(record, handover=edited, recovery_reviews=self.reviews)
                path = self.work / ('fresh-' + str(index) + '.json')
                runtime.accept(self.file('draft.json', record), 'supabase.recovery', self.acceptance['words'],
                               self.acceptance['by'], self.acceptance['at'], path, edited)
                fresh = json.loads(path.read_text())
                self.assertEqual(fresh, host_fit.record_for_write(fresh, handover=edited,
                                 recovery_reviews=host_fit.read_recovery_reviews(path)))
        reordered = json.loads(json.dumps(self.tool, sort_keys=True))
        self.assertEqual(record, host_fit.record_for_write(record, handover=reordered, recovery_reviews=self.reviews))

    def test_companion_validation_and_writer_refusals(self):
        # Guards withheld secrets, absent or malformed local state and unchanged output paths.
        record = self.address_record()
        record['gaps'][0].update(status='accepted', acceptance=copy.deepcopy(self.acceptance))
        draft = self.file('draft.json', record)
        handover = self.file('handover.json', self.tool)
        output = self.work / 'record.json'
        for reviews in (None, dict(self.reviews, bindings=[])):
            if reviews is not None:
                host_fit.save_recovery_reviews(draft, reviews)
            with self.assertRaises(ValueError):
                record_host.write(draft, None, output, handover)
            self.assertFalse(output.exists())
            self.assertFalse(host_fit.recovery_review_path(output).exists())
            host_fit.recovery_review_path(draft).unlink(missing_ok=True)
        for key in ('words', 'by'):
            bad = copy.deepcopy(self.reviews)
            bad['bindings'][0]['acceptance'][key] = 'password=synthetic-secret-marker'
            with self.assertRaises(ValueError) as error:
                host_fit.checked('recovery-review', bad)
            self.assertNotIn('synthetic-secret-marker', str(error.exception))
        bad = copy.deepcopy(self.reviews)
        bad['bindings'][0]['review']['tool'] = bad['bindings'][0]['review']['handover_sha256']
        with self.assertRaises(ValueError):
            host_fit.checked('recovery-review', bad)
        for raw in ('{', '{"schema_version":"1.0","schema_version":"1.0"}',
                    json.dumps(dict(self.reviews, secret='synthetic-secret-marker'))):
            host_fit.recovery_review_path(draft).write_text(raw)
            with self.assertRaises(ValueError):
                record_host.write(draft, None, output, handover)
            self.assertFalse(output.exists())
        host_fit.recovery_review_path(draft).write_text(json.dumps(self.reviews))
        # An interrupted output companion cannot be silently replaced on retry.
        host_fit.save_recovery_reviews(output, self.reviews)
        before = host_fit.recovery_review_path(output).read_bytes()
        with self.assertRaises(ValueError):
            record_host.write(draft, None, output, handover)
        self.assertFalse(output.exists())
        self.assertEqual(before, host_fit.recovery_review_path(output).read_bytes())
        # Accepting the separate Free finding retains the recovery companion.
        record['gaps'].append(dict(runtime.FREE))
        draft.write_text(json.dumps(record))
        accepted = self.work / 'free-accepted.json'
        runtime.accept(draft, 'supabase.free', self.acceptance['words'], self.acceptance['by'],
                       self.acceptance['at'], accepted, self.tool)
        self.assertEqual(self.reviews, host_fit.read_recovery_reviews(accepted))
        host_fit.record_for_write(json.loads(accepted.read_text()), handover=self.tool,
                                  recovery_reviews=host_fit.read_recovery_reviews(accepted))

    def test_build_kit_published_reader_accepts_supabase_record(self):
        # Guards the actual published merge reader and proves the rejected extension stays absent.
        fixture = ROOT / '.agents/tests/fixtures/build-kit-v2.2.0'
        validator = fixture / 'host-record-validator.cjs'
        import hashlib
        pin = json.loads((fixture / 'pin.json').read_text())
        self.assertEqual(pin['sha256'], hashlib.sha256(validator.read_bytes()).hexdigest())
        draft = self.work / 'draft.json'
        runtime.draft(self.tool, 'test-place', 'paid', draft)
        accepted = self.work / 'accepted.json'
        runtime.accept(draft, 'supabase.recovery', self.acceptance['words'], self.acceptance['by'],
                       self.acceptance['at'], accepted, self.tool)
        record = json.loads(accepted.read_text())
        record.update(address='https://tool.example.invalid', health_address='https://tool.example.invalid/api/health')
        accepted.write_text(json.dumps(record))
        output = self.work / 'host-record.json'
        record_host.write(accepted, None, output, self.file('handover.json', self.tool))
        self.assertEqual(self.acceptance, json.loads(output.read_text())['gaps'][0]['acceptance'])
        self.assertEqual(host_fit.read_recovery_reviews(accepted), host_fit.read_recovery_reviews(output))
        probe = """const fs = require('node:fs');
const validate = require(process.argv[1]);
const record = JSON.parse(fs.readFileSync(process.argv[2]));
if (!validate(record)) throw Error(JSON.stringify(validate.errors));
record.gaps[0].acceptance.review = JSON.parse(fs.readFileSync(process.argv[3])).bindings[0].review;
if (validate(record)) throw Error('The review extension escaped the published reader');
if (!validate.errors.some(e => e.instancePath === '/gaps/0/acceptance' &&
    e.keyword === 'additionalProperties' && e.params.additionalProperty === 'review'))
    throw Error(JSON.stringify(validate.errors));
console.log('Published Build Kit v2.2.0 reader accepted the proposal and refused acceptance.review');
"""
        result = subprocess.run(['node', '-e', probe, str(validator), str(output),
                                 str(host_fit.recovery_review_path(output))], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        print(result.stdout.strip())

    def address_record(self):
        return runtime.blank(self.tool, 'test-place', address='https://tool.example.invalid',
                             health_address='https://tool.example.invalid/api/health')

    def test_service_gap_is_required_even_with_a_restore_receipt(self):
        record = self.address_record()
        for field in ('address', 'health_address'):
            candidate = dict(record, address=None, health_address=None)
            candidate[field] = record[field]
            with self.assertRaises(ValueError):
                host_fit.record_for_write(candidate, handover=self.tool)
        at = self.acceptance['at']
        with_restore = dict(record, last_restore_drill=dict(result='passed', at=at, duration_hours=1, evidence='checks/restore.json'))
        receipt = dict(result='passed', at=at, scope='local-backup-export', tool=record['tool'], place=record['place'])
        with self.assertRaises(ValueError):
            host_fit.record_for_write(with_restore, receipt, handover=self.tool)
        record['gaps'][0].update(status='accepted', acceptance=self.acceptance)
        self.assertEqual(record, host_fit.record_for_write(record, handover=self.tool, recovery_reviews=self.reviews))
        for key in ('words', 'by', 'at'):
            bad = copy.deepcopy(record); del bad['gaps'][0]['acceptance'][key]
            with self.assertRaises(ValueError):
                host_fit.record_for_write(bad, handover=self.tool)
        for key in ('words', 'by'):
            bad = copy.deepcopy(record); bad['gaps'][0]['acceptance'][key] = ' '
            with self.assertRaises(ValueError):
                host_fit.record_for_write(bad, handover=self.tool)
        for change in ({'reason':'Other recovery'}, {'field':'other.recovery'}, {'status':'open'}):
            bad = copy.deepcopy(record); bad['gaps'][0].update(change)
            with self.assertRaises(ValueError):
                host_fit.record_for_write(bad, handover=self.tool)
        other = copy.deepcopy(self.tool); other['tool']['name'] = 'another-tool'
        with self.assertRaisesRegex(ValueError, 'handover names another tool'):
            host_fit.record_for_write(record, handover=other)

    def test_normal_app_still_needs_restore(self):
        record = self.address_record()
        record['gaps'][0].update(status='accepted', acceptance=self.acceptance)
        normal = host_fit.handover(ROOT / '.agents/tests/fixtures/contracts/handover/valid-1-1.json')
        normal['tool']['name'] = record['tool']
        with self.assertRaises(ValueError):
            host_fit.record_for_write(record, handover=normal)
        # An outside sign-in service cannot waive the Host-managed database drill.
        normal['outside_services'] = [dict(service='supabase', provides=['files'], config_names=[], recovery='service')]
        normal.pop('files', None)
        with self.assertRaises(ValueError):
            host_fit.record_for_write(record, handover=normal)
        at = self.acceptance['at']
        record['last_restore_drill'] = dict(result='passed', at=at, duration_hours=1, evidence='checks/restore.json')
        receipt = dict(result='passed', at=at, scope='local-backup-export', tool=record['tool'], place=record['place'])
        self.assertEqual(record, host_fit.record_for_write(record, receipt, handover=normal))

    def test_first_writer_and_check_live_keep_the_gap(self):
        record = self.address_record()
        handover = self.file('handover.json', self.tool)
        draft = self.file('draft.json', record)
        output = self.work / 'record.json'
        with self.assertRaises(ValueError):
            record_host.write(draft, None, output, handover)
        self.assertFalse(output.exists())
        record['gaps'][0].update(status='accepted', acceptance=self.acceptance)
        draft.write_text(json.dumps(record))
        host_fit.save_recovery_reviews(draft, self.reviews)
        record_host.write(draft, None, output, handover)
        self.assertEqual(record, json.loads(output.read_text()))
        with patch.object(tool_health, 'observe_health', return_value=(2, 'could not check: unreachable', None)):
            code, summary = tool_health.check(output, handover_path=handover)
        self.assertEqual(2, code)
        for text in ('Backups and restore belong to Supabase.', *(self.acceptance[key] for key in ('words', 'by', 'at'))):
            self.assertIn(text, summary)
        code, _, _ = tool_health.inspect_observation(200, json.dumps(dict(status='ok', database='ok', commit='a'*40)), None, worker_required=False)
        self.assertEqual(0, code)

    def test_free_notice_once_and_answer_retained(self):
        path = self.work / 'draft.json'
        result = runtime.draft(self.tool, 'test-place', 'free', path)
        self.assertEqual(['supabase.recovery', 'supabase.free'], [g['field'] for g in result['notices']])
        self.assertEqual([], runtime.draft(self.tool, 'test-place', 'free', path)['notices'])
        accepted = self.work / 'accepted.json'
        runtime.accept(path, 'supabase.free', self.acceptance['words'], self.acceptance['by'], self.acceptance['at'], accepted)
        before = accepted.read_bytes()
        self.assertEqual([], runtime.draft(self.tool, 'test-place', 'free', accepted)['notices'])
        self.assertEqual(before, accepted.read_bytes())
        self.assertEqual({key:self.acceptance[key] for key in ('words', 'by', 'at')}, json.loads(before)['gaps'][1]['acceptance'])
        self.assertIsNone(json.loads(before)['last_restore_drill'])

    def selection(self):
        repo = self.work / 'app'; (repo / 'hosting').mkdir(parents=True)
        (repo / 'hosting/handover.json').write_text(json.dumps(self.tool))
        (repo / self.tool['image']['dockerfile']).write_text('FROM scratch\n')
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-q'); git('add', '.')
        git('-c', 'user.name=Guillaume Picard', '-c', 'user.email=test@example.invalid', '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'Fixture source')
        commit = git('rev-parse', 'HEAD')
        build_file = self.work / 'build.env'
        build_file.write_text('NEXT_PUBLIC_SUPABASE_URL=https://project.example.invalid\nNEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=public-fixture\n'); build_file.chmod(0o600)
        runtime_file = self.work / 'runtime.env'
        runtime_file.write_text('SUPABASE_SECRET_KEY=synthetic-fixture\nSOURCE_COMMIT=' + commit + '\nPORT=3000\n'); runtime_file.chmod(0o600)
        place = dict(place=dict(name='test-place'), infrastructure=dict(server_id=1, tailnet_ipv4='100.64.0.1', plumbing=dict(tailnet_service_name='canary')))
        place_file = self.file('place-record.json', place)
        self.file('place-progress.json', dict(record=place, tailnet_suffix='example.ts.net'))
        args = SimpleNamespace(repo=repo, commit=commit, build_settings=build_file, runtime_settings=runtime_file, place=place_file,
                               origin='https://tool.example.ts.net', image_id='sha256:' + 'a'*64, stage='plan', approval=self.work/'approval.json')
        return args, place

    def test_selection_has_no_database_steps_and_binds_settings(self):
        args, place = self.selection()
        with patch.object(runtime.build, 'build_effect', return_value=(place, 'test/image:commit', {})):
            tool, _, packet, effect, urls = runtime.select(args)
            self.assertEqual({'web'}, set(packet['definition']['services']))
            self.assertEqual('Supabase dashboard, Authentication, URL Configuration', urls['page'])
            self.assertEqual(args.origin, urls['Site URL'])
            self.assertEqual([args.origin+'/auth/callback'], urls['Redirect URLs'])
            self.assertEqual('synthetic-fixture', packet['values']['SUPABASE_SECRET_KEY'])
            self.assertNotIn('synthetic-fixture', json.dumps(effect))
            self.assertNotIn('NEXT_PUBLIC_SUPABASE_URL', packet['values'])
            self.assertNotIn('ports', packet['definition']['services']['web'])
            self.assertEqual('tool', packet['definition']['services']['web']['labels']['docktail.service.name'])
            original = effect
            args.runtime_settings.write_text(args.runtime_settings.read_text().replace('synthetic-fixture', 'another-fixture'))
            self.assertNotEqual(original, runtime.select(args)[3])
            args.build_settings.write_text('NEXT_PUBLIC_SUPABASE_URL=https://project.example.invalid\n')
            with self.assertRaises(ValueError):
                runtime.select(args)

    def test_protected_inputs_require_the_exact_runtime_names(self):
        path = self.work / 'values.env'
        path.write_text('EXPECTED=fixture\nEXTRA=another\n')
        path.chmod(0o600)
        with self.assertRaises(ValueError):
            runtime.protected(path, ['EXPECTED'])
        path.write_text('EXTRA=fixture\n')
        with self.assertRaises(ValueError):
            runtime.protected(path, ['EXPECTED'])

    def test_build_context_changes_with_public_setting_values(self):
        args, _ = self.selection()
        one = dict(NEXT_PUBLIC_SUPABASE_URL='https://one.example.invalid', NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY='public')
        with tempfile.TemporaryFile() as archive:
            first = runtime.build.prepare_source(args.repo, args.commit, archive, one)[2]
        with tempfile.TemporaryFile() as archive:
            second = runtime.build.prepare_source(args.repo, args.commit, archive, dict(one, NEXT_PUBLIC_SUPABASE_URL='https://two.example.invalid'))[2]
        self.assertNotEqual(first, second)
        with tempfile.TemporaryFile() as archive, self.assertRaises(ValueError):
            runtime.build.prepare_source(args.repo, args.commit, archive, {})

    def test_build_transport_passes_public_values_to_docker(self):
        script = runtime.build.REMOTE_BUILD_SETTINGS.replace('/run/lock/ai-host-kit-build-', str(self.work / 'lock-'))
        stream = self.work / 'packet'
        values = {'NEXT_PUBLIC_SUPABASE_URL': 'https://project.example.invalid'}
        stream.write_bytes(json.dumps(values).encode() + b'\narchive-fixture')
        def run(command, **kw):
            if command[1:3] == ['image', 'inspect']:
                return SimpleNamespace(returncode=1, stdout=b'')
            self.assertEqual('build', command[1])
            self.assertEqual(b'archive-fixture', kw['stdin'].read())
            self.assertEqual(values['NEXT_PUBLIC_SUPABASE_URL'], kw['env']['NEXT_PUBLIC_SUPABASE_URL'])
            position = command.index('--build-arg')
            self.assertEqual('NEXT_PUBLIC_SUPABASE_URL', command[position+1])
            self.assertNotIn(values['NEXT_PUBLIC_SUPABASE_URL'], command)
            self.assertFalse(any('SECRET' in item for item in command))
            return SimpleNamespace(returncode=0)
        with stream.open('rb') as source, patch.object(sys, 'stdin', source), \
             patch.object(sys, 'argv', ['test', '1', 'app:image', 'Dockerfile', 'context', 'a'*40]), \
             patch('subprocess.run', side_effect=run), \
             patch('subprocess.check_output', side_effect=[b'1', b'sha256:' + b'a'*64]), \
             contextlib.redirect_stdout(io.StringIO()):
            exec(compile(script, '<build fixture>', 'exec'), {})

    def test_build_refuses_secret_arguments_without_validation(self):
        args, _ = self.selection()
        for name in ('SUPABASE_SECRET_KEY', 'SUPABASE_SERVICE_ROLE_KEY', 'CUSTOM_SECRET_VALUE', 'CUSTOM_SERVICE_ROLE'):
            # Bypass declaration validation to exercise the separate build boundary.
            bad = copy.deepcopy(self.tool)
            bad['config'].append(dict(name=name, kind='setting', phase='build'))
            values = {entry['name']:'synthetic-fixture' for entry in bad['config'] if entry['phase'] == 'build'}
            with patch.object(host_fit, 'handover', return_value=bad), tempfile.TemporaryFile() as archive:
                with self.assertRaises(ValueError):
                    runtime.build.prepare_source(args.repo, args.commit, archive, values)
            stream = self.work / 'packet'
            stream.write_bytes(json.dumps(values).encode() + b'\narchive-fixture')
            script = runtime.build.REMOTE_BUILD_SETTINGS.replace('/run/lock/ai-host-kit-build-', str(self.work/'lock-'))
            with stream.open('rb') as source, patch.object(sys, 'stdin', source), \
                 patch.object(sys, 'argv', ['test', '1', 'app:image', 'Dockerfile', 'context', 'a'*40]), \
                 patch('subprocess.check_output', return_value=b'1'), patch('subprocess.run') as docker:
                with self.assertRaises(ValueError):
                    exec(compile(script, '<build fixture>', 'exec'), {})
                docker.assert_not_called()

    def test_inputs_changed_during_approval_stop_before_dispatch(self):
        args, place = self.selection(); args.stage = 'apply'
        for path, before, after in ((args.runtime_settings, 'synthetic-fixture', 'changed-fixture'),
                                    (args.build_settings, 'public-fixture', 'changed-public'),
                                    (args.place, 'test-place', 'changed-place')):
            original = path.read_text()
            def approve(*_):
                path.write_text(original.replace(before, after))
            with self.subTest(path=path.name), \
                 patch.object(runtime.build, 'build_effect', side_effect=lambda *_: (host_fit.rv.read_json(args.place), 'test/image:commit', {})), \
                 patch.object(runtime.gate, 'terminal', return_value=contextlib.nullcontext(io.StringIO())), \
                 patch.object(runtime.gate, 'typed', side_effect=['yes', 'A person']), \
                 patch.object(runtime.gate, 'approve_effect', side_effect=approve) as approval, \
                 patch.object(runtime.gate, 'match_effect'), patch.object(runtime, 'remote') as remote:
                with self.assertRaisesRegex(ValueError, 'changed during approval|Match the Place'):
                    runtime.execute(args)
                approval.assert_called_once()
                remote.assert_not_called()
                self.assertFalse(args.approval.with_suffix('.migrations.json').exists())
            path.write_text(original)

    def test_every_apply_asks_about_migrations_before_dispatch(self):
        args, place = self.selection(); args.stage = 'apply'
        with patch.object(runtime.build, 'build_effect', return_value=(place, 'test/image:commit', {})), \
             patch.object(runtime.gate, 'terminal', return_value=contextlib.nullcontext(io.StringIO())), \
             patch.object(runtime.gate, 'typed', return_value='no'), \
             patch.object(runtime.gate, 'approve_effect'), patch.object(runtime.gate, 'match_effect'), \
             patch.object(runtime, 'remote') as remote:
            with self.assertRaises(ValueError):
                runtime.execute(args)
            remote.assert_not_called()
        with patch.object(runtime.build, 'build_effect', return_value=(place, 'test/image:commit', {})), \
             patch.object(runtime.gate, 'terminal', return_value=contextlib.nullcontext(io.StringIO())), \
             patch.object(runtime.gate, 'typed', side_effect=['yes', 'A person']), \
             patch.object(runtime.gate, 'approve_effect'), patch.object(runtime.gate, 'match_effect'), \
             patch.object(runtime, 'remote') as remote:
            runtime.execute(args)
            remote.assert_called_once()
            answer = json.loads(args.approval.with_suffix('.migrations.json').read_text())
            self.assertEqual(args.commit, answer['commit'])
            self.assertEqual('A person', answer['by'])
            self.assertIn('at', answer)

    def test_previews_stop_before_database_selection(self):
        self.tool['previews']['wanted'] = True
        with patch.object(local_preview, 'output', return_value='a'*40), \
             patch.object(local_preview.migrate, 'committed_inputs', side_effect=AssertionError('Postgres selector ran')):
            with self.assertRaises(ValueError):
                local_preview.local_run(self.work, self.work, {'commit':'a'*40, 'branch':'feature'}, self.tool, 'image', 'postgres')
        args = SimpleNamespace(commit='a'*40, repo=self.work, pull_request=1)
        with patch.object(hosted_preview_database, 'pull_state', return_value=(self.work, {})), \
             patch.object(hosted_preview_database, 'committed_handover', return_value=self.tool), \
             patch.object(hosted_preview_database.pg, 'load_target', side_effect=AssertionError('Host read ran')):
            with self.assertRaises(ValueError):
                hosted_preview_database.select(args, open_head=False)

    def test_remote_container_checks_settings_ports_and_spends_attempt(self):
        args, place = self.selection()
        with patch.object(runtime.build, 'build_effect', return_value=(place, 'test/image:commit', {})):
            _, _, packet, effect, _ = runtime.select(args)
        calls = []
        image = dict(Id=packet['image'], Config=dict(Labels={'org.ai-host-kit.context':packet['context'], 'org.opencontainers.image.revision':packet['commit']}))
        spec = packet['definition']['services']['web']
        row = dict(Image=packet['image'], State=dict(Running=True), HostConfig=dict(PortBindings={}, NetworkMode='bridge'),
                   Config=dict(Cmd=spec['command'], Env=[k+'='+v for k,v in packet['values'].items()],
                               Labels=dict(spec['labels'], **{'com.docker.compose.project':packet['name'], 'com.docker.compose.service':'web'})))
        def run(command, **kw):
            calls.append(command)
            if command[0] == 'curl': result = b'1'
            elif command[1:3] == ['image', 'inspect']: result = json.dumps([image]).encode()
            elif command[1:3] == ['ps', '-aq']: result = b''
            elif command[-2:] == ['ps', '-q']: result = b'container-one\n'
            elif command[1] == 'inspect': result = json.dumps([row]).encode()
            else: result = b''
            return SimpleNamespace(stdout=result)
        script = runtime.REMOTE.replace("'/root/.ai-host-kit-supabase'", repr(str(self.work / 'server')))
        def execute(mode, claim):
            with patch('subprocess.run', side_effect=run), patch.object(sys, 'argv', ['test', '1', mode, claim]), \
                 patch.object(sys, 'stdin', io.StringIO(json.dumps(packet))), contextlib.redirect_stdout(io.StringIO()):
                exec(compile(script, '<remote fixture>', 'exec'), {})
        for target, key, wrong in ((image, 'Id', 'sha256:' + 'b'*64),
                                   (image['Config']['Labels'], 'org.ai-host-kit.context', 'b'*64),
                                   (image['Config']['Labels'], 'org.opencontainers.image.revision', 'b'*40)):
            original = target[key]
            target[key] = wrong
            calls.clear()
            with self.subTest(image_field=key), self.assertRaises(AssertionError):
                execute('apply', 'wrong-image')
            self.assertFalse((self.work/'server/claims/wrong-image').exists())
            self.assertFalse(any('compose' in command for command in calls))
            target[key] = original
        execute('apply', 'first')
        self.assertEqual([], [cmd for cmd in calls if any('postgres' in arg or arg == 'migrate' for arg in cmd)])
        self.assertTrue((self.work/'server/claims/first').is_dir())
        with self.assertRaises(FileExistsError): execute('apply', 'first')
        execute('check', 'first')
        row['HostConfig']['PortBindings'] = {'3000/tcp': [{'HostIp':'0.0.0.0'}]}
        with self.assertRaises(AssertionError): execute('check', 'first')
        row['HostConfig']['PortBindings'] = {}
        row['Config']['Env'][0] = 'SUPABASE_SECRET_KEY=wrong'
        with self.assertRaises(AssertionError): execute('check', 'first')


if __name__ == '__main__':
    unittest.main()
