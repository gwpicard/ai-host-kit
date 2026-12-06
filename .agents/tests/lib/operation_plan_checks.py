"""Native operation authority faults, without a provider, Docker or real credentials.

Approval records below are synthetic test fixtures, never human approval evidence.
"""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import pty
import select
import stat
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
path = ROOT / '.agents/skills/setup-hosting/scripts/operation_plan.py'
spec = importlib.util.spec_from_file_location('operation_plan', path)
op = importlib.util.module_from_spec(spec)
spec.loader.exec_module(op)
AT = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def reference(step, field, kind):
    return {'$output': {'step': step, 'field': field, 'type': kind}}


def plan(kind='deploy-private-v1'):
    steps = [dict(id=s, inputs={'step': s}, outputs=copy.deepcopy(op.OUTPUTS[s])) for s in op.STEPS[kind]]
    if kind == 'deploy-private-v1':
        steps[1]['inputs']['database_uuid'] = reference('database', 'database_uuid', 'identity')
        steps[-1]['inputs']['service_uuid'] = reference('create-service', 'service_uuid', 'identity')
        steps[2]['inputs']['synthetic_test'] = {'content_sha256': op.fingerprint('32 synthetic bytes'),
                                             'bucket': 'test-application', 'expires_seconds': 60, 'delete': True}
    else:
        steps[2]['inputs']['project_uuid'] = reference('project', 'project_uuid', 'identity')
        steps[3]['inputs']['credential_binding'] = reference('claim', 'credential_binding', 'sha256')
    return op.make_plan(kind, bindings={k: op.fingerprint('synthetic ' + k) for k in op.BINDINGS},
                        resource_slot=op.fingerprint({'kind': kind, 'server': '123', 'resource': 'fixed-test-target'}),
                        steps=steps, review={k: 'Reviewed ' + k for k in op.REVIEW}, created_at=AT.isoformat())


def approval(p):
    return dict(schema_version='1.0', operation_id=p['operation_id'], kind=p['kind'], plan_sha256=op.fingerprint(p),
                review_sha256=op.fingerprint(p['review']), approved_at=AT.isoformat(), expires_at=p['expires_at'],
                method='foreground-operation', confirmation='approve ' + op.short_hash(op.fingerprint(p)),
                words='Synthetic fixture approval')


def outputs(p, step):
    result = {}
    for key, kind in next(s for s in p['steps'] if s['id'] == step)['outputs'].items():
        result[key] = (op.fingerprint(key) if kind == 'sha256' else True if kind == 'boolean'
                       else 1 if kind == 'positive-integer' else '0' if key in ('team_id', 'environment_id') else key.replace('_', '-') + '-one')
    return result


