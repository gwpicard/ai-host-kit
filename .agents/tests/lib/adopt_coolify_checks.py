"""Run an installed adoption entry point against a real Git copy and fake provider reads."""
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SKILLS = Path(os.environ.get('ADOPTION_SKILLS', ROOT / '.agents/skills'))
SCRIPT = SKILLS / 'setup-hosting/scripts/adopt_coolify.py'
HIDDEN = 'private-provider-diagnostic'
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    repo = root / 'legacy'
    repo.mkdir()
    def git(*args):
        return sp.check_output(['git', *args], cwd=repo, text=True).strip()
    git('init', '-q', '-b', 'main')
    git('config', 'user.name', 'Local trial')
    git('config', 'user.email', 'fixture@example.invalid')
    (repo / 'AGENTS.md').write_text('Recipe: nextjs-supabase-on-coolify\n')
    git('add', 'AGENTS.md')
    git('-c', 'commit.gpgsign=false', 'commit', '-qm', 'Original recipe')
    git('remote', 'add', 'origin', 'git@github.com:example/legacy.git')
    sha = git('rev-parse', 'HEAD')
    fake = root / 'bin'
    fake.mkdir()
    def executable(name, body):
        path = fake / name
        path.write_text('#!/usr/bin/env python3\n' + body)
        path.chmod(0o755)
    executable('coolify', """import json, os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[:4] == ['--context','trial','--format','json']
key = {('project','environments','get','project','production'):'environment',
       ('app','get','app'):'app', ('app','deployments','list','app'):'history'}[tuple(args[4:])]
print(json.dumps(json.loads(Path(os.environ['OBSERVATIONS']).read_text())[key]))
""")
    executable('curl', """import os, sys
from pathlib import Path
assert sys.argv[-1] == 'https://trial.example.test/api/health'
assert '--disable' in sys.argv and '--location' not in sys.argv
print(Path(os.environ['RESPONSE']).read_text(), end='')
""")
    responses = root / 'data.json'
    response = root / 'health'
    env = dict(os.environ, PATH=str(fake) + ':' + os.environ['PATH'],
               OBSERVATIONS=str(responses), RESPONSE=str(response))
    env.pop('GIT_DIR', None)
    env.pop('GIT_WORK_TREE', None)
    state = {'environment': {'name':'production', 'applications':[{'uuid':'app'}]},
             'app': {'uuid':'app','git_branch':'main','git_repository':'example/legacy',
                     'git_full_url':'https://github.com/example/legacy.git','fqdn':'https://trial.example.test',
                     'settings':{'is_auto_deploy_enabled':True},'status':'running:healthy','description':HIDDEN},
             'history':[{'deployment_uuid':'deployment','status':'finished','commit':sha,'logs':HIDDEN}]}
    command = ['python3','-B',str(SCRIPT),'--repo',str(repo),'--context','trial','--place','trial',
               '--project','project','--application','app','--origin','https://trial.example.test','--commit',sha]
    target = repo / 'hosting/host-record.json'
    def run(ok, *args):
        responses.write_text(json.dumps(state))
        result = sp.run(command + list(args), capture_output=True, text=True, env=env)
        assert HIDDEN not in result.stdout + result.stderr
        assert (result.returncode == 0) == ok, (result.stderr, result.returncode)
        return result.stdout if ok else result.stderr
    response.write_text(json.dumps({'status':'ok','database':'reachable','commit':sha}) + '\n200')
    assert 'handover' in run(False)
    target.parent.mkdir()
    shutil.copyfile(ROOT / '.agents/tests/fixtures/contracts/handover/valid.json', target.with_name('handover.json'))
    assert json.loads(run(True))['coolify_auto_deploy_enabled'] is True and not target.exists()
    save = ('--write-record','--confirm-merge-behaviour','automatic')
    run(False, '--write-record')
    run(False, '--write-record','--confirm-merge-behaviour','manual')
    for section, key, wrong in [('environment','name','preview'), ('environment','applications',[]),
                                ('app','git_full_url','https://gitlab.com/example/legacy'),
                                ('app','git_repository','other/legacy'), ('app','git_branch','release'),
                                ('app','status','exited'), ('app','uuid','other'),
                                ('app','fqdn','https://another.example.test'), ('app','settings',{}),
                                ('app','settings',{'is_auto_deploy_enabled':'false'})]:
        old = state[section][key]
        state[section][key] = wrong
        run(False, *save)
        state[section][key] = old
    for key in ('watch_paths','git_commit_sha'):
        state['app'][key] = 'restricted'
        run(False, *save)
        del state['app'][key]
    state['history'][0]['status'] = 'failed'
    run(False, *save)
    state['history'][0]['status'] = 'finished'
    healthy = response.read_text()
    for wrong in [healthy[:-3] + '302', healthy.replace(sha, 'a'*40), HIDDEN]:
        response.write_text(wrong)
        run(False, *save)
    response.write_text(healthy)
    assert not target.exists()
    run(True, *save)
    found = json.loads(target.read_text())
    assert found['deploys_on_merge'] and found['address'] is None and found['last_restore_drill'] is None
    assert found['recipe'] == 'existing-coolify' and len(found['gaps']) == 5 and not found['rollback_targets']
    original = target.read_bytes()
    run(False, *save)
    assert target.read_bytes() == original
    target.unlink()
    target.symlink_to(root / 'outside.json')
    run(False, *save)
    assert not (root / 'outside.json').exists()
    target.unlink()
    state['app']['settings']['is_auto_deploy_enabled'] = False
    run(True, '--write-record','--confirm-merge-behaviour','manual')
    assert json.loads(target.read_text())['deploys_on_merge'] is False
print('Passed adoption inspection, actual Git identity, two confirmed merge settings, refusals and exclusive local record.')
