#!/usr/bin/env python3
"""Rehearse both real installers in disposable projects, without a model or host."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = {'setup-hosting', 'go-live', 'check-live', 'change-live'}
BUILD_COMMANDS = {'setup-ai-build-kit', 'shape', 'implement', 'maintain', 'what-now'}
INSTALLER = 'skills@1.10.1'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def tracked_copy(source, destination):
    names = subprocess.check_output(['git', 'ls-files', '-z'], cwd=source).decode().split('\0')
    destination.mkdir()
    for name in filter(None, names):
        path = source / name
        require(path.is_file() and not path.is_symlink(), 'tracked source must be a regular file')
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def contents(folder):
    return {str(p.relative_to(folder)): p.read_bytes()
            for p in folder.rglob('*') if p.is_file()}


def rehearsal(build, output, offline_cache=None):
    for tool in ('git', 'node', 'npm', 'npx', 'claude'):
        if not shutil.which(tool):
            print('INCOMPLETE: missing ' + tool, file=sys.stderr)
            return 77
    require(build != ROOT, 'supply an AI Build Kit checkout')
    require(not output.exists(), 'output folder must be new')
    for source in (ROOT, build):
        require(output != source and source not in output.parents,
                'output must be outside both source repositories')
    inventory = (build / '.agents/tools/kit-inventory.txt').read_text().splitlines()
    declared = [line.removeprefix('command ').strip() for line in inventory if line.startswith('command ')]
    build_commands = set(declared)
    require(len(declared) == len(build_commands) and
            build_commands in (BUILD_COMMANDS, BUILD_COMMANDS | {'setup-hosting'}),
            'expected a five- or six-command Build Kit inventory')
    shared = COMMANDS
    shared_skills = shared | {'host-fit', 'live-requests'}
    output.mkdir(parents=True)
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(output / 'claude-config'),
               npm_config_cache=str(output / 'npm-cache'),
               DISABLE_TELEMETRY='1', DO_NOT_TRACK='1')
    if offline_cache:
        shutil.copytree(offline_cache / '_cacache', output / 'npm-cache/_cacache')
        env['npm_config_offline'] = 'true'
    logs = output / 'logs'; logs.mkdir()

    def run(name, args, cwd):
        print('Running ' + name, flush=True)
        with (logs / (name + '.log')).open('w') as log:
            result = subprocess.run([str(a) for a in args], cwd=cwd, env=env,
                                    stdout=log, stderr=subprocess.STDOUT, timeout=240)
        require(result.returncode == 0, name + ' failed; inspect its log')
        return (logs / (name + '.log')).read_text()

    sources = {}
    for name, source in (('ai-build-kit', build), ('ai-host-kit', ROOT)):
        sources[name] = output / (name + '-source')
        tracked_copy(source, sources[name])
    # The published entry fetches the stable branch from GitHub. Point the copy at
    # itself so the rehearsal installs the tracked files under review instead.
    market = sources['ai-host-kit'] / '.claude-plugin/marketplace.json'
    catalogue = json.loads(market.read_text())
    require(catalogue['plugins'][0]['source'].get('ref') == 'stable', 'unexpected Host Kit plugin source')
    catalogue['plugins'][0]['source'] = './'
    market.write_text(json.dumps(catalogue, indent=2) + '\n')

    evidence = {'installer': INSTALLER, 'commands': {}, 'source_revisions': {}}
    for name, source in (('ai-build-kit', build), ('ai-host-kit', ROOT)):
        evidence['source_revisions'][name] = subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=source).decode().strip()
    evidence['source_note'] = 'Tracked files are copied from disk; save the tree before a final rehearsal.'

    project = output / 'plugin-project'; project.mkdir()
    run('plugin-project-init', ['git', 'init', '-q'], project)
    run('claude-version', ['claude', '--version'], project)
    sentinel = project / 'AGENTS.md'; sentinel.write_text('Project instructions stay here.\n')
    app = project / 'app.txt'; app.write_text('Application code stays here.\n')
    unchanged = {p: p.read_bytes() for p in (sentinel, app)}

    def plugin_install(name):
        run(name + '-marketplace', ['claude', 'plugin', 'marketplace', 'add', sources[name],
                                   '--scope', 'local'], project)
        run(name + '-plugin', ['claude', 'plugin', 'install', name + '@' + name,
                              '--scope', 'local'], project)

    def installed(name, log):
        entries = json.loads(run(log, ['claude', 'plugin', 'list', '--json'], project))
        matches = [e for e in entries if e['id'] == name + '@' + name]
        require(len(matches) == 1 and matches[0]['enabled'], name + ' plugin is not enabled')
        if name == 'ai-host-kit':
            require(any(e['id'] == 'ai-build-kit@ai-build-kit' and e['enabled'] for e in entries),
                    'Build Kit plugin is no longer enabled')
        entry = matches[0]
        # Local marketplaces may load directly from their source folder.
        folder = Path(entry.get('readFromFolder') or entry['installPath'])
        require(output in folder.resolve().parents, 'plugin escaped the disposable folder')
        return folder

    def commands(folder):
        manifest = json.loads((folder / '.claude-plugin/plugin.json').read_text())
        paths = manifest['commands']
        require(all((folder / p).is_file() for p in paths), 'plugin command file is missing')
        require(len(paths) == len(set(paths)), 'plugin has duplicate command entries')
        return {Path(p).stem for p in paths}

    plugin_install('ai-build-kit')
    build_plugin = installed('ai-build-kit', 'plugin-before')
    before = contents(build_plugin)
    require(commands(build_plugin) == build_commands, 'Build Kit plugin differs from its inventory')
    plugin_install('ai-host-kit')
    host_plugin = installed('ai-host-kit', 'plugin-after')
    require(commands(host_plugin) == COMMANDS, 'Host Kit plugin must list four commands')
    require(contents(build_plugin) == before, 'Build Kit plugin changed')
    prefixed_host = {'ai-host-kit:' + n for n in commands(host_plugin)}
    prefixed_build = {'ai-build-kit:' + n for n in build_commands}
    require(not prefixed_host & prefixed_build, 'plugin command clash')
    require(all(p.read_bytes() == data for p, data in unchanged.items()), 'project files changed')
    evidence['commands']['plugin'] = sorted(prefixed_host)
    evidence['commands']['plugin_build'] = sorted(prefixed_build)
    evidence['plugin_build_kit_unchanged'] = True
    print('PASS: plugin lists four prefixed commands; Build Kit is unchanged.', flush=True)

    project = output / 'shared-project'; project.mkdir()
    sentinel = project / 'AGENTS.md'; sentinel.write_text('Project instructions stay here.\n')
    app = project / 'app.txt'; app.write_text('Application code stays here.\n')
    unchanged = {p: p.read_bytes() for p in (sentinel, app)}
    # skills list reports universal clients only if their configuration exists.
    # Model the selected clients in this rehearsal's disposable home.
    fixture_home = output / 'shared-home'
    for name in ('.codex', '.cursor', '.gemini', '.copilot'):
        (fixture_home / name).mkdir(parents=True)
    env.update(HOME=str(fixture_home), CODEX_HOME=str(fixture_home / '.codex'))
    installer = ['npx', '--yes', INSTALLER, 'add']
    agents = ['--agent', 'codex', 'claude-code', 'cursor', 'gemini-cli', 'github-copilot', '--yes']
    run('shared-build-kit', installer + [sources['ai-build-kit'], '--skill', '*'] + agents, project)
    folders = [project / '.agents/skills', project / '.claude/skills']
    before = {folder: contents(folder) for folder in folders}
    names_before = {p.name for p in folders[0].iterdir()}
    for folder in folders:
        require(all((folder / name / 'SKILL.md').is_file() for name in build_commands),
                'a shared Build Kit command is missing')
        require(not any((folder / name).exists() or (folder / name).is_symlink()
                        for name in shared_skills - build_commands),
                'a selected Host Kit destination is already occupied')
    lock = project / 'skills-lock.json'
    lock_before = json.loads(lock.read_text())['skills'] if lock.exists() else None
    removed = 'setup-hosting' in build_commands
    if removed:
        # This disposable removal stands in for the person's approval during
        # the Build Kit update. Every other installed file and record must stay.
        run('shared-remove-build-setup', ['npx', '--yes', INSTALLER, 'remove',
                                        'setup-hosting'] + agents, project)
        listing = json.loads(run('shared-list-after-removal',
                                 ['npx', '--yes', INSTALLER, 'list', '--json'], project))
        require(not any(s['name'] == 'setup-hosting' for s in listing),
                'Build Kit setup-hosting is still listed after removal')
        for folder in folders:
            path = folder / 'setup-hosting'
            require(not path.exists() and not path.is_symlink(),
                    'Build Kit setup-hosting destination remains after removal')
            retained = {name: data for name, data in before[folder].items()
                        if not name.startswith('setup-hosting/')}
            require(contents(folder) == retained, 'other Build Kit files changed during removal')
            before[folder] = retained
        if lock_before is not None:
            retained = {name: data for name, data in lock_before.items() if name != 'setup-hosting'}
            require(json.loads(lock.read_text())['skills'] == retained,
                    'other Build Kit source records changed during removal')
            lock_before = retained
        names_before -= {'setup-hosting'}
        build_commands = build_commands - {'setup-hosting'}
    for folder in folders:
        require(not any((folder / name).exists() or (folder / name).is_symlink()
                        for name in shared_skills), 'a selected Host Kit destination is already occupied')
    run('shared-host-kit', installer + [sources['ai-host-kit'], '--skill'] + sorted(shared_skills) + agents, project)
    for folder in folders:
        after = contents(folder)
        require(all(after.get(name) == data for name, data in before[folder].items()),
                'installed Build Kit files changed')
        for name in shared_skills:
            require((folder / name / 'SKILL.md').read_bytes() ==
                    (sources['ai-host-kit'] / '.agents/skills' / name / 'SKILL.md').read_bytes(),
                    'Host Kit skill differs from source: ' + name)
    names_after = {p.name for p in folders[0].iterdir()}
    require(names_after == names_before | shared_skills, 'unexpected shared skill selection')
    # Resolve the same imports as check-live before its first provider read.
    # Run outside the source checkout with no provider credentials or network calls.
    for folder in folders:
        scripts = folder / 'host-fit/resources/recipes/coolify-hetzner/scripts'
        run('check-live-runtime-' + folder.parent.name,
            [sys.executable, '-B', '-I', '-c',
             "import sys; sys.path.insert(0, sys.argv[1]); "
             "from check import load_reader; from api import approval_gate; "
             "reader = load_reader(); assert reader.read_json(reader.ROOT / reader.SCHEMAS['place-record']); "
             "gate = approval_gate(); assert (gate.RESOURCES / 'encryption.tf').is_file()",
             scripts], project)
        run('state-backend-runtime-' + folder.parent.name,
            [sys.executable, '-B', '-I', '-c', """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from setup import Refused, approval_gate, initialise_s3
