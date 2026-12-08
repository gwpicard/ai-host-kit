"""Route setup and draft an existing host record from supplied read-only CLI output."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.dont_write_bytecode = True
from adopt_coolify import Refused, require, repo_name, inspect_outputs, host_fit

QUESTION = 'Does this tool already run somewhere?'
BASE_GAPS = {
    'last_restore_drill': 'Restoring this tool and its private files has not been verified.',
    'last_backup_check': 'The backup destination, schedule and last successful transfer have not been verified.',
    'rollback_targets': 'An earlier release and its database compatibility have not been verified.',
    'previews': 'Preview data isolation has not been verified.',
    'services': 'Service versions, regions, access and plan terms still need checking.',
    'health_address': 'Live health has not been checked by this local reader.',
    'fit': 'The handover needs have not been assessed against this existing hosting.',
}


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4 * 2**20,
            'Select a regular JSON file of at most four MiB.')
    return host_fit.rv.read_json(path)


def save(path, value):
    require(not path.is_symlink(), 'A local review file must not be a symbolic link.')
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8', delete=False) as out:
        temporary = Path(out.name)
        try:
            json.dump(value, out, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def paths(repo):
    repo = repo.resolve(strict=True)
    folder = repo / 'hosting'
    require(folder.is_dir() and folder.resolve() == folder,
            'Select the project with its own hosting folder.')
    return folder / 'setup-hosting-review.json', folder / 'host-record.draft.json'


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def vercel_outputs(outputs, args):
    project, deployment = outputs['project'], outputs['deployment']
    require(project['id'] == args.project and deployment['id'] == args.application
            and deployment['projectId'] == args.project,
            'The supplied Vercel project or deployment differs from the selection.')
    link = project['link']
    require(link.get('type') == 'github' and repo_name(link['org'] + '/' + link['repo']) == repo_name(args.repository),
            'The Vercel Git repository differs from the selection.')
    gaps = {}
    if deployment.get('readyState') != 'READY' or deployment.get('target') != 'production':
        gaps['deployment'] = 'The supplied deployment is not confirmed ready in production.'
    meta = deployment.get('meta', {})
    if meta.get('githubCommitSha') != args.commit or meta.get('githubCommitRef') != 'main':
        gaps['source.commit'] = 'The supplied production deployment does not confirm main at the selected commit.'
    gaps['merge.setting'] = 'Vercel output alone does not establish what a merge does. Check Git integration and external workflows.'
    gaps['recipe.proof'] = 'The Vercel plus Supabase reader is drafted and tested offline, without a recorded real run.'
    return gaps


def draft(args, journal, target):
    state = read(journal)
    require(state.get('route') == 'wire', 'Choose the wire route before drafting an existing host record.')
    h = host_fit.checked('handover', read(journal.parent / 'handover.json'))
    require(re.fullmatch(r'[0-9a-f]{40}', args.commit), 'Select the full deployed commit.')
    repository = repo_name(args.repository)
    for value in (args.project, args.application, args.supabase_project):
        require(value is None or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}', value),
                'Select plain provider identifiers.')
    outputs = read(args.outputs)
    gaps = dict(BASE_GAPS)
    if args.source == 'coolify':
        found, auto = inspect_outputs(outputs['environment'], outputs['application'], outputs['deployments'],
                                      args.project, args.application, repository, args.commit)
        gaps.update(found)
        if type(auto) is bool and auto != (args.merge_behaviour == 'automatic'):
            gaps['merge.setting'] = 'The confirmed merge behaviour differs from Coolify automatic deployment. External workflows need checking.'
    else:
        require(args.supabase_project, 'Select the Supabase project for this Vercel application.')
        gaps.update(vercel_outputs(outputs, args))
    for gap in host_fit.recovery_gaps(h):
        gaps[gap['field']] = gap['reason']
    if h.get('outside_services'):
        gaps['previews'] = 'Previews are off for this Supabase project.'
        if getattr(args, 'supabase_plan', None) == 'free':
            gaps['supabase.free'] = 'Supabase Free has no backups and may pause after seven days of low activity.'
    if args.supabase_project:
        projects = [row for row in outputs['supabase_projects'] if row.get('id') == args.supabase_project]
        require(len(projects) == 1,
                'The selected Supabase project is absent or repeated in the supplied project list.')
        if projects[0].get('status') != 'ACTIVE_HEALTHY':
            gaps['supabase.runtime'] = 'The supplied Supabase project list does not confirm an active healthy project.'
        if not host_fit.recovery_gaps(h):
            gaps['supabase.recovery'] = "Backups and restore are Supabase's. Their coverage and a restore of this tool have not been verified."
        gaps['supabase.link'] = 'The project list does not prove which Supabase project the application uses. Confirm that link privately.'
    identity = {'source': args.source, 'project': args.project,
                'application': args.application if args.source == 'coolify' else None,
                'repository': repository, 'supabase_project': args.supabase_project,
                'tool': h['tool']['name'], 'place': args.place}
    require('identity' not in state or state['identity'] == identity,
            'This review belongs to another application. Preserve it and use a separate project review.')
    old = state.get('record')
    if target.exists() or target.is_symlink():
        require(old is not None and read(target) == old,
                'The draft differs from its review journal. Preserve and review those edits first.')
    record = {'schema_version': '1.0', 'tool': h['tool']['name'], 'recipe': 'existing-' + args.source,
              'place': args.place, 'address': None, 'health_address': None,
              'deploys_on_merge': args.merge_behaviour == 'automatic', 'services': [],
              'rollback_targets': [], 'last_backup_check': None, 'last_restore_drill': None,
              'fit': 'unassessed', 'gaps': []}
    acceptances = state.get('acceptances', {})
    bindings = host_fit.read_recovery_reviews(target)
    recovery_reviews = {gap['field']: host_fit.recovery_review(h, gap['field']) for gap in host_fit.recovery_gaps(h)}
    notified = state.get('notified', [])
    notices = []
    for field, reason in gaps.items():
        gap = {'field': field, 'reason': reason, 'status': 'open'}
        key = fingerprint([field, reason])
        if key in acceptances:
            acceptance = acceptances[key]
            if field not in recovery_reviews or any(
                    b == dict(field=field, reason=reason, acceptance=acceptance, review=recovery_reviews[field])
                    for b in (bindings or {}).get('bindings', [])):
                gap.update(status='accepted', acceptance=acceptance)
        record['gaps'].append(gap)
        if key not in notified:
            notices.append({'field': field, 'reason': reason})
            notified.append(key)
    host_fit.record_for_write(record)
    state.update(identity=identity, record=record, notified=notified, proof='drafted',
                 recovery_reviews=recovery_reviews,
                 selected_commit=args.commit, selected_application=args.application)
    save(target, record)
    save(journal, state)
    return {'draft': 'hosting/host-record.draft.json', 'proof': 'drafted', 'notices': notices,
            'open_gap_fields': [g['field'] for g in record['gaps'] if g['status'] == 'open']}


def accept(args, journal, target):
    state = read(journal)
    record = state['record']
    require(read(target) == record, 'The draft differs from its review journal. Review those edits first.')
    matches = [gap for gap in record['gaps'] if gap['field'] == args.field]
    require(len(matches) == 1, 'Select one gap from this draft.')
    matches[0].update(status='accepted', acceptance={'words': args.words, 'by': args.by, 'at': args.at})
    if args.field in state.get('recovery_reviews', {}):
        h = host_fit.checked('handover', read(journal.parent / 'handover.json'))
        review = host_fit.recovery_review(h, args.field)
        require(review == state['recovery_reviews'][args.field], 'The handover changed. Review a fresh draft before accepting recovery.')
        bindings = host_fit.bind_recovery(record, args.field, h, host_fit.read_recovery_reviews(target))
    else:
        bindings = host_fit.read_recovery_reviews(target)
    host_fit.record_for_write(record)
    key = fingerprint([matches[0]['field'], matches[0]['reason']])
    state.setdefault('acceptances', {})[key] = matches[0]['acceptance']
    if bindings is not None:
        save(host_fit.recovery_review_path(target), bindings)
    save(target, record)
    save(journal, state)
    return {'accepted': args.field, 'draft': 'hosting/host-record.draft.json'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('start')
    route = sub.add_parser('route')
    route.add_argument('--already-running', choices=('yes', 'no'), required=True)
    route.add_argument('--route', choices=('wire', 'move'))
    route.add_argument('--target')
    draft_parser = sub.add_parser('draft')
    draft_parser.add_argument('--source', choices=('coolify', 'vercel-supabase'), required=True)
    draft_parser.add_argument('--outputs', type=Path, required=True)
    for name in ('place', 'project', 'application', 'repository', 'commit'):
        draft_parser.add_argument('--' + name, required=True)
    draft_parser.add_argument('--supabase-project')
    draft_parser.add_argument('--supabase-plan', choices=('free', 'paid', 'unknown'))
    draft_parser.add_argument('--merge-behaviour', choices=('automatic', 'manual'), required=True)
    acceptance = sub.add_parser('accept')
    for name in ('field', 'words', 'by', 'at'):
        acceptance.add_argument('--' + name, required=True)
    for command in (route, draft_parser, acceptance):
        command.add_argument('--repo', type=Path, default=Path('.'))
    args = parser.parse_args()
    if args.action in ('draft', 'accept') or (args.action == 'route' and args.target):
        if host_fit.rv.dependencies() is None:
            sys.exit(2)
    try:
        if args.action == 'start':
            result = {'question': QUESTION}
        else:
            journal, target = paths(args.repo)
            if args.action == 'route':
                require(not journal.exists() and not journal.is_symlink(),
                        'A setup review already exists. Continue it rather than replacing it.')
                if args.already_running == 'no':
                    require(args.route is None and args.target is None, 'New hosting has no existing-host route or move target.')
                    result = {'route': 'new', 'next': 'host-fit'}
                else:
                    require(args.route, 'Choose wire or move for the existing hosting.')
                    require((args.route == 'move') == bool(args.target), 'Name a target only for a move.')
                    if args.target:
                        require(args.target.strip(), 'Name the destination for the move.')
                        host_fit.checked('host-record', dict(schema_version='1.0', tool='move', recipe=args.target,
                            place='move', address=None, health_address=None, deploys_on_merge=False, services=[],
                            rollback_targets=[], last_backup_check=None, last_restore_drill=None, fit='unassessed', gaps=[]))
                    result = {'route': args.route, 'next': 'host-fit' if args.route == 'move' else 'draft'}
                    if args.target:
                        result['target'] = args.target
                save(journal, result)
            elif args.action == 'draft':
                result = draft(args, journal, target)
            else:
                result = accept(args, journal, target)
    except Refused as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        sys.exit('Could not read the supplied output or save the local review. Input details withheld.')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
