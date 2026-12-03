"""Rehearse prepared preview and release outputs with the Docker operation substituted."""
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
sys.path.insert(0,str(ROOT/'.agents/skills/go-live/scripts'))
import local_preview
import release_check

with tempfile.TemporaryDirectory() as work:
    root = Path(work).resolve()
    hosting = root/'hosting'
    hosting.mkdir()
    fixtures = ROOT/'.agents/tests/fixtures/contracts'
    for name in ('handover','host-record'):
        shutil.copyfile(fixtures/name/'valid.json',hosting/(name+'.json'))
    tool = json.loads((hosting/'handover.json').read_text())['tool']['name']
    host_hash = hashlib.sha256((hosting/'host-record.json').read_bytes()).hexdigest()
    commit = 'a'*40
    def prepare(action, revision=commit, migration=True):
        id = str(uuid4())
        exchange = local_preview.tool_request.PREFIX+id
        directory = root/exchange
        directory.mkdir(parents=True)
        request = dict(action=action,tool=tool,commit=revision,migration=migration,handover='hosting/handover.json')
        if action == 'preview':
            request['branch']='work/preview'
        raw=json.dumps(request).encode()
        (directory/'request.json').write_bytes(raw)
        (directory/'invocation.json').write_text(json.dumps(dict(id=id,request_sha256=hashlib.sha256(raw).hexdigest(),
              expected_commit=revision,host_record_sha256=host_hash,created_ms=time.time_ns()//1_000_000)))
        return exchange
    def gate(exchange, reason, revision=commit, migration=True):
        release=prepare('release',revision,migration)
        assert release_check.check(root,release,exchange)[0]==3
        result=json.loads((root/release/'response.json').read_text())
        assert result['status']=='held' and result['reason']==reason and result['running_commit'] is None
        return result['rehearsal']['status']
    for code, status, rehearsal, reason in [(0,'passed','passed','rehearsal-could-not-check'),(1,'failed','failed','rehearsal-failed'),
        (2,'could-not-check','could-not-check','rehearsal-could-not-check')]:
        exchange=prepare('preview')
        details=dict(branch='work/preview',running_commit=commit if code==0 else None,
                     loopback_port=32000 if code==0 else None,migrations=1 if code==0 else None)
        with patch.object(local_preview,'local_run',return_value=(status,rehearsal,details)):
            assert local_preview.run(root,exchange,'unused','unused')==(code,status)
        assert gate(exchange,reason)==('could-not-check' if code==0 else rehearsal)
        if code==0:
            assert gate(exchange,'rehearsal-could-not-check','b'*40)=='could-not-check'
            assert gate(exchange,'awaiting-approval',migration=False)=='not-needed'
            path=root/exchange/'evidence.json'
            evidence=json.loads(path.read_text())
            evidence['id']=str(uuid4())
            path.write_text(json.dumps(evidence))
            assert gate(exchange,'rehearsal-could-not-check')=='could-not-check'
    tracked = prepare('preview')
    folder = root/tracked
    state = dict(id='PR_local',number=6,state='OPEN',headRefOid=commit,headRefName='work/preview')
    from unittest.mock import Mock
    owner = Mock()
    answers = ['git@github.com:example/demo.git',json.dumps(state)]
    with patch.object(local_preview,'output',side_effect=answers) as cli:
        repo, observed = local_preview.pull_state(root,6)
        assert repo == 'example/demo' and observed['id'] == 'PR_local'
        assert cli.call_args.args[0][:6] == ['gh','pr','view','6','--repo','github.com/example/demo']
    request = json.loads((folder/'request.json').read_text())
    with patch.object(local_preview,'pull_state',return_value=('example/demo',state)), patch.object(local_preview,'Preview',return_value=owner):
        local_preview.track_pull(root,folder,request,6)
        assert not local_preview.close(root,tracked,if_finished=True)
        owner.close.assert_not_called()
        for change in (dict(id='PR_other'),dict(state='OPEN',headRefOid='b'*40)):
            with patch.object(local_preview,'pull_state',return_value=('example/demo',dict(state,**change))):
                if 'id' in change:
                    try:
                        local_preview.close(root,tracked,if_finished=True)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError('unrelated pull request removed a preview')
                    owner.close.assert_not_called()
                else:
                    assert local_preview.close(root,tracked,if_finished=True)
        for status in ('CLOSED','MERGED'):
            with patch.object(local_preview,'pull_state',return_value=('example/demo',dict(state,state=status))):
                assert local_preview.close(root,tracked,if_finished=True)
        assert (folder/'closed.json').is_file()
    interrupted = prepare('preview')
    details = dict(branch='work/preview', running_commit=commit,loopback_port=32450,migrations=1)
    with patch.object(local_preview,'local_run',return_value=('passed','passed',details)), \
         patch.object(local_preview.tool_request,'publish',side_effect=OSError('evidence disk unavailable')), \
         patch.object(local_preview,'Preview',return_value=owner):
        owner.reset_mock()
        try:
            local_preview.run(root,interrupted,'unused','unused')
        except OSError:
            pass
        else:
            raise AssertionError('missing response was reported as published')
        owner.close.assert_called_once_with()
    assert gate('../escape','rehearsal-could-not-check')=='could-not-check'
print('Preview outcomes and release holds match the tool, target, request and migration evidence.')
