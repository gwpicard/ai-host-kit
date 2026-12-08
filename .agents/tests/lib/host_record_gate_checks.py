"""Refuse address proposals without matching restore evidence, independently at each writer."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / '.agents/skills/go-live/scripts'))
sys.path.insert(0, str(ROOT / '.agents/skills/change-live/scripts'))
import record_host as first
import recovery_record as recovery
host_fit = first.host_fit


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name).resolve()
        self.work.chmod(0o700)
        self.host = json.loads((ROOT / '.agents/tests/fixtures/contracts/host-record/valid.json').read_text())
        self.receipt = dict(tool=self.host['tool'], place=self.host['place'], result='passed',
                            scope='local-backup-export', at=self.host['last_restore_drill']['at'])

    def tearDown(self):
        self.tmp.cleanup()

    def test_shared_gate_checks_each_address_and_identity(self):
        host_fit.record_for_write(self.host, self.receipt)
        for field in ('address', 'health_address'):
            h = dict(self.host, address=None, health_address=None, last_restore_drill=None)
            h[field] = self.host[field]
            with self.assertRaises(ValueError):
                host_fit.record_for_write(h, self.receipt)
        for key, value in (('tool', 'other-tool'), ('place', 'other-place'), ('result', 'failed'),
                           ('at', '2020-01-01T00:00:00Z'), ('scope', 'unverified')):
            with self.assertRaises(ValueError):
                host_fit.record_for_write(self.host, dict(self.receipt, **{key: value}))
        with self.assertRaises(ValueError):
            host_fit.record_for_write(self.host)
        host_fit.record_for_write(dict(self.host, address=None, health_address=None, last_restore_drill=None))
        # Historical records remain readable under the unchanged wire schema.
        host_fit.checked('host-record', dict(self.host, last_restore_drill=None))

    def test_first_writer_refuses_before_creating_output(self):
        draft = self.work / 'draft.json'
        draft.write_text(json.dumps(dict(self.host, last_restore_drill=None)))
        target = self.work / 'proposal.json'
        with self.assertRaises(ValueError):
            first.write(draft, None, target)
        self.assertFalse(target.exists())

    def test_recovery_writer_rechecks_measurement_before_recording(self):
        invalid = dict(self.host, last_restore_drill=None)
        (self.work / recovery.window.RESULT).write_text(json.dumps(self.receipt))
        args = SimpleNamespace(work=self.work, host_record=self.work / 'current.json', stage='propose')
        with patch.object(recovery, 'current', return_value=(self.host, 'a' * 64)), \
             patch.object(recovery, 'measured', return_value=(invalid, {}, 'hosting/checks/test.json', 'b' * 64)):
            with self.assertRaises(ValueError):
                recovery.run(args)
        self.assertFalse((self.work / recovery.PROPOSAL / 'hosting/host-record.json').exists())

    def test_removing_each_gate_fails_its_outcome(self):
        cases = [('shared gate', host_fit, None, 'test_shared_gate_checks_each_address_and_identity'),
                 ('first writer', first, 'host_fit.record_for_write(host_fit.rv.read_json(draft),\n                                      host_fit.rv.read_json(restore) if restore else None,\n                                      handover=host_fit.handover(handover) if handover else None,\n                                      recovery_reviews=reviews)',
                  'test_first_writer_refuses_before_creating_output'),
                 ('recovery writer', recovery, '    pg.host_fit.record_for_write(draft, record(work / window.RESULT))\n',
                  'test_recovery_writer_rechecks_measurement_before_recording')]
        for label, module, before, case in cases:
            mutant = types.ModuleType('mutant')
            mutant.__file__ = module.__file__
            source = Path(module.__file__).read_text()
            if before:
                self.assertIn(before, source)
                source = source.replace(before, 'host_fit.rv.read_json(draft)' if module is first else '', 1)
                exec(compile(source, module.__file__, 'exec'), mutant.__dict__)
                context = patch.dict(globals(), {'first' if module is first else 'recovery': mutant})
            else:
                context = patch.object(host_fit, 'record_for_write', side_effect=lambda h, restore=None: host_fit.checked('host-record', h))
            with context:
                result = unittest.TestResult()
                Gate(case).run(result)
            self.assertFalse(result.wasSuccessful(), label + ' removal escaped')
            print('Removal detected: ' + label + ' (' + str(len(result.failures)) + ' assertion failures).')


if __name__ == '__main__':
    unittest.main()
