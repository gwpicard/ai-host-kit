"""Inspect a Git-backed Coolify application from the historical Supabase recipe."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILLS / 'host-fit/scripts'))
sys.path.insert(0, str(SKILLS / 'check-live/scripts'))
import host_fit
from logs_probe import bounded, unique, Unavailable


class Refused(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def repo_name(value):
    match = re.fullmatch(r'(?:(?:https://github\.com/|git@github\.com:))?'
                         r'([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?', value or '')
    require(match and not match[1].endswith('/..') and not match[1].endswith('/.'),
            'Select a GitHub repository with an identifiable owner and name.')
    return match[1].lower()


def read_json(command, limit, timeout):
    return json.loads(bounded(command, limit, timeout), object_pairs_hook=unique)


def inspect_outputs(environment, app, deployments, project, application, repository, commit):
    """Read supplied CLI output without a provider call or a historical recipe marker."""
    require(environment.get('project_uuid') == project and environment.get('name') == 'production' and
            sum(row.get('uuid') == application for row in environment['applications']) == 1,
            'The selected application is absent from the production environment output.')
    require(app.get('uuid') == application and
            repo_name(app.get('git_repository')) == repo_name(repository),
            'The supplied application identity or repository differs from the selection.')
    gaps = {}
    if app.get('git_branch') != 'main':
        gaps['source.branch'] = 'The application does not track main. Check which merge releases it.'
    if app.get('status') not in ('running', 'running:healthy'):
        gaps['runtime'] = 'The supplied application output does not show a running application.'
    if not any(row.get('commit') == commit and row.get('status') == 'finished' for row in deployments):
        gaps['deployment'] = 'The supplied history does not confirm a finished deployment of the selected commit.'
    if (type(app.get('settings', {}).get('is_auto_deploy_enabled')) is not bool
            or app.get('watch_paths') or app.get('git_commit_sha') not in (None, '', 'HEAD')):
        gaps['merge.setting'] = 'The automatic deployment setting is missing or restricted. Check external workflows too.'
    return gaps, app.get('settings', {}).get('is_auto_deploy_enabled')


def inspect(args):
    repo = args.repo.resolve(strict=True)
    require(re.fullmatch(r'[0-9a-f]{40}', args.commit), 'Select the full deployed Git commit.')
    for value in (args.context, args.application, args.project):
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,80}', value), 'Invalid Coolify context or identifier.')
    require(re.fullmatch(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*', args.place), 'Use the place name from your inventory.')
    origin = urlsplit(args.origin)
    require(origin.scheme == 'https' and re.fullmatch(r'[A-Za-z0-9.-]+', origin.netloc)
            and args.origin == 'https://' + origin.netloc, 'Select one HTTPS application origin without a path.')
    git = ['git', '-C', str(repo)]
    root = Path(bounded(git + ['rev-parse', '--show-toplevel'], 4096, 10).decode().strip())
    require(repo == root.resolve(), 'Select the root of the application repository.')
    historical = bounded(git + ['show', args.commit + ':AGENTS.md'], 128 * 1024, 10).decode()
    require('Recipe: nextjs-supabase-on-coolify' in historical.splitlines(),
            'The selected deployed commit does not record the historical Coolify and Supabase recipe.')
    folder = repo / 'hosting'
    require(folder.resolve() == folder and (folder / 'handover.json').is_file()
            and not (folder / 'handover.json').is_symlink(),
            'The project needs its own migrated hosting/handover.json before adoption.')
    slug = repo_name(bounded(git + ['remote', 'get-url', 'origin'], 4096, 10).decode().strip())
    handover = host_fit.handover(repo / 'hosting/handover.json')
    require(handover['health']['path'] == '/api/health', 'This route checks the historical /api/health endpoint.')
    cli = ['coolify', '--context', args.context, '--format', 'json']
    environment = read_json(cli + ['project', 'environments', 'get', args.project, 'production'], 2**20, 45)
    require(environment.get('name') == 'production' and
            sum(row.get('uuid') == args.application for row in environment['applications']) == 1,
            'The selected application was not found in the selected production environment.')
    app = read_json(cli + ['app', 'get', args.application], 2**20, 45)
    source = app.get('git_repository')
    source_url = source if isinstance(source, str) and source.startswith(('https://github.com/', 'git@github.com:')) else app.get('git_full_url')
    require(isinstance(source_url, str) and source_url.startswith(('https://github.com/', 'git@github.com:'))
            and app.get('uuid') == args.application and app.get('git_branch') == 'main'
            and slug == repo_name(source) == repo_name(source_url), 'The application repository or main branch differs.')
    require(args.origin in [url.strip().rstrip('/') for url in (app.get('fqdn') or '').split(',')]
            and app.get('status') in ('running', 'running:healthy'),
            'The selected address or running application state could not be verified.')
    auto = app.get('settings', {}).get('is_auto_deploy_enabled')
    require(type(auto) is bool, 'Coolify did not report its automatic deployment setting.')
    rows = read_json(cli + ['app', 'deployments', 'list', args.application], 4 * 2**20, 45)
    require(isinstance(rows, list) and any(row.get('commit') == args.commit and row.get('status') == 'finished'
            and isinstance(row.get('deployment_uuid'), str) and row['deployment_uuid'] for row in rows),
            'Coolify did not return a finished deployment of the selected commit for this application.')
    response = bounded(['curl', '--disable', '--proto', '=https', '--max-time', '12', '--silent',
                        '--fail', '--write-out', '\n%{http_code}', '--', args.origin + '/api/health'], 16384, 15)
    payload, _, status = response.rpartition(b'\n')
    require(status == b'200', 'The live health endpoint did not return HTTP 200.')
    health = json.loads(payload, object_pairs_hook=unique)
    require(health.get('status') == 'ok' and health.get('database') == 'reachable'
            and health.get('commit') == args.commit, 'The live health response did not confirm the same commit and database.')
    gaps = {
        'last_restore_drill': 'A restore of a database row and private file has not been verified.',
        'last_backup_check': 'The backup destination, schedule and last successful transfer need checking.',
        'rollback_targets': 'No earlier release and compatible database have been verified.',
        'previews': 'Preview database isolation has not been verified.',
        'services': 'Supabase sign-in and the HTTP data API remain external. Their versions, region and plan terms need checking.',
    }
    summary = {'tool': handover['tool']['name'], 'production_commit': args.commit,
               'coolify_auto_deploy_enabled': auto, 'gaps': list(gaps)}
    if not args.write_record:
        return summary
    require(args.confirm_merge_behaviour in ('automatic', 'manual'),
            'Confirm what a main merge actually does, including external workflows, before writing the record.')
    require((args.confirm_merge_behaviour == 'automatic') == auto
            and not (auto and (app.get('watch_paths') or app.get('git_commit_sha') not in (None, '', 'HEAD'))),
            'The selected merge behaviour cannot be represented by this automatic deployment setting.')
    record = {'schema_version': '1.0', 'tool': handover['tool']['name'], 'recipe': 'existing-coolify',
              'place': args.place, 'address': None, 'health_address': None, 'deploys_on_merge': auto,
              'services': [], 'rollback_targets': [], 'last_backup_check': None, 'last_restore_drill': None,
              'fit': 'unassessed', 'gaps': [{'field': field, 'reason': why, 'status': 'open'} for field, why in gaps.items()]}
    host_fit.checked('host-record', record)
    target = folder / 'host-record.json'
    require(not target.is_symlink() and not target.exists(), 'A host record already exists. Review it before changing it.')
    with tempfile.NamedTemporaryFile(mode='w', dir=folder, prefix='.adoption-', encoding='utf-8') as out:
        json.dump(record, out, indent=2)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())
        os.link(out.name, target)
    summary['written'] = 'hosting/host-record.json'
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True, type=Path)
    for name in ('place', 'context', 'project', 'application', 'origin', 'commit'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--write-record', action='store_true')
    parser.add_argument('--confirm-merge-behaviour', choices=('automatic', 'manual'))
    try:
        summary = inspect(parser.parse_args())
    except Refused as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, Unavailable, subprocess.SubprocessError):
        sys.exit('Could not inspect the selected application or write its local record. Provider details withheld.')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