try:
    initialise_s3(approval_gate(), Path('missing-backend-fixture.json'))
except Refused as exc:
    assert str(exc) == 'Storage initialisation refused; no later stage ran.'
else:
    raise AssertionError('The installed helper accepted a missing backend configuration')
""", scripts], project)
        run('tool-health-runtime-' + folder.parent.name,
            [sys.executable, '-B', '-I', folder / 'check-live/scripts/tool_health.py', '--help'], project)
    if lock_before is not None:
        lock_after = json.loads(lock.read_text())['skills']
        require(all(lock_after.get(name) == data for name, data in lock_before.items()),
                'Build Kit source records changed')
    listing = json.loads(run('shared-list', ['npx', '--yes', INSTALLER, 'list', '--json'], project))
    owners = {}
    for name in sorted(build_commands | shared_skills):
        matches = [s for s in listing if s['name'] == name and s['scope'] == 'project']
        require(len(matches) == 1, 'shared installer must list one skill named ' + name)
        owner = 'ai-build-kit' if name in build_commands else 'ai-host-kit'
        require(matches[0]['source'] == str(sources[owner]), 'shared skill has the wrong source')
        owners[name] = owner
        require({'Codex', 'Claude Code', 'Cursor', 'Gemini CLI', 'GitHub Copilot'} <=
                set(matches[0]['agents']), 'shared skill is missing a selected coding agent')
    require(all(p.read_bytes() == data for p, data in unchanged.items()), 'project files changed')
    evidence['commands']['shared'] = sorted(shared)
    evidence['shared_skill_owners'] = owners
    evidence['shared_removed_build_kit_commands'] = ['setup-hosting'] if removed else []
    evidence['shared_retained_build_kit_unchanged'] = True
    (output / 'evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(f'PASS: shared route adds {len(shared)} Host Kit commands and their runtime '
          f'alongside {len(build_commands)} unchanged Build Kit commands.')
    print('Evidence and installer logs: ' + str(output))
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build_kit', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--offline-cache', type=Path,
                        help='copy a previous rehearsal’s npm content cache and run npm offline')
    args = parser.parse_args()
    try:
        sys.exit(rehearsal(args.build_kit.resolve(), args.output.resolve(), args.offline_cache))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print('FAIL or INCOMPLETE: ' + str(exc), file=sys.stderr)
        sys.exit(1)
