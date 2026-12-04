"""Run the packaged inspection command with disposable SSH and Docker stand-ins."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(os.environ.get('TEST_INSTALLED_HOST_SKILLS', ROOT/'.agents/skills'))/'go-live/scripts'))
import runtime_check as check

CURL = """#!/bin/sh
[ "$*" = "--noproxy * -fsS --max-time 3 http://169.254.169.254/hetzner/v1/metadata/instance-id" ] || exit 91
if [ "$FAULT" = target ]; then echo 456; else echo 123; fi
"""

DOCKER = r'''#!/bin/sh
set -eu
[ "$2" = inspect ] && [ "$3" = --format ] && [ "$#" = 5 ] || exit 92
if [ "$1" = image ]; then
  [ "$5" = "$IMAGE_TAG" ] || exit 93
  if [ "$FAULT" = stale-tag ]; then echo stale; else echo "$IMAGE_ID"; fi
  exit
fi
[ "$1" = container ] || exit 94
case "$5" in web-abc123|"$WEB") role=web; cid=$WEB;; worker-abc123|"$WORKER") role=worker; cid=$WORKER;; *) exit 95;; esac
case "$4" in
  '{{.Id}}')
    [ "$5" = "$role-abc123" ] || exit 96
    if [ "$FAULT" = replace ] && [ "$role" = worker ]; then
      if [ -f "$MARKER" ]; then echo "$WEB"; exit; fi
      : > "$MARKER"
    fi
    echo "$cid" ;;
  *com.docker.compose.service*)
    [ "$5" = "$cid" ] || exit 97
    state=running; published=0; mount=bind:false; user=node; observed=$IMAGE_ID
    [ "$FAULT" != paused ] || state=paused
    [ "$FAULT" != exposed ] || published=1
    [ "$FAULT" != writable ] || mount=bind:true
    [ "$FAULT" != sensitive ] || user=PRIVATE_INSPECTION_TEXT
    if [ "$FAULT" = wrong-worker ] && [ "$role" = worker ]; then observed=old; fi
    printf '/%s-abc123|%s|%s|%s|%s|["/bin/sh","/run/kit/start"]|["%s"]|%s|%s|false|false|%s\n' "$role" "$observed" "$IMAGE_TAG" "$state" "$user" "$role" "$role" "$published" "$mount" ;;
  '{{len .Mounts}}')
    count=1
    [ -z "$DB_ROOT" ] || count=$((count+1))
    [ -z "$OVERLAY" ] || count=$((count+1))
    [ "$FAULT" != extra-mount ] || count=$((count+1))
    echo "$count" ;;
  *'/run/kit/start'*'.Source'*)
    [ "$FAULT" != stale-launcher ] || OVERLAY=/stale
    printf 'bind|%s/%s/start|false\n' "$OVERLAY" "$role" ;;
  *'/run/kit-database'*'.Source'*)
    if [ "$FAULT" = cross-role ]; then echo 'bind|/root/.ai-host-kit-db123-runtime-db/other|false'
    else printf 'bind|/root/.ai-host-kit-db123-runtime-db/%s|false\n' "$role"; fi ;;
  *'/run/kit'*'.Source'*)
    if [ -n "$LEGACY" ]; then
        [ "$FAULT" != wrong-legacy ] || LEGACY=/opt/other
        printf 'bind|%s/%s|false\n' "$LEGACY" "$role"
    else printf 'bind|/root/.ai-host-kit-db123-runtime-app/%s|false\n' "$role"; fi ;;
  '{{.HostConfig.NetworkMode}}')
    if [ "$FAULT" = host-network ]; then echo host; else echo coolify; fi ;;
  *docktail.service.enable*)
    if [ "$role" = web ]; then
      if [ "$FAULT" = wrong-port ]; then echo 'true|trial-tool|8000|443|http'; else echo 'true|trial-tool|3000|443|http'; fi
    elif [ "$FAULT" = worker-route ]; then echo 'true||||'; else echo '||||'; fi ;;
  *) exit 98 ;;
esac
'''

with tempfile.TemporaryDirectory() as work:
    repo = Path(work)
    for name, body in [('docker', DOCKER), ('curl', CURL)]:
        path = repo/name
        path.write_text(body)
        path.chmod(0o755)
    tool = json.loads((ROOT/'.agents/tests/fixtures/contracts/handover/valid.json').read_text())
    tool['postgres']['sign_in'].update(owner='tool_owner', runtime_role='tool_auth', migration='db/migrations/sign_in.sql')
    tool['config'].append(dict(name='MIGRATION_DATABASE_URL', kind='secret', phase='runtime', source='host'))
    (repo/'hosting').mkdir()
    (repo/'hosting/handover.json').write_text(json.dumps(tool))
    (repo/'Dockerfile').write_text('FROM scratch\n')
    (repo/'db/migrations').mkdir(parents=True)
    (repo/'db/migrations/sign_in.sql').write_text('select 1;\n')

    def git(*args):
        return subprocess.check_output(['git', '-C', work, *args], text=True).strip()

    git('init', '-q')
    git('add', 'hosting', 'Dockerfile', 'db')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'Fixture')
    commit = git('rev-parse', 'HEAD')
    place = dict(place=dict(name='demo'), infrastructure=dict(server_id=123, tailnet_ipv4='100.64.0.1'))
    name = tool['tool']['name']
    image = 'sha256:' + 'd'*64
    receipt = dict(place='demo', state='start_requested', commit=commit, image_id=image, service=name,
                   uuid='abc123', access='private', origin='https://trial-tool.example.ts.net')
    path = repo/'deployment.json'
    path.write_text(json.dumps(receipt))
    argv = ['runtime_check.py', '--repo', work, '--commit', commit, '--image-id', image, '--place',
            str(repo/'place.json'), '--deployment', str(path)]
    faults = []
    calls = []

    def ssh(args, limit, timeout, *, env):
        assert args[:3] == ['tailscale', 'ssh', 'root@100.64.0.1'] and limit == 128
        calls.append(True)
        mode = faults[-1]
        if mode == 'error':
            raise check.Unavailable()
        cmd = shlex.split(args[3])
        assert cmd[:2] == ['sh', '-c']
        result = subprocess.run(cmd, check=True, capture_output=True, timeout=timeout, env={
            'PATH':work+':/usr/bin:/bin', 'FAULT':mode, 'IMAGE_TAG':f'ai-host-kit/{name}:{commit}',
            'DB_ROOT':cmd[-3], 'LEGACY':cmd[-2], 'OVERLAY':cmd[-1], 'IMAGE_ID':image, 'WEB':'a'*64, 'WORKER':'b'*64, 'MARKER':str(repo/'replaced')})
        return result.stdout

    def run(fault, expected_code):
        faults.append(fault)
        with redirect_stdout(io.StringIO()) as output:
            assert check.main() == expected_code, (fault, output.getvalue())
        assert 'PRIVATE_INSPECTION_TEXT' not in output.getvalue()

    with patch.object(sys, 'argv', argv), patch.object(check.migrate.pg, 'current_place', return_value=(place, {})), \
            patch.object(check, 'bounded', ssh):
        before = path.read_bytes()
        run('ok', 0)
        run('ok', 0)
        assert before == path.read_bytes()
        for fault in ('target', 'stale-tag', 'wrong-worker', 'paused', 'wrong-port', 'worker-route', 'replace',
                      'host-network', 'exposed', 'writable', 'sensitive'):
            run(fault, 1)
        run('error', 2)
        path.write_text(json.dumps(dict(receipt,settings_binding='binding',database_uuid='db123')))
        run('ok',0)
        run('cross-role',1)
        run('extra-mount',1)
        for identity in ({'legacy_runtime_root':'/opt/demo'}, {'settings_binding':'bound','database_uuid':'db123'}):
            path.write_text(json.dumps(dict(receipt,**identity,version_launcher=True)))
            run('ok',0)
            run('stale-launcher',1)
            run('extra-mount',1)
            if 'legacy_runtime_root' in identity:
                run('wrong-legacy',1)
        previous_calls = len(calls)
        for key, value, code in [('state', 'creating', 2), ('commit', '0'*40, 1), ('place', 'other', 1),
                                 ('image_id', 'sha256:'+'1'*64, 1), ('uuid','x;exit',2), ('service','other',1),
                                 ('origin','https://outside.example',2)]:
            path.write_text(json.dumps(dict(receipt, **{key:value})))
            run(key, code)
        assert len(calls) == previous_calls

print('Verified role containers, source image, private bindings, changed targets, repeated reads and output limits.')
