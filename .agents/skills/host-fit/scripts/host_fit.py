"""Local host choice. Reads declarations; never contacts a provider."""
import argparse
import contextlib
from datetime import date
import io
import hashlib
import os
import json
from pathlib import Path
import re
import sys
import tempfile

sys.dont_write_bytecode = True

RESOURCES = Path(__file__).resolve().parents[1] / 'resources'
sys.path.insert(0, str(RESOURCES))
import record_validation as rv
rv.ROOT = RESOURCES
RECIPES = RESOURCES / 'recipes'
HOSTS = ('azure', 'coolify-hetzner', 'vercel-postgres')
CHOICES = HOSTS + ('existing',)
TRADE = {
    'existing': 'Keeps the organisation in its recorded place; this provider has no recipe, so its hosting capabilities remain unknown.',
    'azure-required': "Stays inside your company's Microsoft account and sign-in; someone with admin rights in your directory must approve the app once.",
    'azure': 'Runs long work without a server to keep; needs an Azure subscription; a Microsoft 365 firm already has the directory it would sign in with.',
    'coolify-hetzner': 'One server runs all your tools and long work; you approve its updates and its backups are yours to keep.',
    'vercel-postgres': 'No server to update, and previews and rollback are built in; background work must finish within the function time limit.',
}
QUESTIONS = {
    'cloud': 'Does your company or a client require this tool to run inside a cloud account you already use, such as Microsoft Azure, AWS or Google Cloud?',
    'care': "Would you rather have nothing to look after, or one rented server that can run several tools and that you look after with the kit's help?",
    'long_work': 'Will the tool do long work in the background, such as processing a batch of documents or a nightly sync that runs for more than a few minutes?',
}


def checked(kind, value):
    # Reuse exactly the contract reader, including secret and reference protections.
    with tempfile.TemporaryDirectory(prefix='host-fit-validate-') as folder:
        path = Path(folder) / 'record.json'
        path.write_text(json.dumps(value))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = rv.validate(kind, path)
    if status:
        raise ValueError(output.getvalue().strip())
    return value


def read(kind, path):
    return checked(kind, rv.read_json(path))


def recovery_gaps(handover):
    return [{'field': entry['service'] + '.recovery',
             'reason': 'Backups and restore belong to ' + ('Supabase' if entry['service'] == 'supabase' else entry['service']) + '.',
             'status': 'open'}
            for entry in handover.get('outside_services', []) if entry.get('recovery') == 'service' and 'database' in entry.get('provides', [])]


class RecoveryReviewMismatch(ValueError):
    """A fixed diagnostic for an acceptance that needs another review."""


