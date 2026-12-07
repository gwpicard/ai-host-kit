"""Rehearse release lineage, migration drift and both running roles against the read-only remote command."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
from types import SimpleNamespace
from unittest.mock import patch
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'.agents/skills/change-live/scripts'))
import rollback_readiness as rb


def main(work):
    test=TestCase()
    repo=work/'repo'
    (repo/'hosting').mkdir(parents=True)
    spec=json.loads((ROOT/'.agents/tests/fixtures/contracts/handover/valid.json').read_text())
    spec['postgres']['sign_in'].update(owner='tool_owner',runtime_role='tool_auth',migration='db/migrations/sign_in.sql')
    spec['config'].append(dict(name='MIGRATION_DATABASE_URL',kind='secret',phase='runtime',source='host'))
    (repo/'hosting/handover.json').write_text(json.dumps(spec))
    (repo/'Dockerfile').write_text('FROM scratch\n')
    sql=repo/'db/migrations/sign_in.sql'
    sql.parent.mkdir(parents=True)
    sql.write_text('SELECT 1;\n')

    def git(*args):
        return subprocess.check_output(['git','-C',str(repo),*args],text=True).strip()

    def save_release(path,when,character):
        git('add','.')
        git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','Fixture')
        revision=git('rev-parse','HEAD')
        deployment=dict(state='verified',service=spec['tool']['name'],place='demo',uuid='same-service',
                        commit=revision,image_id='sha256:'+character*64,origin='https://demo.example',verified_utc=when,
                        checks=dict(health=dict(commit=revision,status='ok',database='ok',jobs='ok')))
        path.write_text(json.dumps(deployment))
        return deployment

    git('init','-q')
    earlier,active=work/'previous.json',work/'current.json'
    old=save_release(earlier,'2026-01-01T10:00:00Z','1')
    (repo/'README.md').write_text('Updated application.')
    new=save_release(active,'2026-01-02T10:00:00Z','2')
    place=dict(place=dict(name='demo'),infrastructure=dict(server_id=123))
    host=dict(tool=spec['tool']['name'],place='demo',recipe='coolify-hetzner',address=new['origin'])
    targets=rb.compare(repo,place,host,active,earlier)
    assert len(targets)==9 and targets[3:5]==[new['commit'],new['image_id']] and targets[6:8]==[old['commit'],old['image_id']]
    assert rb.compare(repo,place,host,active,None)==targets[:6]
    with test.assertRaisesRegex(rb.pg.Refused,'earlier distinct'):
        rb.compare(repo,place,host,active,active)
    with test.assertRaisesRegex(rb.pg.Refused,'exact tool'):
        rb.compare(repo,place,dict(host,place='different'),active,earlier)

    # Exercise the actual shell read with synthetic inspection output. An unexpected Docker verb fails.
    bins=work/'bin'
    bins.mkdir()
    (bins/'curl').write_text('#!/bin/sh\nprintf "%s\\n" "$SERVER"\n')
    (bins/'docker').write_text('''#!/bin/sh
set -eu
[ "$2" = inspect ] && [ "$3" = -f ] || exit 81
case "$1/$5" in
container/web-same-service) echo "true $ACTIVE" ;;
container/worker-same-service) echo "true $WORKER" ;;
image/*:"$CURRENT") echo "$ACTIVE $CURRENT $CURRENT_CONTEXT" ;;
image/*:"$PREVIOUS") echo "$OLDER $PREVIOUS $PREVIOUS_CONTEXT" ;;
*) exit 82 ;;
esac
''')
    for exe in bins.iterdir():
        exe.chmod(0o700)
    env=dict(os.environ,PATH=str(bins)+':'+os.environ['PATH'],SERVER='123',ACTIVE=new['image_id'],WORKER=new['image_id'],
             CURRENT=new['commit'],CURRENT_CONTEXT=targets[5],OLDER=old['image_id'],PREVIOUS=old['commit'],PREVIOUS_CONTEXT=targets[8])
    def probe(**changes):
        return subprocess.run(['sh','-c',rb.REMOTE,'probe',*targets],env=dict(env,**changes)).returncode
    assert probe()==0 and probe(SERVER='999')==40 and probe(WORKER='wrong')==41
    assert probe(CURRENT_CONTEXT='changed')==42 and probe(OLDER='missing')==43
    # Call the named Python boundary as well as the shell probe. Only the local
    # record readers and SSH transport are stand-ins; compare uses the real source.
    args = SimpleNamespace(place=work/'place.json', record=work/'host.json', repo=repo,
                           current=active, previous=earlier)
    observed_place = dict(place, phase='place', infrastructure=dict(place['infrastructure'], tailnet_ipv4='100.64.0.1'))
    remote_status = [0]
    local_run = subprocess.run
    sent = []
    def ssh(command, **kwargs):
        if command[0] != 'tailscale':
            return local_run(command, **kwargs)
        sent.append(command)
        assert command[:3] == ['tailscale', 'ssh', 'root@100.64.0.1']
        assert kwargs['stdout'] == kwargs['stderr'] == subprocess.DEVNULL
        return subprocess.CompletedProcess(command, remote_status[0])
    with patch.object(rb.pg.host_fit, 'read', side_effect=lambda kind, _: observed_place if kind == 'place-record' else host), \
         patch.object(rb.pg.host_fit, 'existing_host', return_value='coolify-hetzner'), \
         patch.object(rb.pg, 'local_state', return_value='apply recorded locally; current provider state unverified'), \
         patch.object(rb, 'tailscale_env', return_value={}), patch.object(rb.subprocess, 'run', side_effect=ssh):
        assert rb.check(args)[0] == 0
        remote_status[0] = 43
        with test.assertRaisesRegex(rb.pg.Refused, 'earlier image, revision or build context is unavailable'):
            rb.check(args)
        assert len(sent) == 2
    sql.write_text('SELECT 2;\n')
    save_release(active,'2026-01-03T10:00:00Z','3')
    with test.assertRaisesRegex(rb.pg.Refused,'SQL migration ledger'):
        rb.compare(repo,place,host,active,earlier)
    print('Passed earlier release identity, source ancestry, SQL ledger, host identity, both running roles and retained image checks.')


def status_guard_removal():
    mutant = types.ModuleType('rollback_without_status_guard')
    mutant.__file__ = rb.__file__
    source = Path(rb.__file__).read_text()
    guard = "    pg.require(status == 0,reasons.get(status,'Could not verify the remote Docker state.'))"
    assert source.count(guard) == 1
    exec(compile(source.replace(guard, '', 1), rb.__file__, 'exec'), mutant.__dict__)
    with tempfile.TemporaryDirectory() as work, patch.dict(globals(), rb=mutant):
        try:
            main(Path(work))
        except AssertionError:
            print('Removal detected: rollback remote-status refusal.')
        else:
            raise AssertionError('rollback remote-status refusal removal escaped the outcome tests')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as work:
        main(Path(work))
    status_guard_removal()
