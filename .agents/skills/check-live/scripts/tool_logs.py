"""Read a verified Coolify deployment's web and worker events over the tailnet."""
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

from tool_health import host_fit, unique
import logs_probe as probe

sys.path.insert(0, str(host_fit.RECIPES / 'coolify-hetzner/scripts'))
from node import tailscale_env
from place import tailnet_address


def checked_report(rows):
    if not isinstance(rows, list) or len(rows) != len(probe.ROLES):
        raise ValueError()
    for role, row in zip(probe.ROLES, rows):
        if (not isinstance(row, dict) or set(row) != {'role', 'truncated', 'withheld', 'entries'}
                or row['role'] != role or type(row['truncated']) is not bool
                or type(row['withheld']) is not int or row['withheld'] < 0
                or not isinstance(row['entries'], list) or len(row['entries']) + row['withheld'] > probe.TAIL):
            raise ValueError()
        for item in row['entries']:
            if (not isinstance(item, dict) or set(item) != {'at', 'event'} or item['event'] not in probe.EVENTS
                    or not isinstance(item['at'], str) or not probe.TIMESTAMP.fullmatch(item['at'])):
                raise ValueError()
    return rows


def observe_logs(record, minutes, place_path, deployment_path):
    unavailable = (2, 'could not check: the declared log source or its bounded read is unavailable', None)
    wrong = (1, 'failed: deployment or container identity differs from the recorded tool', None)
    if record.get('recipe') != 'coolify-hetzner' or place_path is None or deployment_path is None:
        return unavailable
    try:
        place = host_fit.read('place-record', place_path)
        deployment = host_fit.rv.read_json(deployment_path)
        if (place.get('phase') != 'place' or not place.get('infrastructure')
                or deployment.get('state') != 'verified'):
            return unavailable
        if (host_fit.existing_host(place) != 'coolify-hetzner' or record['place'] != place['place']['name']
                or deployment['place'] != record['place'] or deployment['service'] != record['tool']
                or deployment['origin'] != record['address']):
            return wrong
        uuid, image = deployment['uuid'], deployment['image_id']
        server = str(place['infrastructure']['server_id'])
        if not (re.fullmatch(r'[1-9][0-9]*', server) and re.fullmatch('[a-z0-9-]{1,64}', uuid)
                and re.fullmatch('sha256:[0-9a-f]{64}', image) and type(minutes) is int and 1 <= minutes <= 1440):
            return unavailable
        address = tailnet_address(place['infrastructure']['tailnet_ipv4'])
        command = shlex.join(['python3', '-I', '-', server, uuid, image, str(minutes)])
        with Path(probe.__file__).open('rb') as program:
            data = probe.bounded(['tailscale', 'ssh', 'root@' + address, command], 16384, 40,
                                 input_file=program, env=tailscale_env())
        result = json.loads(data, object_pairs_hook=unique)
        if result == {'status': 'failed'}:
            return wrong
        if set(result) != {'status', 'logs'} or result['status'] != 'passed':
            return unavailable
        report = checked_report(result['logs'])
        return 0, 'passed: read bounded web and worker logs with private values withheld', report
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError, probe.Unavailable,
            subprocess.SubprocessError):
        return unavailable
