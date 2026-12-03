"""Rehearse the Docker read, both output bounds and redaction before the data leaves the server."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / '.agents/skills/check-live/scripts'))
import logs_probe as probe
import tool_request as request
import tool_logs

with tempfile.TemporaryDirectory() as work:
    root = Path(work).resolve()
    hosting = root/'hosting'
    hosting.mkdir()
    fixtures = ROOT/'.agents/tests/fixtures'
    shutil.copyfile(fixtures/'contracts/handover/valid.json', hosting/'handover.json')
    shutil.copyfile(fixtures/'place/place-record.json', hosting/'place-record.json')
    record = json.loads((fixtures/'contracts/host-record/valid.json').read_text())
    record.update(recipe='coolify-hetzner', place='test-place')
    record_bytes = json.dumps(record).encode()
    (hosting/'host-record.json').write_bytes(record_bytes)
    image = 'sha256:' + 'b'*64
    deployment = dict(state='verified', place='test-place', service=record['tool'], origin=record['address'],
                      uuid='testservice', image_id=image)
    deployment_path = hosting/'deployment.json'
    deployment_path.write_text(json.dumps(deployment))

    def prepare():
        id = str(uuid4())
        exchange = request.PREFIX+id
        directory = root/exchange
        directory.mkdir(parents=True)
        raw = json.dumps(dict(action='logs', tool=record['tool'], minutes=15, handover='hosting/handover.json')).encode()
        (directory/'request.json').write_bytes(raw)
        (directory/'invocation.json').write_text(json.dumps(dict(id=id, expected_commit=None,
            request_sha256=hashlib.sha256(raw).hexdigest(), host_record_sha256=hashlib.sha256(record_bytes).hexdigest(),
            created_ms=time.time_ns()//1_000_000)))
        return exchange

    def executable(name, script):
        path = root/name
        path.write_text('#!/bin/sh\nset -eu\n'+script)
        path.chmod(0o755)
    executable('curl','echo 101\n')
    # Exercise the actual remote reducer by running its fixed command in this local fixture.
    executable('tailscale','test "$1" = ssh && test "$2" = root@100.64.0.10\nexec sh -c "$3"\n')
    marker = 'private-test-value-for-redaction'
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000000000Z')
    row = json.dumps(dict(event='mail.sent', body=marker, email=marker, password=marker))
    (root/'stdout').write_text((stamp+' '+row+'\n') * 33)
    (root/'stderr').write_text(stamp+' unexpected '+marker+'\n')
    executable('docker', f'''
cd "{root}"
if test "$1" = inspect; then
  echo "{'a'*64} {image}"
  exit 0
fi
test "$1" = logs && test "$2" = --timestamps && test "$3" = --since && test "$5" = --until
test "$7" = --tail && test "$8" = 33 && test "$9" = "{'a'*64}"
cat stdout
cat stderr >&2
''')
    def exercise(code):
        exchange = prepare()
        status, message = request.answer(root, exchange, action='logs', place=hosting/'place-record.json',
                                          deployment=deployment_path)
        folder = root/exchange
        assert status == code and marker not in message
        evidence = (folder/'evidence.json').read_text()
        assert marker not in evidence and marker not in (folder/'response.json').read_text()
        return json.loads(evidence)
    with patch.dict(os.environ, {'PATH':str(root)+':'+os.environ['PATH']}):
        good = exercise(0)
        assert good['minutes'] == 15 and len(good['logs']) == 2
        for row in good['logs']:
            assert row['truncated'] and row['withheld'] == 1
            assert len(row['entries']) == 31 and row['entries'][0] == dict(at=stamp,event='mail.sent')
        (root/'stdout').write_bytes(b'x'*(probe.MAX_BYTES+1))
        assert exercise(2)['logs'] is None
        executable('curl','echo 102\n')
        assert exercise(1)['logs'] is None
        executable('curl','echo 101\n')
        deployment_path.write_text(json.dumps(dict(deployment, service='other-tool')))
        assert exercise(1)['logs'] is None
        deployment_path.unlink()
        assert exercise(2)['logs'] is None
    # A nonconforming reply from the remote probe cannot reintroduce raw fields.
    for field in ('unexpected', 'event'):
        unsafe = deepcopy(good['logs'])
        unsafe[0]['entries'][0][field] = marker
        try: tool_logs.checked_report(unsafe)
        except (ValueError,TypeError): pass
        else: raise AssertionError('unsafe remote reply accepted')
print('Logs read passed, refused mismatches and bounded oversized output; synthetic private values stayed off the exchange.')
