"""Rehearse prepared preview and release outputs with the Docker operation substituted."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import subprocess
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,sys.argv[2] if len(sys.argv)>2 else str(ROOT/'.agents/skills/go-live/scripts'))
import local_preview
import release_check
import pull_request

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
    with patch.object(pull_request,'output',side_effect=answers) as cli:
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
    watched=prepare('preview')
    (root/watched/'pull-request.json').write_text('{}')
    with patch.object(local_preview,'close',side_effect=[OSError('temporarily unavailable'),False,True]) as poll, \
         patch.object(local_preview.time,'sleep') as sleep:
        local_preview.watch(root,watched)
        assert poll.call_count == 3 and sleep.call_count == 2 and sleep.call_args.args == (60,)
    (root/watched/'closed.json').write_text('{"closed":true}')
    with patch.object(local_preview,'close') as poll:
        local_preview.watch(root,watched)
        poll.assert_not_called()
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
    for payload, expected in [(b'not-json',2), (b'{"status":"unhealthy","database":"unavailable"}',1)]:
        connection = Mock()
        connection.getresponse.return_value.status = 200
        connection.getresponse.return_value.read.return_value = payload
        with patch.object(local_preview.http.client,'HTTPConnection',return_value=connection), \
             patch.object(local_preview.time,'monotonic',side_effect=[0,31]):
            assert local_preview.observe(3108,'/health',commit,worker_required=False)[0] == expected
    record = json.loads((hosting/'host-record.json').read_text())
    record['deploys_on_merge'] = True
    (hosting/'host-record.json').write_text(json.dumps(record))
    host_hash = hashlib.sha256((hosting/'host-record.json').read_bytes()).hexdigest()
    pull = dict(id='PR_confirmed',state='MERGED',baseRefName='main',mergeCommit={'oid':commit})
    for code, observed, status in [(0,commit,'passed'),(1,'b'*40,'failed'),(2,None,'could-not-check')]:
        exchange = prepare('release',migration=False)
        with patch.object(pull_request,'pull_state',return_value=('example/demo',pull)), \
             patch.object(pull_request,'output',return_value='main'), \
             patch.object(release_check.tool_request,'observe',return_value=(code,'checked',observed)):
            assert release_check.check(root,exchange,None,6) == (code,status)
        response = json.loads((root/exchange/'response.json').read_text())
        assert response['status'] == status and response['running_commit'] == observed and 'reason' not in response
        # The optional released Build reader consumes the actual Host-produced pair.
        if len(sys.argv) > 1:
            result = subprocess.run(['node',sys.argv[1],'read-release',str(root),exchange],
                                                 capture_output=True,text=True)
            assert result.returncode == code and json.loads(result.stdout)['read'] == 'usable', result.stdout
    for changes, expected in [(dict(state='OPEN'),'held'),(dict(baseRefName='side'),'could-not-check'),
                              (dict(mergeCommit={'oid':'b'*40}),'failed')]:
        exchange = prepare('release',migration=False)
        with patch.object(pull_request,'pull_state',return_value=('example/demo',dict(pull,**changes))), \
             patch.object(pull_request,'output',return_value='main'), \
             patch.object(release_check.tool_request,'observe') as no_reads:
            assert release_check.check(root,exchange,None,6)[1] == expected
            no_reads.assert_not_called()
    with patch.object(pull_request,'pull_state') as no_reads:
        exchange = prepare('release',migration=True)
        assert release_check.check(root,exchange,None,6)[1] == 'held'
        no_reads.assert_not_called()
    import runtime_check
    record.update(deploys_on_merge=False,recipe='coolify-hetzner')
    (hosting/'host-record.json').write_text(json.dumps(record))
    host_hash = hashlib.sha256((hosting/'host-record.json').read_bytes()).hexdigest()
    place = root/'place.json'
    deployment = root/'deployment.json'
    saved = dict(state='verified',place=record['place'],service=tool,origin=record['address'],uuid='web12',
                 image_id='sha256:'+'1'*64,commit=commit,verified_utc='2025-01-01T10:00:00Z',
                 checks=dict(health=dict(status='ok',commit=commit,database='ok',jobs='ok')))
    deployment.write_text(json.dumps(saved))
    local_place = dict(place=dict(name=record['place']))
    committed = json.loads((hosting/'handover.json').read_text())
    def observe_manual(runtime,health,expect, *, revision=commit, migration=False):
        exchange = prepare('release',revision,migration)
        with patch.object(runtime_check.migrate.pg,'current_place',return_value=(local_place,None)), \
             patch.object(runtime_check.migrate,'committed_inputs',return_value=(committed,{})), \
             patch.object(runtime_check,'inspect',return_value=(runtime,'read containers')) as containers, \
             patch.object(release_check.tool_request,'observe',return_value=(health,'read health',commit if health==0 else None)) as route:
            code, status = release_check.check(root,exchange,None,place=place,deployment=deployment)
            assert status == expect
            if runtime != 0 or expect == 'held' or revision != commit:
                route.assert_not_called()
            if expect == 'passed':
                assert containers.call_args.kwargs == {'allowed_states':('verified',)}
                assert containers.call_args.args[0].image_id == saved['image_id']
            if len(sys.argv)>1:
                result=subprocess.run(['node',sys.argv[1],'read-release',str(root),exchange],capture_output=True,text=True)
                assert result.returncode == code and json.loads(result.stdout)['read']=='usable',result.stdout
            return exchange
    success=observe_manual(0,0,'passed')
    evidence=json.loads((root/success/'evidence.json').read_text())
    assert evidence['receipt_sha256']==hashlib.sha256(deployment.read_bytes()).hexdigest()
    assert evidence['image_id']==saved['image_id'] and record['address'] not in json.dumps(evidence)
    for runtime, health, expect in ((1,0,'failed'),(2,0,'could-not-check'),(0,1,'failed'),(0,2,'could-not-check')):
        observe_manual(runtime,health,expect)
    observe_manual(0,0,'failed',revision='b'*40)
    observe_manual(0,0,'held',migration=True)
    deployment.write_text(json.dumps(dict(saved,state='start_requested')))
    observe_manual(0,0,'could-not-check')
    deployment.write_text(json.dumps(saved))
    record['deploys_on_merge']=True
    (hosting/'host-record.json').write_text(json.dumps(record))
    host_hash=hashlib.sha256((hosting/'host-record.json').read_bytes()).hexdigest()
    observe_manual(0,0,'held')
    (hosting/'host-record.json').unlink()
    host_hash = None
    for how in (None,14):
        exchange=prepare('release',migration=False)
        assert release_check.check(root,exchange,None,how)[1] == 'held'
        assert json.loads((root/exchange/'response.json').read_text())['reason'] == 'health-could-not-check'
print('Preview outcomes and release holds match the tool, target, request and migration evidence.')
