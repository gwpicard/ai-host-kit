"""Check deployment authority commitments against changed inputs and unsafe selections."""

import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    'deployment_bindings', ROOT / '.agents/skills/go-live/scripts/deployment_bindings.py')
bindings = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bindings)


class DeploymentBindings(unittest.TestCase):
    def setUp(self):
        place = {'phase': 'place', 'infrastructure': {'server_id': 123}}
        self.inputs = dict(place=place, progress={'record': place},
                           source={'commit': 'a' * 40, 'image': 'sha256:' + 'b' * 64},
                           profile={'staff': 'none', 'origin': 'https://app.test.ts.net'},
                           values={'SMTP_PASSWORD': 'synthetic-mail-test-value'},
                           key=b'k' * 32, implementation={'scripts/helper.py': 'c' * 64},
                           database_request={'is_public': False},
                           file_test={'bytes': 32, 'seconds': 60})

    def test_credentials_are_keyed_and_not_disclosed(self):
        baseline = bindings.bindings(**self.inputs)
        self.assertNotIn(self.inputs['values']['SMTP_PASSWORD'], json.dumps(baseline))
        for field, value in (('key', b'z' * 32),
                             ('values', {'SMTP_PASSWORD': 'different-synthetic-value'})):
            changed = copy.deepcopy(self.inputs)
            changed[field] = value
            self.assertNotEqual(baseline['credentials'], bindings.bindings(**changed)['credentials'])

    def test_every_selector_domain_is_committed(self):
        baseline = bindings.bindings(**self.inputs)
        edits = [
            ('progress', 'new_selector_field', 'changed', 'target'),
            ('source', 'commit', 'd' * 40, 'source'),
            ('implementation', 'scripts/helper.py', 'e' * 64, 'source'),
            ('profile', 'origin', 'https://other.test.ts.net', 'access'),
            ('database_request', 'name', 'different_database', 'target'),
            ('file_test', 'seconds', 120, 'budget'),
            ('profile', 'mail_region', 'any', 'dataflow'),
        ]
        for domain, field, value, commitment in edits:
            with self.subTest(domain=domain, field=field):
                changed = copy.deepcopy(self.inputs)
                changed[domain][field] = value
                self.assertNotEqual(baseline[commitment], bindings.bindings(**changed)[commitment])

    def test_unsafe_selections_refuse(self):
        edits = [
            ('source', 'commit', 'main'), ('source', 'image', 'image:latest'),
            ('profile', 'origin', 'http://app.test.ts.net'),
            ('profile', 'origin', 'https://app.test.ts.net.attacker.test'),
            ('database_request', 'is_public', True),
            ('implementation', '../helper.py', 'c' * 64),
            ('implementation', '/helper.py', 'c' * 64),
        ]
        for domain, field, value in edits:
            with self.subTest(domain=domain, field=field):
                changed = copy.deepcopy(self.inputs)
                changed[domain][field] = value
                with self.assertRaises(bindings.BindingRefused):
                    bindings.bindings(**changed)

    def test_missing_or_unrecorded_place_refuses(self):
        for change in ({'record': {}}, {}):
            changed = copy.deepcopy(self.inputs)
            changed['progress'] = change
            with self.assertRaises(bindings.BindingRefused):
                bindings.bindings(**changed)

    def test_short_key_and_malformed_credentials_refuse(self):
        for key, values in ((b'k', self.inputs['values']), (b'k' * 32, {}),
                            (b'k' * 32, {'SMTP_PASSWORD': 123}),
                            (b'k' * 32, {'bad-key': 'value'})):
            changed = copy.deepcopy(self.inputs)
            changed.update(key=key, values=values)
            with self.assertRaises(bindings.BindingRefused):
                bindings.bindings(**changed)

    def test_reordering_does_not_change_commitments_or_mutate_inputs(self):
        before = copy.deepcopy(self.inputs)
        first = bindings.bindings(**self.inputs)
        self.assertEqual(self.inputs, before)
        changed = copy.deepcopy(self.inputs)
        changed['source'] = dict(reversed(list(changed['source'].items())))
        self.assertEqual(first, bindings.bindings(**changed))

    def test_installed_helper_change_changes_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            skills = Path(temporary).resolve()
            for name in ('go-live/scripts', 'check-live/scripts',
                         'host-fit/scripts', 'host-fit/resources'):
                (skills / name).mkdir(parents=True)
            helper = skills / 'go-live/scripts/helper.py'
            helper.write_text('first')
            before = bindings.implementation_manifest(skills)
            helper.write_text('second')
            self.assertNotEqual(before, bindings.implementation_manifest(skills))
            helper.unlink()
            helper.symlink_to(skills / 'host-fit/scripts/missing.py')
            with self.assertRaises(bindings.BindingRefused):
                bindings.implementation_manifest(skills)

    def test_missing_installed_dependency_refuses(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(bindings.BindingRefused):
                bindings.implementation_manifest(Path(temporary).resolve())

    def test_partial_install_preserves_unrelated_setup_hosting(self):
        with tempfile.TemporaryDirectory() as temporary:
            skills = Path(temporary).resolve()
            for name in ('go-live/scripts', 'check-live/scripts', 'host-fit/scripts', 'host-fit/resources'):
                (skills / name).mkdir(parents=True)
            (skills / 'go-live/scripts/helper.py').write_text('consumer')
            baseline = bindings.implementation_manifest(skills)
            personal = skills / 'setup-hosting/scripts'
            personal.mkdir(parents=True)
            (personal / 'approval_gate.py').write_text('personal setup script')
            self.assertEqual(baseline, bindings.implementation_manifest(skills))
            (personal / 'approval_gate.py').write_text('updated personal setup script')
            self.assertEqual(baseline, bindings.implementation_manifest(skills))


if __name__ == '__main__':
    unittest.main()