def recovery_review(handover, field):
    if field not in {gap['field'] for gap in recovery_gaps(handover)}:
        return None
    digest = hashlib.sha256(json.dumps(handover, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()
    return dict(tool=handover['tool']['name'], service=field.removesuffix('.recovery'), handover_sha256=digest)


def recovery_review_path(record_path):
    return record_path.with_name(record_path.name + '.recovery-review.json')


def read_recovery_reviews(record_path):
    path = recovery_review_path(record_path)
    return read('recovery-review', path) if path.exists() else None


def bind_recovery(value, field, handover, reviews=None):
    gap = next(g for g in value['gaps'] if g['field'] == field)
    binding = dict(field=field, reason=gap['reason'], acceptance=dict(gap['acceptance']),
                   review=recovery_review(handover, field))
    result = dict(schema_version='1.0', place=value['place'],
                  bindings=[b for b in (reviews or {}).get('bindings', []) if b['field'] != field] + [binding])
    return checked('recovery-review', result)


def save_recovery_reviews(record_path, reviews):
    if reviews is not None:
        checked('recovery-review', reviews)
        with recovery_review_path(record_path).open('x') as out:
            out.write(json.dumps(reviews, indent=2) + '\n')


def record_for_write(value, restore=None, *, handover=None, recovery_reviews=None):
    """Keep old records readable; gate addresses on restore evidence or a declared service gap."""
    checked('host-record', value)
    if recovery_reviews is not None:
        checked('recovery-review', recovery_reviews)
    if value.get('address') or value.get('health_address'):
        if handover is not None:
            checked('handover', handover)
            if handover['tool']['name'] != value['tool']:
                raise ValueError('The handover names another tool.')
            gaps = recovery_gaps(handover)
            if gaps:
                for expected in gaps:
                    matches = [gap for gap in value['gaps'] if gap['field'] == expected['field']
                               and gap['reason'] == expected['reason'] and gap['status'] == 'accepted']
                    if len(matches) != 1 or any(not matches[0]['acceptance'][key].strip() for key in ('words', 'by')):
                        raise ValueError('Accept the named outside-service recovery gap with words, name and date before recording an address.')
                    binding = dict(field=expected['field'], reason=expected['reason'],
                                   acceptance=matches[0]['acceptance'], review=recovery_review(handover, expected['field']))
                    if (recovery_reviews is None or recovery_reviews['place'] != value['place']
                            or [b for b in recovery_reviews['bindings'] if b['field'] == expected['field']] != [binding]):
                        raise RecoveryReviewMismatch('The recovery acceptance does not match this tool, service and handover. Review the current handover and record a fresh acceptance.')
                return value
        drill = value.get('last_restore_drill')
        if not (isinstance(drill, dict) and drill.get('result') == 'passed'
                and isinstance(restore, dict) and restore.get('result') == 'passed'
                and restore.get('tool') == value['tool'] and restore.get('place') == value['place']
                and restore.get('at') == drill['at']
                and restore.get('scope') in ('local-backup-export', 'hosted-backup-selected-row-and-file')):
            raise ValueError('A live address requires a passed restore drill for this tool and place.')
    return value


def handover(path, questions_only=False):
    value = rv.read_json(path)
    candidate = value
    # The published contract requires a duration when jobs is present. The
    # interview can fill that knowledge gap without declaring the record valid.
    if questions_only and isinstance(value, dict) and isinstance(value.get('jobs'), dict):
        if value['jobs'].get('longest_job_seconds') is None:
            candidate = dict(value)
            candidate['jobs'] = dict(value['jobs'], longest_job_seconds=1)
    checked('handover', candidate)
    return value


def need_values(value, path=()):
    if path in (('schema_version',), ('tool', 'name'), ('tool', 'owner'), ('tool', 'successor')):
        return
    if path == ('processes', 'worker') and value is None:
        return
    if isinstance(value, dict) and value:
        for key, child in value.items():
            yield from need_values(child, path + (key,))
    elif isinstance(value, list) and value:
        if len({'number' if json_number(child) else type(child).__name__ for child in value}) > 1:
            yield path, value
        for index, child in enumerate(value):
            yield from need_values(child, path + (index,))
    else:
        yield path, value


def capability_path(path):
    return '.'.join('*' if isinstance(p, int) else p.replace('\\', '\\\\').replace('.', '\\.').replace('*', '\\*') for p in path)


def need_path(path):
    parts = []
    for part in path:
        if isinstance(part, int):
            parts.append(f'[{part}]')
        else:
            safe = rv.field_path((part,))
            parts.append('[' + json.dumps(safe) + ']' if '.' in safe or safe == '*' else ('.' if parts else '') + safe)
    return ''.join(parts)


def lookup(value, path):
    if not path:
        return [value]
    key, *rest = path
    if key == '*':
        if not isinstance(value, list) or not value:
            return [None]
        return [item for child in value for item in lookup(child, rest)]
    if not isinstance(value, dict) or key not in value:
        return [None]
    return lookup(value[key], rest)


def json_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def json_equal(actual, expected):
    if json_number(actual) and json_number(expected):
        return actual == expected
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(json_equal(a, e) for a, e in zip(actual, expected))
    return type(actual) is type(expected) and actual == expected


def condition_result(condition, h):
    results = [compare_condition(condition, actual) for actual in lookup(h, condition['field'].split('.'))]
    if 'not satisfied' in results:
        return 'not satisfied'
    return 'unknown' if 'unknown' in results else 'satisfied'


def compare_condition(condition, actual):
    if actual is None:
        return 'unknown'
    expected, op = condition['value'], condition['operator']
    if op == 'eq':
        result = json_equal(actual, expected)
    elif op == 'in':
        result = isinstance(expected, list) and any(json_equal(actual, item) for item in expected)
    elif isinstance(actual, (int, float)) and not isinstance(actual, bool) and isinstance(expected, (int, float)) and not isinstance(expected, bool):
        result = actual <= expected if op == 'lte' else actual >= expected
    else:
        return 'unknown'
    return 'satisfied' if result else 'not satisfied'


def fit(h, recipe):
    caps = read('capabilities', recipe / 'capabilities.json') if recipe is not None else {}
    rows = []
    for path, value in need_values(h):
        field = capability_path(path)
        selectors = caps.get(field, {})
        # Scalar arrays declared as a whole still apply to each scalar item.
        if isinstance(path[-1], int) and not isinstance(value, (dict, list)):
            selectors = caps.get(field, caps.get(capability_path(path[:-1]), {}))
        selector = str(value).lower() if isinstance(value, bool) else str(value)
        entry = selectors.get(selector, selectors.get('*', {}))
        status = entry.get('status', 'unknown')
        detail = ''
        if status == 'cannot':
            detail = entry['reason']
        elif status == 'met-if':
            c = entry['condition']
            detail = f"{c['field']} {c['operator']} {json.dumps(c['value'])}; {condition_result(c, h)}"
        line = need_path(path) + ': ' + ('met if' if status == 'met-if' else status)
        if detail:
            line += ' - ' + detail
        rows.append({'field': field, 'status': status, 'line': line})
    return rows


PROOF_AREAS = ('Provision', 'Deploy', 'Company sign-in', 'Files', 'Jobs',
               'Backup and restore', 'Previews', 'Rollback')


def proof_errors(recipe):
    # The maintained format is ../proof-format.md. Never echo proof contents.
    try:
        lines = (recipe / 'PROVEN.md').read_text().splitlines()
    except (OSError, UnicodeError):
        return ['PROVEN.md is missing or unreadable']
    runs = [line for line in lines if line.startswith('Real run:')]
    version = r'[A-Za-z][A-Za-z0-9_.-]*=v?[0-9][A-Za-z0-9_.+-]*'
    pattern = r'Real run: ([0-9]{4}-[0-9]{2}-[0-9]{2}); versions: ' + version + r'(?:, ' + version + r')*'
    match = re.fullmatch(pattern, runs[0]) if len(runs) == 1 else None
    errors = []
    try:
        if match is None:
            raise ValueError
        date.fromisoformat(match[1])
    except ValueError:
        errors.append('Real run: needs one valid date and named versions')
    scopes = [line for line in lines if line.startswith('Sign-in scope:')]
    areas = PROOF_AREAS
    if scopes:
        if scopes != ['Sign-in scope: invited-email; experimental: google-workspace, microsoft-entra']:
            errors.append('Sign-in scope: needs the supported invited-email scope and experimental directories')
        areas = tuple('Sign-in and access' if area == 'Company sign-in' else area for area in areas)
        checks = [line for line in lines if line.startswith('Access checks:')]
        if checks != ['Access checks: invited-viewer=passed, signed-out=refused, outsider=refused']:
            errors.append('Access checks: needs invited viewer access and signed-out and outsider refusal')
        if any(line.startswith('Company sign-in:') for line in lines):
            errors.append('Company sign-in: cannot be claimed by an invited-email proof')
    elif any(line.startswith(('Sign-in and access:', 'Access checks:')) for line in lines):
        errors.append('Sign-in scope: required for invited-email access evidence')
    for area in areas:
        outcomes = [line for line in lines if line.startswith(area + ':')]
        if len(outcomes) != 1 or not re.fullmatch(re.escape(area) + r': passed - \S[^\r\n]*', outcomes[0]):
            errors.append(area + ': needs one passed outcome with details')
        if any('No real run yet' in line for line in outcomes):
            errors.append(area + ': no real run recorded')
    return errors


def menu(recipes=RECIPES, explain=False):
    proven = []
    for recipe in sorted(recipes.iterdir()):
        if not recipe.is_dir():
            continue
        errors = proof_errors(recipe)
        if errors:
            if explain and (recipe / 'PROVEN.md').exists():
                print(recipe.name + ': not yet proven; ' + '; '.join(errors), file=sys.stderr)
        else:
            proven.append(recipe.name)
    return proven


def answers_for(place, answers):
    combined = dict((place or {}).get('choice', {}).get('answers', {}))
    combined.update(answers)
    schema = rv.read_json(RESOURCES / 'contracts/place-record.schema.json')['properties']['choice']['properties']['answers']
    validator, formats = rv.dependencies()
    if list(validator(schema, format_checker=formats).iter_errors(combined)):
        raise ValueError('answers: choose the supported cloud, care and long_work options')
    return combined


def questions(h, place=None, answers=None):
    a = answers_for(place, answers or {})
    needed = [q for q in QUESTIONS if q not in a]
    if json_number(h.get('jobs', {}).get('longest_job_seconds')):
        needed = [q for q in needed if q != 'long_work']
    return [{'id': q, 'question': QUESTIONS[q]} for q in needed]


def existing_host(place):
    if not place:
        return None
    if 'place' not in place and 'choice' in place:
        return place['choice']['host']
    provider = place.get('place', {}).get('provider', '').lower()
    return {'hetzner': 'coolify-hetzner', 'coolify': 'coolify-hetzner', 'vercel': 'vercel-postgres', 'azure': 'azure', 'microsoft azure': 'azure'}.get(provider, 'existing')


def suggest(h, a, place=None):
    a = answers_for(place, a)
    missing = questions(h, place, a)
    if missing:
        raise ValueError('answers: still needed: ' + ', '.join(q['id'] for q in missing))
    duration = h.get('jobs', {}).get('longest_job_seconds')
    long_work = duration > 300 if json_number(duration) else a['long_work']
    cloud = a['cloud']
    host = 'azure' if cloud == 'azure' else ('coolify-hetzner' if a['care'] == 'server' else ('azure' if long_work else 'vercel-postgres'))
    alternatives = ['coolify-hetzner'] if host == 'azure' and cloud != 'azure' else []
    previous = existing_host(place)
    lines = []
    if previous:
        if host != previous:
            alternatives.insert(0, host)
        host = previous
        lines.append('Suggested first because this organisation already has a recorded place.' if 'place' in place else 'Suggested first because this organisation already has a recorded host choice.')
        if 'place' in place and 'choice' in place:
            lines.append('Saved host preference: ' + place['choice']['host'] + '.')
    proven_hosts = menu()
    wish = cloud if cloud in ('aws', 'google-cloud') else None
    # A nearest proven option is preferred for an unsupported cloud wish.
    if wish and not previous and proven_hosts and host not in proven_hosts:
        host = next((x for x in [host] + alternatives + list(HOSTS) if x in proven_hosts), host)
    if host in proven_hosts and any(line.startswith('Sign-in scope:') for line in (RECIPES / host / 'PROVEN.md').read_text().splitlines()):
        lines.append('This recipe is proven for invited-email access. Google Workspace and Microsoft Entra remain experimental and unverified.')
    key = 'azure-required' if host == 'azure' and cloud == 'azure' else host
    trade_off = TRADE[key]
    if wish:
        lines.append(trade_off)
        trade_off = 'The kit will say plainly that nothing is guaranteed on an unproven host.'
    if cloud == 'not-sure':
        lines.append('Ask whoever looks after your Microsoft or Google accounts; until then I will treat it as no requirement.')
    if host == 'coolify-hetzner' and h['residency'] == 'uk':
        alternatives.append('azure')
        lines.append('This host has no UK location; your data would be in Germany or Finland.')
    return {'host': host, 'proven': host in proven_hosts, 'proof': 'proven' if host in proven_hosts else 'not yet proven', 'trade_off': trade_off, 'lines': lines, 'alternatives': [{'host': x, 'proof': 'proven' if x in proven_hosts else 'not yet proven'} for x in dict.fromkeys(alternatives) if x != host], 'wish': wish}


def warnings(h, host, place):
    old = (place or {}).get('choice', {})
    accepted = {a['field'] for a in old.get('accepted_shortfalls', [])} if old.get('host') == host else set()
    return [row['line'] for row in fit(h, RECIPES / host if host != 'existing' else None) if row['status'] == 'cannot' and row['field'] not in accepted]


def record(h, a, place, host, acceptances, output):
    suggestion = suggest(h, a, place)
    old = (place or {}).get('choice', {})
    accepted = list(old.get('accepted_shortfalls', [])) if old.get('host') == host else []
    for acceptance in acceptances:
        accepted = [x for x in accepted if x['field'] != acceptance['field']]
        accepted.append(acceptance)
    choice = {'host': host, 'proven': host in menu(), 'answers': answers_for(place, a), 'accepted_shortfalls': accepted}
    if suggestion['wish']:
        choice['wish'] = suggestion['wish']
    result = dict(place or {'schema_version': '1.0'}, choice=choice)
    checked('place-record', result)
    # Validation happens before any file is changed. Only the supplied local record changes.
    output.write_text(json.dumps(result, indent=2) + '\n')
    return {'recorded': True, 'host': host, 'proven': choice['proven']}


SECTION = {'image':'Going live','processes':'Going live','health':'Health',
           'config':'Secrets','postgres':'Going live','files':'Files','email':'Email',
           'jobs':'Jobs','sign_in':'Sign-in','ai':'Access','access':'Access',
           'residency':'Residency','data_risk':'Backup','recovery':'Restore',
           'limits':'Going live','previews':'Preview'}


def check_recipes(recipes=RECIPES):
    for recipe in sorted(recipes.iterdir()):
        if not recipe.is_dir():
            continue
        caps = read('capabilities', recipe / 'capabilities.json')
        text = (recipe / 'recipe.md').read_text()
        sections = re.split(r'^## ', text, flags=re.M)[1:]
        declared = []
        for section in sections:
            match = re.search(r'^Capabilities: (.+)$', section, re.M)
            if not match:
                raise ValueError('recipe section has no capability entry')
            fields = re.findall(r'`([^`]+)`', match[1])
            if not fields or any(f not in caps for f in fields):
                raise ValueError('recipe section has no capability entry')
            if any(SECTION.get(f.split('.')[0]) != section.splitlines()[0].strip() for f in fields):
                raise ValueError('capability belongs to a different recipe section')
            declared.extend(fields)
        if set(declared) != set(caps) or len(declared) != len(set(declared)):
            raise ValueError('capability entry has no unique recipe section')
    return {'checked': True}


def fit_report(handover_record, include_existing):
    recipes = HOSTS + (('existing',) if include_existing else ())
    lines = []
    for name in recipes:
        recipe = RECIPES / name if name in HOSTS else None
        lines += [name, *[row['line'] for row in fit(handover_record, recipe)], '']
    data = ('\n'.join(lines) + '\n').encode()
    directory = Path('hosting')
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError('Use the hosting folder in the current project.')
    path = directory / ('host-fit-' + hashlib.sha256(data).hexdigest()[:16] + '.txt')
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        staging = Path(scratch) / 'report'
        with open(staging, 'xb') as out:
            os.chmod(staging, 0o600)
            out.write(data)
        try:
            os.link(staging, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.stat().st_size != len(data) or path.read_bytes() != data:
                raise ValueError('A different file already occupies the report path. Inspect it before continuing.')
    return str(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['fit', 'fit-report', 'questions', 'suggest', 'menu', 'check-recipes', 'warnings', 'record'])
    parser.add_argument('--handover', type=Path)
    parser.add_argument('--recipe', choices=CHOICES)
    parser.add_argument('--place', type=Path, default='hosting/place-record.json')
    parser.add_argument('--answers', type=Path)
    parser.add_argument('--acceptances', type=Path)
    parser.add_argument('--output', type=Path, default='hosting/place-record.json')
    args = parser.parse_args()
    try:
        if args.action == 'menu':
            result = menu(explain=True)
        elif args.action == 'check-recipes':
            result = check_recipes()
        else:
            if not args.handover:
                raise ValueError('handover: supply --handover')
            h = handover(args.handover, args.action in ('questions', 'suggest', 'record'))
            explicit_place = any(arg == '--place' or arg.startswith('--place=') for arg in sys.argv[1:])
            place = read('place-record', args.place) if args.place.exists() or explicit_place else None
            a = rv.read_json(args.answers) if args.answers else {}
            if not isinstance(a, dict):
                raise ValueError('answers: expected an object')
            if args.action in ('fit', 'warnings', 'record') and not args.recipe:
                raise ValueError('recipe: supply --recipe')
            if args.action == 'fit-report':
                include_existing = existing_host(place) == 'existing' or a.get('cloud') in ('aws', 'google-cloud')
                print(fit_report(h, include_existing))
                return 0
            if args.action == 'fit':
                print('\n'.join(row['line'] for row in fit(h, RECIPES / args.recipe if args.recipe != 'existing' else None)))
                return 0
            if args.action == 'questions':
                result = questions(h, place, a)
            elif args.action == 'suggest':
                result = suggest(h, a, place)
            elif args.action == 'warnings':
                result = warnings(h, args.recipe, place)
            elif args.action == 'record':
                if args.output.exists() and (not args.place or args.output.resolve() != args.place.resolve()):
                    raise ValueError('output: read the existing record with --place before updating it')
                accepted = rv.read_json(args.acceptances) if args.acceptances else []
                if not isinstance(accepted, list):
                    raise ValueError('accepted_shortfalls: expected an array')
                # Validate before inspecting arbitrary acceptance fields.
                checked('place-record', {'schema_version':'1.0', 'choice':{'host':args.recipe, 'proven':False, 'answers':a, 'accepted_shortfalls':accepted}})
                result = record(h, a, place, args.recipe, accepted, args.output)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        # OSError can include user-controlled paths, so withhold its details.
        print(str(exc) if isinstance(exc, ValueError) else 'file: could not read or write the local file', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
