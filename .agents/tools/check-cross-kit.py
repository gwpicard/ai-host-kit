"""Check both contract readers using data from the confirmed Build Kit commit."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import record_validation as records

ROOT = records.ROOT
spec = importlib.util.spec_from_file_location('handover_vendor', ROOT / '.agents/tools/check-handover-vendor.py')
vendor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vendor)


def check_status(command, expected, *, input_text=None, label):
    try:
        result = subprocess.run(command, input=input_text, text=True, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise vendor.CouldNotCheck('a contract reader could not start or timed out') from exc
    if result.returncode == 2:
        raise vendor.CouldNotCheck('a contract reader could not validate the input')
    if expected != result.returncode:
        raise ValueError(f'{label} expected reader exit {expected}, got {result.returncode}')


def check_pairs(path, loaded):
    validator, formats = loaded
    schema = records.read_json(ROOT / records.SCHEMAS['handover'])
    def definition(name):
        return validator({'$schema': schema['$schema'], '$defs': schema['$defs'],
                          '$ref': '#/$defs/' + name}, format_checker=formats)
    request_schema, result_schema = definition('request'), definition('response')
    cases = records.read_json(path)
    actions, invalid = set(), 0
    for case in cases:
        request, response = case['request'], case['response'] if 'response' in case else case['result']
        fields = ['action']
        if request.get('action') in ('preview', 'release'):
            fields.extend(['commit', 'migration'])
        usable = (request_schema.is_valid(request) and result_schema.is_valid(response)
                  and all(request.get(k, False) == response.get(k, False) for k in fields))
        if usable is not case['valid']:
            raise ValueError('Build Kit and Host Kit disagree on a request/result fixture')
        if usable:
            actions.add(request['action'])
        else:
            invalid += 1
    if actions != {'preview', 'logs', 'health', 'release'} or not invalid:
        raise ValueError('Build Kit fixtures must cover each action and refusal cases')
    return len(cases)


def compare(tree, work, loaded):
    template = tree / 'templates/nextjs-postgres'
    handover = template / 'hosting/handover.json'
    handover_reader = [sys.executable, ROOT / '.agents/tools/record_validation.py', 'handover']
    check_status([*handover_reader, handover], 0, label='Build template handover')
    damaged = records.read_json(handover)
    del damaged['processes']
    broken = work / 'missing-processes.json'
    broken.write_text(json.dumps(damaged))
    check_status([*handover_reader, broken], 1, label='handover missing processes')

    fixtures = ROOT / '.agents/tests/fixtures/contracts/host-record'
    invalid = sorted(fixtures.glob('invalid-*.json'))
    if not invalid:
        raise ValueError('no invalid Host Kit records available')
    tool = records.read_json(fixtures / 'valid.json')['tool']
    reader = ['node', tree / '.agents/skills/merge/scripts/host-record.cjs',
              'check', work, '--stdin', '--tool', tool]
    for path in [fixtures / 'valid.json', fixtures / 'found.json', fixtures / 'outside-service.json', *invalid]:
        check_status(reader, int(path in invalid), input_text=path.read_text(), label=path.name)
    pairs = check_pairs(template / 'tests/fixtures/request-results.json', loaded)
    print(f'passed: Build handover and its planted fault; 3 valid and {len(invalid)} invalid Host records; {pairs} Build request/result pairs')


def main():
    loaded = records.dependencies()
    if loaded is None:
        print('could-not-run: install the pinned contract check dependencies')
        return 2
    try:
        pin = vendor.saved_pin()
        with vendor.confirmed_tree(pin) as (tree, commit, schema), tempfile.TemporaryDirectory() as work:
            if vendor.VENDORED.read_bytes() != schema:
                raise ValueError('the vendored handover differs from the upstream bytes')
            # Only materialise the three inputs needed from the verified commit.
            vendor.git(tree, 'checkout', commit, '--', 'templates/nextjs-postgres/hosting/handover.json',
                       'templates/nextjs-postgres/tests/fixtures/request-results.json', '.agents/skills/merge')
            print(f"Checked Build Kit {pin['ref']} at {commit}", flush=True)
            compare(tree, Path(work), loaded)
    except vendor.CouldNotCheck as exc:
        print(f'could-not-run: {exc}')
        return 2
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f'failed: {exc}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
