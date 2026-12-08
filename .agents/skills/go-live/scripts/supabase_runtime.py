"""Run a private container whose database, sign-in and files stay in Supabase."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
import build_image as build
from build_image import host_fit, gate

FREE = {'field': 'supabase.free', 'reason': 'Supabase Free has no backups and may pause after seven days of low activity.', 'status': 'open'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def service(tool):
    entries = tool.get('outside_services', [])
    require(len(entries) == 1 and entries[0]['service'] == 'supabase'
            and 'database' in entries[0]['provides'], 'Select a handover whose database stays in Supabase.')
    return entries[0]


def registration(tool, origin):
    entry = service(tool)
    host_fit.checked('host-record', blank(tool, 'registration', address=origin))
    return {'page': 'Supabase dashboard, Authentication, URL Configuration',
            'Site URL': origin, 'Redirect URLs': [origin.rstrip('/') + path for path in entry.get('sign_in_redirect_paths', [])]}


def blank(tool, place, **fields):
    value = dict(schema_version='1.0', tool=tool['tool']['name'], recipe='supabase-private-containers',
                 place=place, address=None, health_address=None, deploys_on_merge=False,
                 services=[], rollback_targets=[], last_backup_check=None, last_restore_drill=None,
                 fit='unassessed', gaps=host_fit.recovery_gaps(tool))
    value.update(fields)
    return value


def save_new(path, value):
    with path.open('x') as out:
        json.dump(value, out, indent=2)
        out.write('\n')


def draft(tool, place, plan, path):
    service(tool)
    value = blank(tool, place)
    if plan == 'free':
        value['gaps'].append(dict(FREE))
    if path.exists():
        old = host_fit.read('host-record', path)
        require(old['tool'] == value['tool'] and old['place'] == place
                and [(g['field'], g['reason']) for g in old['gaps']] == [(g['field'], g['reason']) for g in value['gaps']],
                'Keep the earlier review and use a new draft for changed findings.')
        return {'notices': [], 'draft': old}
    host_fit.record_for_write(value)
    save_new(path, value)
    return {'notices': value['gaps'], 'draft': value}


def accept(path, field, words, by, at, output, handover=None):
    value = host_fit.read('host-record', path)
    require(gate.safe_words(words) and gate.safe_words(by), 'Record the person\'s words and name.')
    matches = [gap for gap in value['gaps'] if gap['field'] == field]
    require(len(matches) == 1, 'Select one named gap from the draft.')
    reviews = host_fit.read_recovery_reviews(path)
    acceptance = dict(words=words, by=by, at=at)
    if field.endswith('.recovery'):
        require(handover is not None and handover['tool']['name'] == value['tool'], 'Review the handover for this tool before accepting recovery.')
        host_fit.checked('handover', handover)
        review = host_fit.recovery_review(handover, field)
        require(review is not None, 'The handover does not declare this service recovery gap.')
    matches[0].update(status='accepted', acceptance=acceptance)
    if field.endswith('.recovery'):
        reviews = host_fit.bind_recovery(value, field, handover, reviews)
    host_fit.record_for_write(value, handover=handover, recovery_reviews=reviews)
    require(not output.exists() and not host_fit.recovery_review_path(output).exists(), 'Use a new output and recovery review path.')
    host_fit.save_recovery_reviews(output, reviews)
    save_new(output, value)


def protected(path, names):
    require(path.is_file() and path.stat().st_size <= 65536, 'Use a dedicated protected settings file of at most 64 KiB.')
    before = path.stat()
    gate.configure_secrets(path)
    values = dict(gate.SECRET_VALUES)
    after = path.stat()
    stamp = lambda row: [row.st_dev, row.st_ino, row.st_size, row.st_ctime_ns]
    require(stamp(before) == stamp(after) and set(values) == set(names)
            and all(isinstance(value, str) and 1 <= len(value) <= 4096
                    and all(32 <= ord(c) <= 126 for c in value) for value in values.values()),
            'Supply exactly the declared settings with non-empty single-line values.')
    return values, stamp(after)


def select(args):
    # Read only the committed declaration, without invoking the Postgres selector.
    with tempfile.TemporaryFile() as archive:
        build.prepare_source(args.repo, args.commit, archive)
        with tarfile.open(fileobj=archive, mode='r:') as tree:
            tool = json.load(tree.extractfile('hosting/handover.json'))
        entry = service(tool)
        build_names = [c['name'] for c in tool['config'] if c['phase'] == 'build']
        runtime_names = [c['name'] for c in tool['config'] if c['phase'] == 'runtime']
        public, public_stamp = protected(args.build_settings, build_names)
        values, runtime_stamp = protected(args.runtime_settings, runtime_names)
        _, _, context = build.prepare_source(args.repo, args.commit, archive, public)
    commit_env = tool['health'].get('commit_env')
    require(not commit_env or values.get(commit_env) == args.commit, 'Set the declared health commit setting to this source commit.')
    require('PORT' not in values or values['PORT'] == str(tool['processes']['web']['port']), 'Set PORT to the declared web port.')
    require(tool['access'] == 'private' and re.fullmatch(r'https://[a-z0-9][a-z0-9.-]*\.ts\.net', args.origin),
            'Use a private tailnet HTTPS origin.')
    require(not tool.get('postgres') and not tool['processes'].get('migrate')
            and not tool.get('files') and not tool.get('jobs') and not tool.get('sign_in'),
            'This route runs the app with its data services in Supabase; separate host data services need another route.')
    require(set(entry['config_names']).issubset(set(public) | set(values)), 'Supply every outside-service configuration name.')
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', args.image_id), 'Select the full verified image ID.')
    place, image, _ = build.build_effect(args.place, tool['tool']['name'], args.commit, context)
    journal = host_fit.rv.read_json(args.place.with_name('place-progress.json'))
    require(journal.get('record') == place, 'Match the Place and its setup journal.')
    suffix = journal['tailnet_suffix']
    host = args.origin[8:]
    require(host.endswith('.' + suffix), 'Use the recorded tailnet suffix.')
    private_name = host[:-(len(suffix) + 1)]
    require(re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', private_name)
            and private_name != place['infrastructure']['plumbing']['tailnet_service_name'],
            'Choose a private service name distinct from the canary.')
    name = 'ahk-' + tool['tool']['name']
    require(len(name) <= 63, 'Use a tool name of at most 59 characters for this container route.')
    command = shlex.split(tool['processes']['web']['command'])
    require(command, 'Declare the web command.')
    spec = {'image': args.image_id, 'command': command, 'restart': 'unless-stopped',
            'labels': {'traefik.enable': 'false',
            'org.ai-host-kit.tool': tool['tool']['name'], 'org.ai-host-kit.place': place['place']['name'],
            'docktail.service.enable': 'true', 'docktail.service.name': private_name,
            'docktail.service.port': str(tool['processes']['web']['port']),
            'docktail.service.service-port': '443', 'docktail.service.protocol': 'http'}}
    definition = {'services': {'web': spec}}
    if tool['processes'].get('worker'):
        worker_command = shlex.split(tool['processes']['worker']['command'])
        require(worker_command, 'Declare the worker command.')
        definition['services']['worker'] = dict(spec, command=worker_command, labels={k:v for k,v in spec['labels'].items() if not k.startswith('docktail.')})
    packet = dict(name=name, image=args.image_id, tag=image, context=context, commit=args.commit,
                  definition=definition, values=values)
    effect = dict(action='tool-run-supabase', place_sha256=build.fingerprint(place),
                  plan_sha256=build.fingerprint(dict(settings_files=[public_stamp, runtime_stamp],
                                                    definition=definition, commit=args.commit, context=context)),
                  effect=f"Create or replace private container {name} on {place['place']['name']} with image {args.image_id[7:19]} from commit {args.commit[:12]} on server {place['infrastructure']['server_id']}. "
                  f"The origin is {args.origin}; tailnet policy controls who can reach it. "
                  "The app receives its declared runtime settings and can contact Supabase. Server and Docker administrators can read them. "
                  "No database, database roles or migrations are created. Startup can write live Supabase data or send mail; those effects cannot be undone by returning to an earlier image.")
    gate.effect_sha(effect)
    return tool, place, packet, effect, registration(tool, args.origin)


REMOTE = r'''
import fcntl, json, os, pathlib, subprocess, sys
server, mode, claim = sys.argv[1:]
p = json.load(sys.stdin)
def run(*args, **kw):
    return subprocess.run(list(args), check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw).stdout
assert run('curl','--noproxy','*','-fsS','--max-time','5','http://169.254.169.254/hetzner/v1/metadata/instance-id').decode().strip() == server
image = json.loads(run('docker','image','inspect',p['tag']))[0]
assert image['Id'] == p['image']
assert image['Config']['Labels']['org.ai-host-kit.context'] == p['context']
assert image['Config']['Labels']['org.opencontainers.image.revision'] == p['commit']
root = pathlib.Path('/root/.ai-host-kit-supabase')
if mode == 'apply':
    root.mkdir(mode=0o700, exist_ok=True)
assert root.is_dir() and not root.is_symlink()
with open(root / (p['name'] + '.lock'), 'a' if mode == 'apply' else 'r') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    folder = root / p['name']
    claims = root / 'claims'
    if mode == 'apply':
        existing = run('docker','ps','-aq','--filter','label=com.docker.compose.project=' + p['name']).decode().split()
        for identity in existing:
            row = json.loads(run('docker','inspect',identity))[0]
            assert all(row['Config']['Labels'].get(k) == v for k,v in p['definition']['services']['web']['labels'].items() if k.startswith('org.ai-host-kit.'))
        claims.mkdir(mode=0o700, exist_ok=True)
        assert not claims.is_symlink()
        (claims / claim).mkdir(mode=0o700)  # Spend before the first settings or container write.
        folder.mkdir(mode=0o700, exist_ok=True)
        assert not folder.is_symlink()
        definition = json.loads(json.dumps(p['definition']))
        for spec in definition['services'].values():
            spec['environment'] = {k:v.replace('$','$$') for k,v in p['values'].items()}
        target = folder / 'compose.json'
        assert not target.is_symlink()
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as out:
            json.dump(definition, out)
        run('docker','compose','--project-name',p['name'],'--file',str(folder / 'compose.json'),'up','-d')
    ids = run('docker','compose','--project-name',p['name'],'--file',str(folder / 'compose.json'),'ps','-q').decode().split()
    assert len(ids) == len(p['definition']['services'])
    found = set()
    for identity in ids:
        row = json.loads(run('docker','inspect',identity))[0]
        role = row['Config']['Labels']['com.docker.compose.service']
        assert role not in found
        found.add(role)
        spec = p['definition']['services'][role]
        assert row['Image'] == p['image'] and row['State']['Running'] is True
        assert row['Config']['Cmd'] == spec['command']
        assert not row['HostConfig']['PortBindings'] and row['HostConfig']['NetworkMode'] != 'host'
        assert row['Config']['Labels']['com.docker.compose.project'] == p['name']
        assert all(row['Config']['Labels'].get(k) == v for k,v in spec['labels'].items())
        actual = dict(item.split('=',1) for item in row['Config']['Env'])
        assert all(actual.get(k) == v for k,v in p['values'].items())
    assert found == set(p['definition']['services'])
    print('verified')
'''


def remote(place, packet, mode, claim):
    build.bootstrap(place)
    infra = place['infrastructure']
    command = shlex.join(['python3', '-I', '-c', REMOTE, str(infra['server_id']), mode, claim])
    result = subprocess.run(['tailscale', 'ssh', 'root@' + build.tailnet_address(infra['tailnet_ipv4']), command],
                            input=json.dumps(packet).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=build.tailscale_env(), timeout=120)
    require(result.returncode == 0 and result.stdout == b'verified\n',
            'The container operation is unverified. Inspect the saved attempt on the host before another apply; values are withheld.')


def execute(args):
    tool, place, packet, effect, urls = select(args)
    if args.stage == 'plan':
        return dict(effect=effect, commit=args.commit, image_id=args.image_id, sign_in=urls, migrations_question='Has the project applied ' + service(tool)['migrations']['command'] + ' to this Supabase project before this release?')
    if args.stage == 'apply':
        with gate.terminal() as tty:
            require(gate.typed(tty, 'Has the project applied ' + service(tool)['migrations']['command'] + ' to this Supabase project? Type yes to confirm (shown): ').strip().lower() == 'yes',
                    'Apply the project migrations before releasing.')
            migration = dict(by=gate.typed(tty, 'Your name (shown): '), at=datetime.now(timezone.utc).isoformat(), words='The project migrations are applied.', commit=args.commit)
            require(gate.safe_words(migration['by']), 'Record who confirmed the migrations.')
        require(args.approval is not None, 'Select a new approval file.')
        gate.approve_effect(effect, args.approval)
        gate.match_effect(effect, args.approval)
        require(select(args)[:4] == (tool, place, packet, effect), 'The selected deployment changed during approval.')
        # Retain the answer beside this release approval before sending a write.
        save_new(args.approval.with_suffix('.migrations.json'), migration)
    remote(place, packet, args.stage, gate.effect_sha(effect))
    return {'container': 'verified', 'commit': args.commit, 'sign_in': urls,
            'recovery': 'Record Supabase recovery as an accepted gap; check application health separately.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='stage', required=True)
    d = sub.add_parser('draft')
    d.add_argument('--handover', required=True, type=Path)
    d.add_argument('--place-name', required=True)
    d.add_argument('--supabase-plan', required=True, choices=('free', 'paid', 'unknown'))
    d.add_argument('--output', required=True, type=Path)
    a = sub.add_parser('accept')
    a.add_argument('--draft', required=True, type=Path)
    a.add_argument('--handover', required=True, type=Path)
    for key in ('field', 'words', 'by', 'at'):
        a.add_argument('--' + key, required=True)
    a.add_argument('--output', required=True, type=Path)
    for stage in ('plan', 'apply', 'check'):
        p = sub.add_parser(stage)
        for key in ('repo', 'place', 'build-settings', 'runtime-settings'):
            p.add_argument('--' + key, required=True, type=Path)
        for key in ('commit', 'image-id', 'origin'):
            p.add_argument('--' + key, required=True)
        p.add_argument('--approval', type=Path)
    args = parser.parse_args()
    if args.stage == 'draft':
        result = draft(host_fit.handover(args.handover), args.place_name, args.supabase_plan, args.output)
    elif args.stage == 'accept':
        accept(args.draft, args.field, args.words, args.by, args.at, args.output, host_fit.handover(args.handover))
        result = {'accepted': args.field}
    else:
        result = execute(args)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, tarfile.TarError, subprocess.SubprocessError, gate.GateRefused):
        sys.exit('Could not complete the Supabase container step. Check the declarations, protected inputs and saved attempt; values are withheld.')
