"""Answer a prepared Build Kit health request with a fresh, read-only observation."""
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


def answer(project, exchange):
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

    if not accepts('request', request) or request['action'] != 'health' or request['handover'] != 'hosting/handover.json':
        raise ValueError('The exchange requires a health request for the project handover.')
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
        if record is None:
            code, summary, running = 2, 'could not check: unable to validate the host record', None
        else:
            if record['tool'] != request['tool']:
                raise ValueError('The host record names a different tool from the request.')
            code, summary, running = observe(record, expected)
        checked = time.time_ns() // 1_000_000
        if not 0 <= checked - created <= WINDOW_MS:
            raise ValueError('The invocation expired. Prepare a new check.')
        status = ('passed', 'failed', 'could-not-check')[code]
        result = dict(action='health', status=status, evidence=exchange + '/evidence.json', running_commit=running)
        if not accepts('response', result):
            raise ValueError('The observed result does not match the published contract.')
        evidence = dict(id=folder.name, tool=request['tool'], request_sha256=request_hash,
                        expected_commit=expected, host_record_sha256=record_hash, checked_ms=checked, status=status,
                        running_commit=running, summary=summary)
        publish(folder / 'evidence.json', evidence)
        publish(folder / 'response.json', result)
        return code, summary
    finally:
        os.close(lock)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=Path('.'))
    parser.add_argument('--exchange', required=True)
    args = parser.parse_args()
    try:
        code, summary = answer(args.project, args.exchange)
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError):
        print('Could not answer this health invocation. Check its target, age and inputs, then prepare a new check.', file=sys.stderr)
        sys.exit(2)
    print(summary)
    sys.exit(code)