class Core(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='host-operation-')
        self.work = Path(self.tmp.name).resolve()
        self.p = plan()
        self.local = op.DirectoryClaims(self.work / 'local')
        self.stored_remote = op.DirectoryClaims(self.work / 'remote')
        self.events = []

        def exchange(packet):
            self.events.append(copy.deepcopy(packet))
            if packet['action'] == 'snapshot':
                return {'receipts': self.stored_remote.snapshot(packet['operation_id'])}
            if packet['action'] == 'create':
                self.stored_remote.create(packet['receipt'])
            else:
                self.stored_remote.replace(packet['expected_sha256'], packet['receipt'])
            return {'sha256': op.fingerprint(packet['receipt'])}

        self.remote = op.RemoteClaims(exchange)
        self.authority = self.new()

    def tearDown(self):
        self.tmp.cleanup()

    def new(self, p=None, a=None, now=AT):
        p = p or self.p
        return op.OperationAuthority(p, a or approval(p), self.local, self.remote, bindings=p['bindings'], now=now)

    def refused(self, fn, *args, **kwargs):
        with self.assertRaises(op.OperationRefused):
            fn(*args, **kwargs)

    def begin(self, step=None):
        step = step or self.authority.next_step()
        inputs = self.authority.resolve(step)
        self.authority.begin(step, inputs, bindings=self.p['bindings'])
        return step, inputs

    def dispatched(self, step=None):
        step, inputs = self.begin(step)
        self.authority.dispatched(step, inputs, bindings=self.p['bindings'])
        return step

    def finish(self, step=None):
        step = self.dispatched(step)
        result = self.authority.complete(step, outputs(self.p, step), evidence_sha256=op.fingerprint('observed ' + step))
        op._schema('operation-step-receipt', result)
        return result

    def test_complete_fixed_deployment_and_resume_without_replaying(self):
        for step in op.STEPS[self.p['kind']]:
            self.assertEqual(step, self.authority.next_step())
            self.finish(step)
            self.authority = self.new()
        self.assertIsNone(self.authority.next_step())
        self.assertEqual(7, len(self.authority.status()))
        self.assertEqual(7, sum(e['action'] == 'create' for e in self.events))
        self.refused(self.authority.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])

    def test_fixed_place_outputs_and_late_credential_binding(self):
        self.p = plan('finish-place-v1')
        self.authority = self.new()
        self.finish('claim')
        self.finish('project')
        self.finish('docktail')
        expected = self.authority.resolve('oauth-id')
        self.assertEqual(op.fingerprint('credential_binding'), expected['credential_binding'])
        changed = dict(expected, credential_binding=op.fingerprint('another credential'))
        self.refused(self.authority.begin, 'oauth-id', changed, bindings=self.p['bindings'])
        self.assertEqual(3, len(self.authority.status()))

    def test_unknown_extra_reordered_and_omitted_plan_fields(self):
        for mutation in ('kind', 'extra', 'reorder', 'missing', 'step-extra', 'output-extra'):
            with self.subTest(mutation=mutation):
                p = copy.deepcopy(self.p)
                if mutation == 'kind': p['kind'] = 'future-everything'
                if mutation == 'extra': p['execute'] = 'arbitrary command'
                if mutation == 'reorder': p['steps'][0], p['steps'][1] = p['steps'][1], p['steps'][0]
                if mutation == 'missing': p['steps'].pop()
                if mutation == 'step-extra': p['steps'][0]['skip_approval'] = True
                if mutation == 'output-extra': p['steps'][0]['outputs']['unexpected'] = 'identity'
                self.refused(op.validate_plan, p)

    def test_unknown_future_and_wrong_type_output_references(self):
        for ref in (reference('create-service', 'service_uuid', 'identity'),
                    reference('database', 'missing', 'identity'),
                    reference('database', 'database_uuid', 'sha256')):
            p = copy.deepcopy(self.p)
            p['steps'][1]['inputs']['database_uuid'] = ref
            self.refused(op.validate_plan, p)
        p = copy.deepcopy(self.p)
        p['steps'][1]['inputs']['database_uuid']['extra'] = True
        self.refused(op.validate_plan, p)

    def test_safe_text_no_values_in_refusals(self):
        secret = 'password=' + 'synthetic-do-not-display'
        p = copy.deepcopy(self.p)
        p['review']['data'] = secret
        try:
            op.validate_plan(p)
        except op.OperationRefused as exc:
            self.assertNotIn(secret, str(exc))
        else:
            self.fail('Unsafe operation text was accepted')

    def test_approval_substitution_methods_and_closed_fields(self):
        for field in ('plan_sha256', 'review_sha256', 'operation_id', 'confirmation', 'method', 'extra'):
            a = approval(self.p)
            a[field] = 'foreground-terminal' if field == 'method' else 'wrong'
            self.refused(op.match_approval, self.p, a, now=AT)
        altered = copy.deepcopy(self.p)
        altered['review']['effect'] = 'A different reviewed effect'
        self.refused(op.match_approval, altered, approval(self.p), now=AT)

    def test_expired_future_and_timezone_refusal(self):
        a = approval(self.p)
        self.refused(op.match_approval, self.p, a, now=AT + timedelta(days=1))
        self.refused(op.match_approval, self.p, a, now=AT - timedelta(seconds=1))
        a['approved_at'] = AT.replace(tzinfo=None).isoformat()
        self.refused(op.match_approval, self.p, a, now=AT)
        expired = self.new(now=AT + timedelta(days=2))
        self.refused(expired.begin, 'database', expired.resolve('database'), bindings=self.p['bindings'])

    def test_every_binding_checked_before_claim_and_again_before_dispatch(self):
        for field in op.BINDINGS:
            changed = dict(self.p['bindings'], **{field: op.fingerprint('different')})
            self.refused(self.authority.begin, 'database', self.authority.resolve('database'), bindings=changed)
        self.assertEqual([], self.authority.status())
        step, inputs = self.begin()
        for field in op.BINDINGS:
            changed = dict(self.p['bindings'], **{field: op.fingerprint('different')})
            self.refused(self.authority.dispatched, step, inputs, bindings=changed)
        self.assertEqual('not-sent', self.authority.status()[-1]['write_state'])

    def test_exact_request_and_json_type_distinctions(self):
        expected = self.authority.resolve('database')
        self.refused(self.authority.begin, 'database', dict(expected, other_server=4), bindings=self.p['bindings'])
        step, inputs = self.begin()
        self.refused(self.authority.dispatched, step, dict(inputs, step='other'), bindings=self.p['bindings'])
        self.assertEqual('not-sent', self.authority.status()[-1]['write_state'])
        self.assertNotEqual(op.fingerprint(True), op.fingerprint(1))
        self.assertFalse(op._typed(True, 'positive-integer'))

    def test_out_of_order_spent_and_no_completion_before_dispatch(self):
        self.refused(self.authority.begin, 'files', {'step': 'files'}, bindings=self.p['bindings'])
        self.begin()
        self.refused(self.authority.next_step)
        self.refused(self.authority.complete, 'database', outputs(self.p, 'database'), evidence_sha256=op.ZERO)
        self.refused(self.authority.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])

    def test_status_refuses_individually_valid_different_journals(self):
        self.finish('database')
        (self.local.path / self.p['operation_id'] / '00-database.json').unlink()
        # Both histories validate separately. Status must still reject their difference.
        self.refused(self.authority.status)

    def test_directory_create_refuses_a_gap_before_writing(self):
        self.begin()
        first = self.authority.status()[0]
        second = dict(first, index=1, step='migrate', parent_sha256=op.fingerprint(first))
        store = op.DirectoryClaims(self.work / 'direct-store')
        self.refused(store.create, second)
        self.assertEqual([], list(store.path.rglob('*.json')))

    def test_typed_outputs_and_failed_checks_do_not_complete(self):
        self.dispatched()
        for out in ({}, {'database_uuid': 'wrong/uuid'}, {'database_uuid': True},
                    {'database_uuid': 'database', 'unreviewed': 'another'}):
            self.refused(self.authority.complete, 'database', out, evidence_sha256=op.ZERO)
        self.assertEqual('uncertain', self.authority.status()[-1]['state'])
        self.assertFalse(op._typed(False, 'positive-integer'))

    def test_concurrent_authorities_cannot_claim_or_dispatch_twice(self):
        other = self.new()
        step, inputs = self.begin()
        self.refused(other.begin, step, inputs, bindings=self.p['bindings'])
        self.authority.dispatched(step, inputs, bindings=self.p['bindings'])
        self.refused(other.dispatched, step, inputs, bindings=self.p['bindings'])

    def test_different_operation_ids_cannot_reclaim_the_same_resource_slot(self):
        self.finish('database')
        other_plan = plan()
        self.assertNotEqual(other_plan['operation_id'], self.p['operation_id'])
        self.assertEqual(other_plan['resource_slot'], self.p['resource_slot'])
        other_local = op.DirectoryClaims(self.work / 'another-client')
        other = op.OperationAuthority(other_plan, approval(other_plan), other_local, self.remote,
                                      bindings=other_plan['bindings'], now=AT)
        self.refused(other.begin, 'database', {'step': 'database'}, bindings=other_plan['bindings'])
        self.assertEqual([], other_local.snapshot(other_plan['operation_id']))

    def test_lost_reply_is_spent_and_read_only_reconciliation_completes(self):
        self.dispatched()
        resumed = self.new()
        self.refused(resumed.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])
        before = sum(e['action'] == 'create' for e in self.events)
        resumed.reconcile('database', outputs(self.p, 'database'), evidence_sha256=op.fingerprint('independent database read'))
        self.assertEqual('migrate', resumed.next_step())
        self.assertEqual(before, sum(e['action'] == 'create' for e in self.events))

    def test_local_rollback_and_missing_remote_never_reset_claim(self):
        self.dispatched()
        f = self.local.path / self.p['operation_id'] / '00-database.json'
        saved = f.read_bytes()
        f.unlink()
        resumed = self.new()
        self.refused(resumed.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])
        resumed.reconcile('database', outputs(self.p, 'database'), evidence_sha256=op.ZERO)
        self.assertEqual('migrate', resumed.next_step())
        f.write_bytes(saved)
        remote_file = self.stored_remote.path / self.p['operation_id'] / '00-database.json'
        remote_file.unlink()
        broken = self.new()
        self.refused(broken.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])
        self.refused(broken.reconcile, 'database', outputs(self.p, 'database'), evidence_sha256=op.ZERO)

    def test_crash_after_remote_dispatch_and_completion_repairs_only_mirror(self):
        step, inputs = self.begin()
        original = self.authority.status()[-1]
        after = dict(original, write_state='dispatched')
        self.stored_remote.replace(op.fingerprint(original), after)
        resumed = self.new()
        self.refused(resumed.dispatched, step, inputs, bindings=self.p['bindings'])
        result = resumed.reconcile(step, outputs(self.p, step), evidence_sha256=op.ZERO)
        self.assertEqual('completed', result['state'])
        # A completed remote result must not be changed during another reconciliation.
        self.refused(resumed.reconcile, step, {'database_uuid': 'different'}, evidence_sha256=op.ZERO)

    def test_remote_claim_before_local_crash_is_a_conservative_hold(self):
        with patch.object(self.local, 'create', side_effect=op.OperationRefused('Synthetic local fault')):
            self.refused(self.authority.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])
        resumed = self.new()
        self.refused(resumed.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])
        self.refused(resumed.reconcile, 'database', outputs(self.p, 'database'), evidence_sha256=op.ZERO)
        self.assertEqual('not-sent', self.stored_remote.snapshot(self.p['operation_id'])[-1]['write_state'])

    def test_noop_remote_reply_is_not_a_persisted_claim(self):
        def hollow(packet):
            if packet['action'] == 'snapshot': return {'receipts': []}
            return {'sha256': op.fingerprint(packet['receipt'])}
        forged = op.OperationAuthority(self.p, approval(self.p), self.local, op.RemoteClaims(hollow),
                                       bindings=self.p['bindings'], now=AT)
        self.refused(forged.begin, 'database', {'step': 'database'}, bindings=self.p['bindings'])
        self.refused(op.OperationAuthority, self.p, approval(self.p), self.local, True,
                     bindings=self.p['bindings'], now=AT)

    def test_symlink_leaf_parent_and_unsafe_permissions_refuse(self):
        unsafe = self.work / 'unsafe'
        unsafe.mkdir(mode=0o755)
        self.begin()
        self.refused(op.DirectoryClaims(unsafe).create, self.authority.status()[-1])
        link = self.work / 'link'
        link.symlink_to(self.work, target_is_directory=True)
        self.refused(op.DirectoryClaims(link / 'claims').snapshot, self.p['operation_id'])
        self.authority.dispatched('database', self.authority.resolve('database'), bindings=self.p['bindings'])
        f = self.local.path / self.p['operation_id'] / '00-database.json'
        f.chmod(0o644)
        self.refused(self.authority.status)
        f.chmod(0o600)
        data = f.read_bytes()
        f.unlink()
        target = self.work / 'retained'
        target.write_bytes(data); target.chmod(0o600)
        f.symlink_to(target)
        self.refused(self.authority.status)

    def test_remote_helper_packet_is_fixed_and_instance_bound(self):
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size): return b'123'
        class Opener:
            def open(self, url, timeout):
                self_url.append(url)
                return Reply()
        packet = {'action': 'snapshot', 'operation_id': self.p['operation_id']}
        self_url = []
        stdout = io.StringIO()
        with patch.object(sys, 'argv', ['helper', '123']), patch.object(os, 'getuid', return_value=0), \
             patch('urllib.request.build_opener', return_value=Opener()), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(json.dumps(packet).encode()))), \
             patch.object(op.DirectoryClaims, 'snapshot', return_value=[]), redirect_stdout(stdout):
            op._remote_main()
        self.assertEqual({'receipts': []}, json.loads(stdout.getvalue()))
        self.assertEqual(['http://169.254.169.254/hetzner/v1/metadata/instance-id'], self_url)
        packet['command'] = 'unsupported'
        with patch.object(sys, 'argv', ['helper', '123']), patch.object(os, 'getuid', return_value=0), \
             patch('urllib.request.build_opener', return_value=Opener()), \
             patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(json.dumps(packet).encode()))):
            with self.assertRaises(SystemExit): op._remote_main()
        compile(op.remote_helper(), '<remote-operation-helper>', 'exec')

    def test_real_gate_refuses_nonforeground_and_native_record_is_not_child_approval(self):
        gate_path = ROOT / '.agents/skills/setup-hosting/scripts/approval_gate.py'
        gate_spec = importlib.util.spec_from_file_location('operation_gate_fixture', gate_path)
        gate = importlib.util.module_from_spec(gate_spec)
        gate_spec.loader.exec_module(gate)
        destination = self.work / 'approval.json'
        # The test runner has no foreground terminal; this never creates approval.
        with patch.object(sys, 'stdin', io.StringIO('anything')):
            with self.assertRaises(gate.GateRefused):
                op.approve(self.p, destination, gate, now=AT)
        self.assertFalse(destination.exists())
        destination.write_text(json.dumps(approval(self.p))); destination.chmod(0o600)
        effect = dict(action='place-project', place_sha256=op.ZERO, effect='Create a fixed project')
        with self.assertRaises(gate.GateRefused): gate.match_effect(effect, destination)
        a = approval(self.p)
        self.assertNotEqual('foreground-terminal', a['method'])

    def test_native_terminal_accepts_displayed_checksum_and_enter_cancels(self):
        # A synthetic controlling terminal exercises the real input parser. It is
        # test machinery, not evidence that a person approved hosting changes.
        for cancel in (True, False):
            destination = self.work / ('cancelled.json' if cancel else 'typed.json')
            plan_file = self.work / 'terminal-plan.json'
            plan_file.write_text(json.dumps(self.p)); plan_file.chmod(0o600)
            sys.stdout.flush(); sys.stderr.flush()
            pid, fd = pty.fork()
            if pid == 0:
                os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()),
                                         '--terminal-approve', str(plan_file), str(destination)])
            captured, sent, words = b'', False, False
            deadline = time.monotonic() + 10
            status = None
            try:
                while time.monotonic() < deadline:
                    if select.select([fd], [], [], 0.05)[0]:
                        try: captured += os.read(fd, 65536)
                        except OSError: pass
                    if b'Type the checksum alone' in captured and not sent:
                        answer = '' if cancel else op.short_hash(op.fingerprint(self.p))
                        os.write(fd, (answer + '\n').encode()); sent = True
                    if b'Your words, optional' in captured and not words:
                        os.write(fd, b'\n'); words = True
                    done, code = os.waitpid(pid, os.WNOHANG)
                    if done:
                        status = os.waitstatus_to_exitcode(code)
                        break
                if status is None:
                    os.kill(pid, 9); os.waitpid(pid, 0)
                    self.fail('Native foreground approval fixture timed out')
            finally:
                os.close(fd)
            self.assertTrue(sent, captured.decode(errors='replace'))
            self.assertIn(op.short_hash(op.fingerprint(self.p)).encode(), captured)
            if cancel:
                self.assertNotEqual(0, status)
                self.assertFalse(destination.exists())
            else:
                self.assertEqual(0, status, captured.decode(errors='replace'))
                saved = op.match_approval(self.p, destination, now=AT)
                self.assertEqual('approve ' + op.short_hash(op.fingerprint(self.p)), saved['confirmation'])
                self.assertEqual('foreground-operation', saved['method'])
                self.assertEqual(0o600, stat.S_IMODE(destination.stat().st_mode))

    def test_removed_binding_request_expiry_and_resource_slot_guards_fail_outcome_checks(self):
        source = path.read_text()
        mutations = [
            ("require(local == remote,", 'require(True,',
             'test_status_refuses_individually_valid_different_journals'),
            ("require(receipt['index'] == len(rows)\n                    and receipt['parent_sha256'] == (fingerprint(rows[-1]) if rows else None)\n                    and (not rows or rows[-1]['state'] == 'completed'),", 'require(True,',
             'test_directory_create_refuses_a_gap_before_writing'),
            ("require(bindings == self.plan['bindings'],", 'require(True,',
             'test_every_binding_checked_before_claim_and_again_before_dispatch'),
            ('require(fingerprint(inputs) == fingerprint(expected),', 'require(True,',
             'test_exact_request_and_json_type_distinctions'),
            ("require(_time(value['approved_at']) <= at < _time(plan['expires_at']),", 'require(True,',
             'test_expired_future_and_timezone_refusal'),
            ('def _slot(self, receipt, *, create):\n', 'def _slot(self, receipt, *, create):\n        return\n',
             'test_different_operation_ids_cannot_reclaim_the_same_resource_slot'),
        ]
        for before, after, case in mutations:
            with self.subTest(case=case):
                self.assertIn(before, source)
                mutant = types.ModuleType('mutated_operation_fixture')
                mutant.__file__ = str(path)
                exec(compile(source.replace(before, after, 1), str(path), 'exec'), mutant.__dict__)
                result = unittest.TestResult()
                with patch.dict(globals(), {'op': mutant}):
                    Core(case).run(result)
                self.assertFalse(result.wasSuccessful(), 'Removing the operation guard escaped its outcome check')


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--terminal-approve':
        gate_path = ROOT / '.agents/skills/setup-hosting/scripts/approval_gate.py'
        gate_spec = importlib.util.spec_from_file_location('operation_terminal_gate', gate_path)
        gate = importlib.util.module_from_spec(gate_spec); gate_spec.loader.exec_module(gate)
        try:
            op.approve(json.loads(Path(sys.argv[2]).read_text()), Path(sys.argv[3]), gate, now=AT)
        except (op.OperationRefused, gate.GateRefused) as exc:
            sys.exit(str(exc))
        sys.exit(0)
    if op._records().dependencies() is None:
        sys.exit(2)
    unittest.main()
