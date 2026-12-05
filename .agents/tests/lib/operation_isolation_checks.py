"""Keep application contracts and tools outside the installed approval namespace."""

import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


class OperationIsolation(unittest.TestCase):
    def installed(self, app, layout):
        skill = app / layout
        (skill / 'scripts').mkdir(parents=True)
        resources = skill / 'resources'
        (resources / 'contracts').mkdir(parents=True)
        shutil.copyfile(ROOT / '.agents/skills/setup-hosting/scripts/operation_plan.py',
                        skill / 'scripts/operation_plan.py')
        shutil.copyfile(ROOT / '.agents/tools/record_validation.py', resources / 'record_validation.py')
        for schema in ROOT.glob('contracts/operation-*.schema.json'):
            shutil.copyfile(schema, resources / 'contracts' / schema.name)
        (app / 'contracts').mkdir(exist_ok=True)
        (app / 'contracts/operation-approval.schema.json').write_text('{}')
        spec = importlib.util.spec_from_file_location('isolated_native_core', skill / 'scripts/operation_plan.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, resources

    def test_application_schema_cannot_shadow_own_approval_schema(self):
        for layout in ('.claude/skills/setup-hosting', '.agents/skills/host-fit',
                       'agent-plugin/skills/host-fit'):
            with self.subTest(layout=layout), tempfile.TemporaryDirectory() as temporary:
                module, _ = self.installed(Path(temporary).resolve(), layout)
                with self.assertRaises(module.OperationRefused):
                    module._schema('operation-approval', {'unapproved': True})

    def test_missing_own_schema_cannot_fall_back_to_application(self):
        with tempfile.TemporaryDirectory() as temporary:
            module, resources = self.installed(Path(temporary).resolve(), '.claude/skills/setup-hosting')
            (resources / 'contracts/operation-approval.schema.json').unlink()
            with self.assertRaises(module.OperationRefused):
                module._schema('operation-approval', {'unapproved': True})

    def test_missing_own_reader_does_not_execute_application_tools(self):
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary).resolve()
            module, resources = self.installed(app, '.claude/skills/setup-hosting')
            (resources / 'record_validation.py').unlink()
            (app / 'tools').mkdir()
            marker = app / 'application-reader-executed'
            (app / 'tools/record_validation.py').write_text(
                'from pathlib import Path\nPath(' + repr(str(marker)) + ').touch()\n')
            with self.assertRaises(module.OperationRefused):
                module._records()
            self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()
