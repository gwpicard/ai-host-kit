"""Exercise the normal-use boundary before any stage reads or provider calls."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
base = ROOT / '.agents/skills'
common = ['--repo', '/nonexistent/repair-fixture', '--commit', 'a' * 40, '--image-id', 'sha256:' + 'b' * 64]
cases = [(base / 'recipes/coolify-hetzner/scripts/setup.py', ['run']),
         (base / 'recipes/coolify-hetzner/scripts/setup.py', ['guide']),
         (base / 'go-live/scripts/postgres.py', ['plan']),
         (base / 'go-live/scripts/migrate.py', ['plan', *common]),
         (base / 'go-live/scripts/runtime_credentials.py', ['plan', *common]),
         (base / 'go-live/scripts/runtime_settings.py', ['plan', *common, '--config', '/nonexistent/config']),
         (base / 'go-live/scripts/runtime_service.py', ['plan', *common, '--config', '/nonexistent/config']),
         (base / 'go-live/scripts/files.py', ['plan', '--declared', 'uploads', '--bucket', 'fixture', '--region', 'fsn1',
                                              '--file-key', '/nonexistent/key', '--plan', '/nonexistent/plan'])]
for script, args in cases:
    r = subprocess.run([sys.executable, '-B', str(script), *args], capture_output=True, text=True)
    assert r.returncode == 2 and 'Stage commands require --repair.' in r.stderr, (script, r.stdout, r.stderr)
print('All legacy setup and first-deployment stage entry points refused normal use before reading inputs.')

# Explicit repair still refuses local inputs without announcing performed work.
for script, args in cases[2:]:
    r = subprocess.run([sys.executable, '-B', str(script), *args, '--repair'], capture_output=True, text=True)
    assert r.returncode != 0 and 'Repair warning:' not in r.stdout + r.stderr, (script, r.stdout, r.stderr)
    write_stage = 'create' if script.stem in ('postgres', 'runtime_service') else 'apply'
    r = subprocess.run([sys.executable, '-B', str(script), write_stage, *args[1:], '--repair'],
                       capture_output=True, text=True)
    assert r.returncode == 2 and 'require' in r.stderr and 'Repair warning:' not in r.stdout + r.stderr, (script, r.stdout, r.stderr)

# Exercise actual database planning, cancelled approval and a lost create reply.
from contextlib import ExitStack, nullcontext, redirect_stdout, redirect_stderr
import io
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, str(base / 'go-live/scripts'))
import postgres as pg

warning = 'Repair warning: restoring an earlier local journal can revive a used approval. Inspect the original attempt before continuing.'
with tempfile.TemporaryDirectory() as raw:
    work = Path(raw)
    place = dict(place=dict(name='test-place'), infrastructure=dict(server_id=123))
    body = dict(name='fixture-postgres', image=pg.IMAGE, project_uuid='project', postgres_db='fixture')
    api = SimpleNamespace(coolify_write=lambda *args: (_ for _ in ()).throw(pg.Refused('Synthetic lost create reply.')))
    def command(stage, *extra):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['postgres', stage, '--repair', '--place', str(work/'place.json'), *extra]), \
             redirect_stdout(output), redirect_stderr(output):
            try:
                pg.cli()
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue()
    with ExitStack() as stack:
        stack.enter_context(patch.object(pg, 'load_target', return_value=(place, api, body)))
        stack.enter_context(patch.object(pg, 'inventory', return_value=[]))
        stack.enter_context(patch.object(pg, 'place_lock', return_value=nullcontext()))
        stack.enter_context(patch.object(pg.gate, 'match_effect'))
        code, text = command('plan')
        assert code == 0 and 'Create and start' in text and text.splitlines()[-1] == warning, text
        assert text.count(warning) == 1 and not (work/'fixture-postgres.json').exists(), text
        with patch.object(pg.gate, 'approve_effect', side_effect=pg.gate.GateRefused('Synthetic cancellation.')):
            code, text = command('create', '--approval', str(work/'approval.json'))
        assert code == 1 and 'Synthetic cancellation.' in text and warning not in text, text
        with patch.object(pg.gate, 'approve_effect'):
            code, text = command('create', '--approval', str(work/'approval.json'))
        assert code == 1 and 'Synthetic lost create reply.' in text and text.count(warning) == 1, text
        assert text.splitlines()[-1] == warning, text
        assert json.loads((work/'fixture-postgres.json').read_text())['state'] == 'attempted'
print('Deployment repair warnings follow results and recorded attempts once, and stay absent on input or approval refusals.')
