"""Rehearse prepared health requests; the HTTPS reader uses a local stand-in."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / '.agents/skills/check-live/scripts'))
import health_request as health

FIXTURES = ROOT / '.agents/tests/fixtures/contracts'
running = 'a' * 40


@contextmanager
def refused():
    try:
        yield
    except ValueError:
        return
    raise AssertionError('unsafe health invocation accepted')


with tempfile.TemporaryDirectory() as work:
    project = Path(work).resolve()
    hosting = project / 'hosting'
    hosting.mkdir()
    handover = hosting / 'handover.json'
    record = hosting / 'host-record.json'
    shutil.copyfile(FIXTURES / 'handover/valid.json', handover)
    shutil.copyfile(FIXTURES / 'host-record/valid.json', record)
    tool = json.loads(record.read_text())['tool']
    def prepare(tool_name=tool, elapsed=0):
        id = str(uuid4())
        exchange = health.PREFIX + id
        directory = project / exchange
        directory.mkdir(parents=True)
        request = json.dumps(dict(action='health', tool=tool_name, handover='hosting/handover.json')).encode()
        receipt = dict(id=id, request_sha256=hashlib.sha256(request).hexdigest(),
                       host_record_sha256=hashlib.sha256(record.read_bytes()).hexdigest() if record.exists() else None,
                       expected_commit=running, created_ms=time.time_ns() // 1_000_000 - elapsed)
        (directory / 'request.json').write_bytes(request)
        (directory / 'invocation.json').write_text(json.dumps(receipt))
        return exchange

    with patch.object(health, 'observe', return_value=(0, 'passed: observed', running)) as probe:
        exchange = prepare()
        assert health.answer(project, exchange)[0] == 0
        result = json.loads((project / exchange / 'response.json').read_text())
        assert result == dict(action='health', status='passed', running_commit=running, evidence=exchange+'/evidence.json')
        evidence = json.loads((project / result['evidence']).read_text())
        assert evidence['request_sha256'] == hashlib.sha256((project/exchange/'request.json').read_bytes()).hexdigest()
        assert evidence['id'] == exchange.rsplit('/',1)[1] and evidence['tool'] == tool
        with refused(): health.answer(project, exchange)
        with refused(): health.answer(project, prepare('other-tool'))
        with refused(): health.answer(project, prepare(elapsed=310000))
        tampered = prepare()
        with (project/tampered/'request.json').open('a') as out: out.write(' ')
        with refused(): health.answer(project, tampered)
        drifted = prepare()
        with record.open('a') as out: out.write('\n')
        with refused(): health.answer(project, drifted)
        changed = json.loads(record.read_text())
        changed['tool'] = 'another-tool'
        record.write_text(json.dumps(changed))
        with refused(): health.answer(project, prepare())
        assert probe.call_count == 1
        record.unlink()
        absent = prepare()
        assert health.answer(project, absent)[0] == 2 and probe.call_count == 1
        unavailable = json.loads((project/absent/'response.json').read_text())
        assert unavailable['status'] == 'could-not-check' and unavailable['running_commit'] is None
        shutil.copyfile(FIXTURES / 'host-record/valid.json', record)
        probe.return_value = (1, 'failed: observed mismatch', 'b' * 40)
        mismatch = prepare()
        assert health.answer(project, mismatch)[0] == 1
        assert json.loads((project/mismatch/'response.json').read_text())['running_commit'] == 'b' * 40
print('Prepared health evidence binds request, tool, host record, invocation and expected commit.')
