"""Exercise the image build without a provider, a registry or Docker."""
from contextlib import contextmanager
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(os.environ.get('TEST_INSTALLED_HOST_SKILLS', ROOT/'.agents/skills'))/'go-live/scripts'))
import build_image as stage

@contextmanager
def refused():
    try:
        yield
    except (stage.BuildRefused, KeyError):
        return
    raise AssertionError('unsafe build input was accepted')


with tempfile.TemporaryDirectory() as work:
    repo = Path(work)
    def git(*args):
        return subprocess.check_output(['git', '-C', work, *args], text=True).strip()

    git('init', '-q')
    git('config', 'user.name', 'Test')
    git('config', 'user.email', 'test@example.invalid')
    (repo / 'hosting').mkdir()
    fixture = ROOT / '.agents/tests/fixtures/contracts/handover/valid.json'
    (repo / 'hosting/handover.json').write_bytes(fixture.read_bytes())
    (repo / 'Dockerfile').write_text('FROM scratch\n')
    git('add', 'Dockerfile', 'hosting/handover.json')
    git('commit', '-qm', 'Fixture')
    commit = git('rev-parse', 'HEAD')
    (repo / '.env').write_text('private fixture')
    (repo / 'Dockerfile').write_text('unsaved')
    archive = io.BytesIO()
    with tempfile.TemporaryFile() as output:
        tool, dockerfile, digest = stage.prepare_source(repo, commit, output)
        archive.write(output.read())
    archive.seek(0)
    with tarfile.open(fileobj=archive) as tar:
        assert '.env' not in tar.getnames()
        assert tar.extractfile('Dockerfile').read() == b'FROM scratch\n'
    assert dockerfile == 'Dockerfile'
    git('add', '.env')
    git('commit', '-qm', 'Tracked settings fixture')
    with tempfile.TemporaryFile() as output, refused():
        stage.prepare_source(repo, git('rev-parse', 'HEAD'), output)
    with tempfile.TemporaryFile() as output, refused():
        stage.prepare_source(repo, 'HEAD', output)

    # Exercise the actual remote shell. Stand-ins record calls and consume the context.
    def executable(name, body):
        path = repo / name
        path.write_text('#!/bin/sh\nset -eu\n' + body)
        path.chmod(0o755)
    executable('curl', 'echo 123\n')
    executable('flock', 'exit 0\n')
    executable('docker', '''
case "$1" in
  info) exit 0 ;;
  start|stop|restart) echo "$1" > "$WORK/service-state"; exit 0 ;;
  build) cat > "$WORK/received"; echo built >> "$WORK/builds"; echo "$CONTEXT" > "$WORK/existing" ;;
  image)
    test -f "$WORK/existing" || exit 1
    case "${4:-}" in
      *Labels*) cat "$WORK/existing" ;;
      *Id*) echo "sha256:$CONTEXT" ;;
    esac ;;
  *) exit 99 ;;
esac
''')
    env = dict(os.environ, PATH=work+':'+os.environ['PATH'], WORK=work, CONTEXT=digest)
    shell = stage.REMOTE_BUILD.replace('/run/lock/', work+'/')
    def send(server):
        return subprocess.run(['sh', '-c', shell, 'build', server, 'ai-host-kit/test:'+commit,
                               dockerfile, digest, commit], input=archive.getvalue(),
                              capture_output=True, env=env)
    assert send('456').returncode == 40
    assert not (repo / 'builds').exists()
    place = dict(phase='place', choice={'host':'coolify-hetzner'}, place={'name':'demo'},
                 infrastructure={'server_id':123,'tailnet_ipv4':'100.64.0.1'})
    runtime = repo/'service-state'
    for existing in ('stopped', 'running'):
        runtime.write_text(existing)
        with patch.object(stage.host_fit, 'read', return_value=place), \
                patch.object(stage, 'local_state', return_value='apply recorded locally; current provider state unverified'):
            _, _, effect = stage.build_effect(repo/'place.json', tool, commit, digest)
        assert 'Starting, stopping or redeploying an application' in effect['effect']
        assert 'stays stopped' not in effect['effect']
        assert stage.gate.effect_sha(effect)
        assert send('123').stdout.decode().strip() == 'sha256:'+digest
        assert runtime.read_text() == existing
    assert (repo / 'received').read_bytes() == archive.getvalue()
    (repo / 'existing').write_text('other-context')
    assert send('123').returncode == 42
    assert (repo / 'builds').read_text() == 'built\n'
    # The read-only route must never build an image or change the service.
    executable('docker', """
[ "$#" = 5 ] && [ "$1" = image ] && [ "$2" = inspect ] && [ "$3" = --format ] || exit 99
[ "$4" = '{{.Id}}|{{index .Config.Labels "org.ai-host-kit.context"}}|{{index .Config.Labels "org.opencontainers.image.revision"}}' ] || exit 99
[ "$5" = "$IMAGE_TAG" ] || exit 99
cat "$WORK/inspect-row"
""")
    image_tag = 'ai-host-kit/test:' + commit
    image_id = 'sha256:' + 'b' * 64
    info = repo / 'inspect-row'
    inspect_env = dict(env, IMAGE_TAG=image_tag)

    def inspect(server='123'):
        return subprocess.run(['sh', '-c', stage.REMOTE_INSPECT, 'inspect', server, image_tag, digest, commit],
                              capture_output=True, env=inspect_env, stdin=subprocess.DEVNULL)

    assert inspect().returncode == 44
    info.write_text('|'.join((image_id, digest, commit)))
    assert inspect().stdout.decode().strip() == image_id
    assert inspect('456').returncode == 40
    for invalid in [(image_id, digest, '0' * 40), (image_id, '0' * 64, commit),
                    ('invalid', digest, commit), ('sha256:' + 'g' * 64, digest, commit)]:
        info.write_text('|'.join(invalid))
        response = inspect()
        assert response.returncode == 42 and not response.stdout
    assert (repo / 'builds').read_text() == 'built\n' and runtime.read_text() == 'running'
print('Verified committed build context, same-image retry, collision refusal and read-only recovery of a matching image ID.')
