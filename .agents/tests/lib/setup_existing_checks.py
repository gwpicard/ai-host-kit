"""Exercise setup routes and drafts using constructed provider CLI output only."""
# Guards offline setup, withheld saved values, review binding and unchanged files after refusal.
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SKILLS = Path(os.environ.get('EXISTING_SKILLS', ROOT / '.agents/skills'))
SCRIPT = SKILLS / 'setup-hosting/scripts/existing_hosting.py'
FIXTURES = ROOT / '.agents/tests/fixtures/existing-hosting'
BASE = {'last_restore_drill', 'last_backup_check', 'rollback_targets', 'previews',
        'services', 'health_address', 'fit'}
with tempfile.TemporaryDirectory(prefix='setup-existing-') as name:
    temporary = Path(name)
    # An audit hook prevents subprocess and socket use inside the actual entry point.
    guard = temporary / 'guard.py'
    guard.write_text('''import runpy, sys
def audit(event, args):
    if event.startswith(('subprocess.', 'socket.', 'os.exec', 'os.spawn', 'os.posix_spawn')) or event == 'os.system':
        raise RuntimeError('External access attempted')
sys.addaudithook(audit)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
''')
    def run(repo, *args, ok=True):
        result = subprocess.run(['python3', '-B', str(guard), str(SCRIPT), *args], cwd=repo,
                                capture_output=True, text=True,
                                env=dict(os.environ, PYTHONPATH=str(SCRIPT.parent)))
        channels = {'stdout': result.stdout, 'stderr': result.stderr}
        for name in ('host-record.draft.json', 'setup-hosting-review.json'):
            path = repo / 'hosting' / name
            if path.is_file():
                channels[name] = path.read_text()
        for channel, content in channels.items():
            for planted in ('withheld-provider-detail', 'live.example.test'):
                assert planted not in content, 'Planted provider value leaked to ' + channel
        assert (result.returncode == 0) == ok, (args, result.stderr, result.stdout)
        return json.loads(result.stdout) if ok else result.stderr

    def project(name):
        repo = temporary / name
        folder = repo / 'hosting'
        folder.mkdir(parents=True)
        shutil.copyfile(ROOT / '.agents/tests/fixtures/contracts/handover/valid.json', folder / 'handover.json')
        (folder / 'host-record.json').write_text('Existing record retained for review.\n')
        (folder / 'place-record.json').write_text('Existing place retained for review.\n')
        return repo

    def snapshot(*roots):
        saved = {}
        for root in roots:
            paths = [root]
            if root.is_dir() and not root.is_symlink():
                paths += sorted(root.rglob('*'))
            for path in paths:
                if path.is_symlink():
                    saved[path] = ('link', os.readlink(path))
                elif path.is_file():
                    saved[path] = ('file', path.read_bytes())
                elif path.is_dir():
                    saved[path] = ('directory',)
                else:
                    saved[path] = ('absent',)
        return saved

    def refuse_unchanged(repo, *args, extra=()):
        before = snapshot(repo, *extra)
        run(repo, *args, ok=False)
        assert snapshot(repo, *extra) == before, ('Refusal changed files', args)

    linked = temporary / 'linked-project'
    linked.mkdir()
    destination = project('link-destination') / 'hosting'
    (linked / 'hosting').symlink_to(destination, target_is_directory=True)
    refuse_unchanged(linked, 'route', '--already-running', 'yes', '--route', 'wire', extra=(destination,))

    new = project('new')
    assert run(temporary, 'start') == {'question': 'Does this tool already run somewhere?'}
    assert run(new, 'start') == {'question': 'Does this tool already run somewhere?'}
    assert not (new / 'hosting/setup-hosting-review.json').exists()
    assert run(new, 'route', '--already-running', 'no') == {'route': 'new', 'next': 'host-fit'}
    run(new, 'route', '--already-running', 'yes', '--route', 'wire', ok=False)
    move = project('move')
    run(move, 'route', '--already-running', 'yes', '--route', 'move', ok=False)
    result = run(move, 'route', '--already-running', 'yes', '--route', 'move', '--target', 'coolify-hetzner')
    assert result == {'route': 'move', 'target': 'coolify-hetzner', 'next': 'host-fit'}
    assert json.loads((move / 'hosting/setup-hosting-review.json').read_text()) == result
    assert not (move / 'hosting/host-record.draft.json').exists()

    for source in ('coolify', 'vercel-supabase'):
        repo = project(source)
        protected = {p: p.read_bytes() for p in (repo / 'hosting').iterdir()}
        output = temporary / (source + '.json')
        original = json.loads((FIXTURES / (source + '.json')).read_text())
        output.write_text(json.dumps(original))
        command = ['draft', '--source', source, '--outputs', str(output), '--place', 'existing-place',
                   '--project', 'project-one', '--application', 'app-one', '--repository', 'example/tool',
                   '--commit', 'a'*40, '--merge-behaviour', 'automatic']
        if source == 'vercel-supabase':
            command += ['--supabase-project', 'supabase-one']
        run(repo, *command, ok=False)
        run(repo, 'route', '--already-running', 'yes', '--route', 'wire')
        result = run(repo, *command)
        fields = BASE | ({'merge.setting', 'recipe.proof', 'supabase.recovery', 'supabase.link'}
                         if source == 'vercel-supabase' else set())
        assert {n['field'] for n in result['notices']} == fields
        assert len(result['notices']) == len(fields) and all(n['reason'] for n in result['notices'])
        assert result['proof'] == 'drafted'
        target = repo / result['draft']
        record = json.loads(target.read_text())
        assert record['address'] is None and record['health_address'] is None
        assert record['last_backup_check'] is None and record['last_restore_drill'] is None
        assert record['services'] == record['rollback_targets'] == []
        assert record['recipe'] == 'existing-' + source and record['deploys_on_merge'] is True
        assert record['fit'] == 'unassessed' and {g['field'] for g in record['gaps']} == fields
        assert all(g['status'] == 'open' and 'acceptance' not in g for g in record['gaps'])
        assert run(repo, *command)['notices'] == []  # Open gaps do not gate continuation or repeat.
        acceptance = ['accept', '--field', 'last_restore_drill', '--words', 'I accept this gap for now.',
                      '--by', 'Owner', '--at', '2026-12-08T12:00:00Z']
        for invalid in [acceptance[:-1] + ['not-a-date'],
                        ['accept', '--field', 'unknown', *acceptance[3:]],
                        acceptance[:4] + ['token=withheld-provider-detail'] + acceptance[5:]]:
            refuse_unchanged(repo, *invalid, extra=(output,))
        run(repo, *acceptance)
        assert run(repo, *command)['notices'] == []
        record = json.loads(target.read_text())
        accepted = next(g for g in record['gaps'] if g['field'] == 'last_restore_drill')
        assert accepted['status'] == 'accepted'
        assert accepted['acceptance'] == {'words': 'I accept this gap for now.', 'by': 'Owner', 'at': '2026-12-08T12:00:00Z'}
        assert record['last_restore_drill'] is None
        # Acceptance must refuse a person's edited draft without changing either review file.
        saved_draft = target.read_bytes()
        edited = copy.deepcopy(record)
        edited['tool'] = 'person-edited-tool'
        target.write_text(json.dumps(edited))
        refuse_unchanged(repo, *acceptance, extra=(output,))
        target.write_bytes(saved_draft)

        # Valid output for another application cannot inherit this review's acceptance.
        other = copy.deepcopy(original)
        selection = command.copy()
        if source == 'coolify':
            other['application']['uuid'] = 'app-two'
            other['environment']['applications'] = [{'uuid': 'app-two'}]
            selection[selection.index('app-one')] = 'app-two'
        else:
            other['project']['id'] = other['deployment']['projectId'] = 'project-two'
            selection[selection.index('project-one')] = 'project-two'
        output.write_text(json.dumps(other))
        refuse_unchanged(repo, *selection, extra=(output,))
        output.write_text(json.dumps(original))

        # Invalid handovers and draft fields must be refused before either review file changes.
        handover = repo / 'hosting/handover.json'
        saved_handover = handover.read_bytes()
        invalid_handover = json.loads(saved_handover)
        invalid_handover['access'] = 'invalid'
        handover.write_text(json.dumps(invalid_handover))
        refuse_unchanged(repo, *command, extra=(output,))
        handover.write_bytes(saved_handover)
        invalid_place = project(source + '-invalid-place')
        run(invalid_place, 'route', '--already-running', 'yes', '--route', 'wire')
        selection = command.copy()
        selection[selection.index('existing-place')] = 'Invalid place'
        refuse_unchanged(invalid_place, *selection, extra=(output,))

        # Oversized and linked inputs contain otherwise valid output.
        output.write_text(json.dumps(original) + ' ' * (4 * 2**20))
        refuse_unchanged(repo, *command, extra=(output,))
        output.write_text(json.dumps(original))
        linked_output = temporary / (source + '-linked.json')
        linked_output.symlink_to(output)
        selection = command.copy()
        selection[selection.index(str(output))] = str(linked_output)
        refuse_unchanged(repo, *selection, extra=(linked_output, output))

        # A changed finding must be shown once and must not inherit another finding's acceptance.
        changed = copy.deepcopy(original)
        if source == 'coolify':
            changed['application']['status'] = 'exited'
            changed['application']['settings']['is_auto_deploy_enabled'] = False
            changed['deployments'] = []
            expected = {'runtime', 'merge.setting', 'deployment'}
        else:
            changed['deployment']['readyState'] = 'ERROR'
            changed['deployment']['meta']['githubCommitSha'] = 'b'*40
            expected = {'deployment', 'source.commit'}
        output.write_text(json.dumps(changed))
        assert {n['field'] for n in run(repo, *command)['notices']} == expected
        assert run(repo, *command)['notices'] == []
        for field in sorted(fields | expected):
            run(repo, 'accept', '--field', field, '--words', 'I accept ' + field + ' for now.',
                '--by', 'Owner', '--at', '2026-12-08T12:00:00Z')
        assert all(g['status'] == 'accepted' for g in json.loads(target.read_text())['gaps'])
        if source == 'coolify':
            changed['application']['settings'] = {}
            output.write_text(json.dumps(changed))
            assert [n['field'] for n in run(repo, *command)['notices']] == ['merge.setting']
            gap = next(g for g in json.loads(target.read_text())['gaps'] if g['field'] == 'merge.setting')
            assert gap['status'] == 'open' and 'acceptance' not in gap
            assert run(repo, *command)['notices'] == []
        # Selected identity mismatches and malformed input cannot replace the saved draft.
        invalid_outputs = []
        if source == 'coolify':
            for section, key, wrong_value in [('application', 'uuid', 'other'),
                                               ('application', 'git_repository', 'other/tool'),
                                               ('environment', 'project_uuid', 'other'),
                                               ('environment', 'applications', [])]:
                wrong = copy.deepcopy(original)
                wrong[section][key] = wrong_value
                invalid_outputs.append(wrong)
        else:
            for section, key, wrong_value in [('deployment', 'projectId', 'other'),
                                               ('deployment', 'id', 'other'),
                                               ('project', 'id', 'other'),
                                               ('project', 'link', {'type': 'gitlab', 'org': 'example', 'repo': 'tool'})]:
                wrong = copy.deepcopy(original)
                wrong[section][key] = wrong_value
                invalid_outputs.append(wrong)
        for value in invalid_outputs + [[], {'private_diagnostic': 'withheld-provider-detail'}]:
            output.write_text(json.dumps(value))
            refuse_unchanged(repo, *command, extra=(output,))
        output.write_text('{"application": {}, "application": {}}')
        refuse_unchanged(repo, *command, extra=(output,))
        output.write_text(json.dumps(original))
        if source == 'coolify':
            refuse_unchanged(repo, *command[:-2], extra=(output,))
        # Manual merge releases are represented without changing the existing provider setting.
        manual = command.copy()
        manual[manual.index('automatic')] = 'manual'
        run(repo, *manual)
        assert json.loads(target.read_text())['deploys_on_merge'] is False
        if source == 'coolify':
            output.write_text(json.dumps(changed))
            run(repo, *command)
            gap = next(g for g in json.loads(target.read_text())['gaps'] if g['field'] == 'runtime')
            assert gap['status'] == 'accepted' and gap['acceptance']['words'] == 'I accept runtime for now.'
            output.write_text(json.dumps(original))
        else:
            newer = copy.deepcopy(original)
            newer['deployment']['id'] = 'app-two'
            output.write_text(json.dumps(newer))
            selection = command.copy()
            selection[selection.index('app-one')] = 'app-two'
            assert run(repo, *selection)['notices'] == []
            output.write_text(json.dumps(original))
        for path, data in protected.items():
            assert path.read_bytes() == data
        assert output.read_text() == json.dumps(original)
        # Tampering or symbolic-link output cannot overwrite another local file.
        target.write_text('{}')
        refuse_unchanged(repo, *command, extra=(output,))
        target.unlink()
        outside = temporary / (source + '-outside')
        target.symlink_to(outside)
        refuse_unchanged(repo, *command, extra=(output, outside))
        assert not outside.exists()

    # Existing-host recovery acceptance binds the reviewed handover and reopens after edits.
    repo = project('bound-supabase')
    handover = repo/'hosting/handover.json'
    h = json.loads((ROOT/'.agents/tests/fixtures/contracts/handover/supabase.json').read_text())
    handover.write_text(json.dumps(h))
    output = temporary/'bound-supabase-output.json'
    output.write_text((FIXTURES/'vercel-supabase.json').read_text())
    run(repo, 'route', '--already-running', 'yes', '--route', 'wire')
    command = ['draft', '--source', 'vercel-supabase', '--outputs', str(output), '--place', 'existing-place',
               '--project', 'project-one', '--application', 'app-one', '--repository', 'example/tool',
               '--commit', 'a'*40, '--merge-behaviour', 'automatic', '--supabase-project', 'supabase-one']
    run(repo, *command)
    acceptance = ['accept', '--field', 'supabase.recovery', '--words', 'I accept service recovery.',
                  '--by', 'Owner', '--at', '2026-12-08T12:00:00Z']
    run(repo, *acceptance)
    target = repo/'hosting/host-record.draft.json'
    def recovery_gap():
        return next(g for g in json.loads(target.read_text())['gaps'] if g['field'] == 'supabase.recovery')
    binding_path = target.with_name(target.name + '.recovery-review.json')
    def recovery_review():
        return json.loads(binding_path.read_text())['bindings'][0]['review']
    assert set(recovery_gap()['acceptance']) == {'words', 'by', 'at'}
    first = recovery_review()
    assert first['tool'] == h['tool']['name'] and first['service'] == 'supabase'
    assert len(first['handover_sha256']) == 64
    run(repo, *command)
    assert recovery_review() == first
    h['outside_services'][0]['region'] = 'us-east-1'
    handover.write_text(json.dumps(h))
    refuse_unchanged(repo, *acceptance)
    run(repo, *command)
    assert recovery_gap()['status'] == 'open'
    run(repo, *acceptance)
    assert recovery_review()['handover_sha256'] != first['handover_sha256']

    # Coolify applications using Supabase share the same explicit recovery gap.
    repo = project('coolify-supabase')
    run(repo, 'route', '--already-running', 'yes', '--route', 'wire')
    output = temporary / 'coolify-supabase.json'
    value = json.loads((FIXTURES / 'coolify.json').read_text())
    value['supabase_projects'] = [{'id': 'supabase-one', 'status': 'ACTIVE_HEALTHY'}]
    output.write_text(json.dumps(value))
    command = ['draft', '--source', 'coolify', '--outputs', str(output), '--place', 'existing-place',
               '--project', 'project-one', '--application', 'app-one', '--repository', 'example/tool',
               '--commit', 'a'*40, '--merge-behaviour', 'automatic', '--supabase-project', 'supabase-one']
    notices = run(repo, *command)['notices']
    assert any(g['field'] == 'supabase.recovery' and "Backups and restore are Supabase's" in g['reason'] for g in notices)
    value['supabase_projects'][0]['status'] = 'INACTIVE'
    output.write_text(json.dumps(value))
    assert [g['field'] for g in run(repo, *command)['notices']] == ['supabase.runtime']
    value['supabase_projects'] = []
    output.write_text(json.dumps(value))
    run(repo, *command, ok=False)
print('Passed setup routes, offline drafts, withheld saved values, validation, review binding, gap acceptance and unchanged files after refusal.')
