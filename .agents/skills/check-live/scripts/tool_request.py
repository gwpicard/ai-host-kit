"""Answer a prepared, read-only Build Kit request for a tool."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

sys.dont_write_bytecode = True
from tool_health import COMMIT, host_fit, observe, unique

PREFIX = '.agents/tmp/host-requests/'
UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}'
WINDOW_MS = 300_000


def publish(path, value):
    # The reader observes the response only after its complete evidence is available.
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            json.dump(value, out, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def answer(project, exchange, *, action='health', place=None, deployment=None, operation=None):
    root = project.resolve(strict=True)
    if not re.fullmatch(re.escape(PREFIX) + UUID, exchange):
        raise ValueError('Select the project-relative exchange prepared for this check.')
    folder = root / exchange
    if folder.resolve(strict=True) != folder:
        raise ValueError('Select an exchange within this project without symbolic links.')
    paths = [folder / 'invocation.json', folder / 'request.json']
    if any(p.resolve(strict=True) != p or not p.is_file() for p in paths):
        raise ValueError('The exchange input is missing or redirected.')
    invocation = host_fit.rv.read_json(paths[0])
    request_bytes = paths[1].read_bytes()
    request = json.loads(request_bytes, object_pairs_hook=unique)
    request_hash = hashlib.sha256(request_bytes).hexdigest()
    expected = invocation.get('expected_commit')
    created = invocation.get('created_ms')
    now = time.time_ns() // 1_000_000
    if (invocation.get('id') != folder.name or invocation.get('request_sha256') != request_hash
            or type(created) is not int or not 0 <= now - created <= WINDOW_MS
            or (expected is not None and not (isinstance(expected, str) and COMMIT.fullmatch(expected)))):
        raise ValueError('The invocation is stale or no longer matches the original request.')

    loaded = host_fit.rv.dependencies()
    if loaded is None:
        raise ValueError('The contract reader is unavailable.')
    validator, formats = loaded
    schema = host_fit.rv.read_json(host_fit.RESOURCES / host_fit.rv.SCHEMAS['handover'])
    def accepts(kind, value):
        definition = {'$schema': schema['$schema'], '$defs': schema['$defs'], '$ref': '#/$defs/' + kind}
        return validator(definition, format_checker=formats).is_valid(value)

    if (not accepts('request', request) or request['action'] != action or action not in ('health', 'logs', 'preview', 'release')
            or request['handover'] != 'hosting/handover.json'):
        raise ValueError('Select the prepared request for this action and project handover.')
    handover_path = root / request['handover']
    record_path = root / 'hosting/host-record.json'
    if any(path.resolve() != path for path in (handover_path, record_path)):
        raise ValueError('The hosting records must belong to this project.')
    handover = host_fit.handover(handover_path)
    if handover['tool']['name'] != request['tool']:
        raise ValueError('The request names a different tool from the handover.')

    lock = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any(os.path.lexists(folder / name) for name in ('evidence.json', 'response.json')):
            raise ValueError('This invocation has been used. Prepare a new check.')
        try:
            record_bytes = record_path.read_bytes()
        except FileNotFoundError:
            record_bytes = None
        record_hash = hashlib.sha256(record_bytes).hexdigest() if record_bytes is not None else None
        if invocation['host_record_sha256'] != record_hash:
            raise ValueError('The host record has changed since this invocation was prepared.')
        record = None
        if record_bytes is not None:
            try:
                record = host_fit.checked('host-record', json.loads(record_bytes, object_pairs_hook=unique))
            except ValueError:
                pass
        if action in ('preview', 'release'):
            if expected != request['commit'] or (record is not None and record['tool'] != request['tool']):
                raise ValueError('The operation no longer matches the requested tool and commit.')
            if operation is None:
                raise ValueError('Select the Host Kit operation for this exchange.')
            result, details = operation(root, folder, request, handover, record)
            checked = time.time_ns() // 1_000_000
            if not 0 <= checked - created <= WINDOW_MS or not accepts('response', result):
                raise ValueError('The operation expired or returned an invalid response. Inspect and close its resources.')
            evidence = dict(id=folder.name, tool=request['tool'], request_sha256=request_hash,
                            expected_commit=expected, host_record_sha256=record_hash, checked_ms=checked,
                            status=result['status'], commit=request['commit'], migration=request['migration'],
                            rehearsal=result['rehearsal']['status'], **details)
            publish(folder / 'evidence.json', evidence)
            publish(folder / 'response.json', result)
            return {'passed':0, 'failed':1, 'could-not-check':2, 'held':3}[result['status']], result['status']
        log_report = None
        if record is None:
            code, summary, running = 2, 'could not check: unable to validate the host record', None
        else:
            if record['tool'] != request['tool']:
                raise ValueError('The host record names a different tool from the request.')
            if action == 'health':
                code, summary, running = observe(record, expected, worker_required='worker' in handover['health']['checks'])
            else:
                if expected is not None:
                    raise ValueError('A logs invocation has no expected running commit.')
                from tool_logs import observe_logs
                code, summary, log_report = observe_logs(record, request['minutes'], place, deployment)
                running = None
        checked = time.time_ns() // 1_000_000
        if not 0 <= checked - created <= WINDOW_MS:
            raise ValueError('The invocation expired. Prepare a new check.')
        status = ('passed', 'failed', 'could-not-check')[code]
        result = dict(action=action, status=status, evidence=exchange + '/evidence.json')
        if action == 'health':
            result['running_commit'] = running
        if not accepts('response', result):
            raise ValueError('The observed result does not match the published contract.')
        evidence = dict(id=folder.name, tool=request['tool'], request_sha256=request_hash,
                        expected_commit=expected, host_record_sha256=record_hash, checked_ms=checked, status=status,
                        summary=summary)
        if action == 'health':
            evidence['running_commit'] = running
        else:
            evidence.update(minutes=request['minutes'], logs=log_report)
        publish(folder / 'evidence.json', evidence)
        publish(folder / 'response.json', result)
        return code, summary
    finally:
        os.close(lock)


def main(action):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=Path('.'))
    parser.add_argument('--exchange', required=True)
    if action == 'logs':
        parser.add_argument('--place', type=Path, help='Recorded Coolify place.')
        parser.add_argument('--deployment', type=Path, help='Verified application deployment receipt.')
    args = parser.parse_args()
    try:
        code, summary = answer(args.project, args.exchange, action=action,
                               place=getattr(args, 'place', None) or args.project/'hosting/place-record.json',
                               deployment=getattr(args, 'deployment', None) or args.project/'hosting/deployment.json')
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError):
        print('Could not answer this invocation. Check its target, age and inputs, then prepare a new check.', file=sys.stderr)
        sys.exit(2)
    print(summary)
    sys.exit(code)
