"""Verify what the portable health check can conclude without contacting a host."""
import json
from pathlib import Path
import sys
from unittest.mock import patch

root = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(root / '.agents/skills/check-live/scripts'))
import tool_health as health

record = root / '.agents/tests/fixtures/contracts/host-record/valid.json'
commit = 'a' * 40
reply = dict(status='ok', database='ok', jobs='ok', commit=commit)
with patch.object(health.http.client, 'HTTPSConnection') as connect:
    socket = connect.return_value
    response = socket.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps(reply).encode()
    assert health.check(record, commit) == (0, f'passed: database ok, worker heartbeat ok, commit {commit}')
    connect.assert_called_once_with('tool.example.invalid', None, timeout=5)
    socket.request.assert_called_once_with('GET', '/api/health', headers={'Accept': 'application/json'})
    socket.close.assert_called_once()
    assert health.check(record, 'b' * 40)[0] == 1
    response.status = 302
    assert health.check(record)[0] == 2
    response.status = 200
    response.read.return_value = b'x' * (health.MAX_BYTES + 1)
    assert health.check(record)[0] == 2
    socket.request.side_effect = TimeoutError()
    assert health.check(record)[0] == 2

with patch.object(health.http.client, 'HTTPSConnection') as connect:
    assert health.check(record.parent / 'invalid-health-token.json')[0] == 2
    assert health.check(record.parent / 'absent.json')[0] == 2
    assert health.check(record, 'wrong')[0] == 2
    connect.assert_not_called()
for status, changes, code in [(503, {'jobs': 'stale'}, 1), (503, {'database': 'unavailable', 'jobs': 'unknown'}, 1),
                              (200, {'commit': None}, 2), (200, {'database': 'private-fixture'}, 2),
                              (200, {'status': 'unhealthy'}, 1)]:
    result, message = health.inspect(status, json.dumps(dict(reply, **changes)), None)
    assert result == code and 'private-fixture' not in message
for body in (b'{', b'[]', b'{"jobs":"stale","jobs":"ok"}'):
    assert health.inspect(200, body, None)[0] == 2
print('Portable health reports commit, database, worker, failure and unavailable evidence.')
