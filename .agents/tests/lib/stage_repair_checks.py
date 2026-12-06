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
