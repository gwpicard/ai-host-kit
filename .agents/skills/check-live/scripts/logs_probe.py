"""Read bounded Docker output on the application server and publish only fixed event names."""
from datetime import datetime, timezone
import json
import os
import re
import select
import subprocess
import sys
import time

# These are the structured events emitted by the portable starter. Free text,
# unknown event names, identifiers and all remaining fields stay on the host.
EVENTS = frozenset(('mail.sent', 'mail.failed', 'migration.applied', 'migration.failed',
                    'jobs.queue_error', 'jobs.worker_started', 'jobs.worker_stopped_with_error',
                    'jobs.attempt_failed', 'database.connection_lost'))
ROLES = ('web', 'worker')
TAIL = 32
MAX_BYTES = 256 * 1024
TIMESTAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z')


class Unavailable(Exception):
    pass


class WrongTarget(Exception):
    pass


def bounded(args, limit, timeout, *, input_file=None, env=None, merge_errors=False):
    errors = subprocess.STDOUT if merge_errors else subprocess.DEVNULL
    with subprocess.Popen(args, stdin=input_file or subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=errors, env=env) as process:
        try:
            end = time.monotonic() + timeout
            data = bytearray()
            while len(data) <= limit:
                if not select.select([process.stdout], [], [], max(0, end - time.monotonic()))[0]:
                    raise Unavailable()
                part = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(data)))
                if not part:
                    if process.wait(timeout=max(0, end - time.monotonic())):
                        raise Unavailable()
                    return bytes(data)
                data.extend(part)
            raise Unavailable()
        finally:
            if process.poll() is None:
                process.kill()


def unique(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError()
        row[key] = value
    return row


def recognised_entries(role, raw, since, until):
    lines = raw.splitlines()
    result = {'role': role, 'truncated': len(lines) > TAIL, 'withheld': 0, 'entries': []}
    for line in lines[-TAIL:]:
        stamp, separator, message = line.partition(b' ')
        try:
            when = stamp.decode('ascii')
            if not separator or not TIMESTAMP.fullmatch(when):
                raise ValueError()
            instant = datetime.fromisoformat(when[:19]).replace(tzinfo=timezone.utc).timestamp()
            if not since <= instant < until:
                raise ValueError()
            row = json.loads(message, object_pairs_hook=unique)
            event = row.get('event') if isinstance(row, dict) else None
            if type(event) is not str or event not in EVENTS:
                raise ValueError()
        except (ValueError, RecursionError):
            result['withheld'] += 1
        else:
            result['entries'].append({'at': when, 'event': event})
    return result


def collect(server, service, image, minutes):
    identity = bounded(['curl', '--noproxy', '*', '-fsS', '--max-time', '3',
                        'http://169.254.169.254/hetzner/v1/metadata/instance-id'], 64, 5)
    if identity.strip() != server.encode():
        raise WrongTarget()
    result = []
    until = int(time.time()) + 1
    since = until - 1 - minutes * 60
    for role in ROLES:
        observed = bounded(['docker', 'inspect', '--type', 'container', '--format', '{{.Id}} {{.Image}}',
                            role + '-' + service], 180, 5).decode('ascii').strip().split()
        if len(observed) != 2 or not re.fullmatch('[0-9a-f]{64}', observed[0]) or observed[1] != image:
            raise WrongTarget()
        data = bounded(['docker', 'logs', '--timestamps', '--since', str(since), '--until', str(until),
                        '--tail', str(TAIL + 1), observed[0]], MAX_BYTES, 7, merge_errors=True)
        result.append(recognised_entries(role, data, since, until))
    return result


if __name__ == '__main__':
    try:
        server, service, image, minutes = sys.argv[1:]
        if not (re.fullmatch(r'[1-9][0-9]*', server) and re.fullmatch('[a-z0-9-]{1,64}', service)
                and re.fullmatch('sha256:[a-f0-9]{64}', image) and 1 <= int(minutes) <= 1440):
            raise Unavailable()
        output = {'status': 'passed', 'logs': collect(server, service, image, int(minutes))}
    except WrongTarget:
        output = {'status': 'failed'}
    except (Unavailable, ValueError, OSError, subprocess.SubprocessError, OverflowError):
        output = {'status': 'could-not-check'}
    print(json.dumps(output, separators=(',', ':')))
