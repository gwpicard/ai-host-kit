"""Read a tool's recorded HTTPS health route and report its accepted recovery gaps."""
import argparse
import http.client
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'host-fit' / 'scripts'))
import host_fit

MAX_BYTES = 16384
COMMIT = re.compile(r'[0-9a-f]{40}')


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate field')
        result[key] = value
    return result


def inspect_observation(status, body, expected, *, worker_required=True):
    if status not in (200, 503):
        return 2, f'could not check: health endpoint returned HTTP {status}', None
    try:
        data = json.loads(body, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return 2, 'could not check: unreadable health reply', None
    if not isinstance(data, dict):
        return 2, 'could not check: unreadable health reply', None
    database = data.get('database')
    worker = data.get('jobs')
    commit = data.get('commit')
    database = database if database in ('ok', 'unavailable') else 'unknown'
    worker = worker if worker in ('ok', 'stale') else 'unknown'
    if not worker_required and 'jobs' not in data:
        worker = 'not-requested'
    commit = commit if isinstance(commit, str) and COMMIT.fullmatch(commit) else 'unknown'
    observed_commit = commit if commit != 'unknown' else None
    details = f'database {database}, worker heartbeat {worker}, commit {commit}'
    if status == 503 or data.get('status') == 'unhealthy' or database == 'unavailable' or worker == 'stale':
        return 1, 'failed: ' + details, observed_commit
    if data.get('status') != 'ok' or 'unknown' in (database, worker, commit):
        return 2, 'could not check: ' + details, observed_commit
    if expected and expected != commit:
        return 1, 'failed: observed commit differs from expected commit; ' + details, observed_commit
    return 0, 'passed: ' + details, observed_commit


def inspect(status, body, expected):
    return inspect_observation(status, body, expected)[:2]


def recovery_summary(record):
    return "; ".join(gap["reason"] + " Accepted by " + gap["acceptance"]["by"]
                     + " at " + gap["acceptance"]["at"] + ": " + gap["acceptance"]["words"]
                     for gap in record["gaps"]
                     if gap["status"] == "accepted" and gap["field"].endswith(".recovery"))


def observe_health(record, expected=None, *, worker_required=True):
    """Read an already validated record. Return only reportable values."""
    if expected is not None and not COMMIT.fullmatch(expected):
        return 2, 'could not check: expected commit must be a full Git SHA', None
    if not record.get('health_address'):
        return 2, 'could not check: no health address recorded', None
    try:
        url = urlsplit(record['health_address'])
        connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=5)
        try:
            connection.request('GET', url.path or '/', headers={'Accept': 'application/json'})
            response = connection.getresponse()
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                return 2, 'could not check: oversized health reply', None
            return inspect_observation(response.status, body, expected, worker_required=worker_required)
        finally:
            connection.close()
    except (OSError, ValueError, http.client.HTTPException):
        return 2, 'could not check: health endpoint unreachable or TLS check failed', None


def observe(record, expected=None, *, worker_required=True):
    code, message, commit = observe_health(record, expected, worker_required=worker_required)
    gaps = recovery_summary(record)
    return code, message + ("; accepted gap: " + gaps if gaps else ""), commit


def check(record_path, expected=None, handover_path=None):
    try:
        record = host_fit.read('host-record', record_path)
    except (ValueError, OSError, RecursionError):
        return 2, 'could not check: unable to validate the host record'
    worker_required = True
    if handover_path is not None:
        handover = host_fit.handover(handover_path)
        if handover['tool']['name'] != record['tool']:
            return 2, 'could not check: the handover names another tool'
        worker_required = 'worker' in handover['health']['checks']
    return observe(record, expected, worker_required=worker_required)[:2]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record', type=Path, default=Path('hosting/host-record.json'))
    parser.add_argument('--expect-commit')
    parser.add_argument('--handover', type=Path)
    args = parser.parse_args()
    code, message = check(args.record, args.expect_commit, args.handover)
    print(message)
    sys.exit(code)
