import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[3]
cli = root / '.agents/skills/go-live/scripts/readiness.py'
fixtures = root / '.agents/tests/fixtures/contracts'
with tempfile.TemporaryDirectory() as work:
    place = Path(work) / 'place-record.json'
    journal = place.with_name('place-progress.json')
    shutil.copyfile(fixtures / 'place-record/valid.json', place)
    handover = fixtures / 'handover/valid.json'
    args = [sys.executable, cli, '--place', place, '--handover', handover]
    original = place.read_bytes()
    report = json.loads(subprocess.check_output(args))
    assert report['place_state'] == 'no local journal' and report['recipe_proof'] == 'missing or incomplete'
    assert report['live_release'].startswith('unavailable')
    for fields, expected in [
        ({'applied': False, 'retired': [{'mode': 'full'}]}, 'journal records a full retirement and no current apply'),
        ({'applied': True, 'uncertain': 'apply'}, 'journal records an uncertain operation'),
        ({'applied': True}, 'apply recorded locally; current provider state unverified'),
        ({'choice_path': str(place.parent / 'other.json')}, 'journal belongs to a different place record'),
    ]:
        journal.write_text(json.dumps({'choice_path': str(place), **fields}))
        saved = journal.read_bytes()
        assert json.loads(subprocess.check_output(args))['place_state'] == expected
        assert journal.read_bytes() == saved and place.read_bytes() == original
    journal.write_text('private-fixture')
    result = subprocess.run(args, text=True, capture_output=True)
    assert result.returncode == 2 and 'private-fixture' not in result.stdout + result.stderr
print('Readiness checks detected a retired, uncertain or mismatched place without changing the records.')
