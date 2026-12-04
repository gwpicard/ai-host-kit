"""Test actual bound release outputs and their gate around the remote rehearsal."""
from contextlib import nullcontext
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,sys.argv[2] if len(sys.argv)>2 else str(ROOT/'.agents/skills/go-live/scripts'))
import release_rehearsal as release

with tempfile.TemporaryDirectory() as work:
    root=Path(work).resolve()
    hosting=root/'hosting'
    hosting.mkdir()
    fixtures=ROOT/'.agents/tests/fixtures/contracts'
    for name in ('handover','host-record'):
        shutil.copyfile(fixtures/name/'valid.json',hosting/(name+'.json'))
    host=json.loads((hosting/'host-record.json').read_text())
    host['recipe']='coolify-hetzner'
    (hosting/'host-record.json').write_text(json.dumps(host))
    commit=hashlib.sha1(b'candidate for the release rehearsal').hexdigest()
    def prepare():
        folder=root/release.tool_request.PREFIX/str(uuid4())
        folder.mkdir(parents=True)
        request=dict(action='release',tool=host['tool'],commit=commit,migration=True,handover='hosting/handover.json')
        raw=json.dumps(request).encode()
        (folder/'request.json').write_bytes(raw)
        intent=dict(id=folder.name,created_ms=time.time_ns()//1_000_000,expected_commit=commit,
            host_record_sha256=hashlib.sha256((hosting/'host-record.json').read_bytes()).hexdigest(),
            request_sha256=hashlib.sha256(raw).hexdigest())
        (folder/'invocation.json').write_text(json.dumps(intent))
        return argparse.Namespace(project=root,exchange=folder.relative_to(root).as_posix(),stage='run',
                    place=hosting/'place.json',approval=folder/'approval.json')
    for reply,expected,outcome in [({'rehearsal':'passed','migrations':2},'passed','awaiting-approval'),
        ({'rehearsal':'failed'},'failed','rehearsal-failed'),(OSError('private route unavailable'),'could-not-check','rehearsal-could-not-check')]:
        args=prepare()
        target=dict(operation='c'*64)
        with patch.object(release,'selection',return_value=({},target,{'type':'example'})), \
             patch.object(release.pg.gate,'approve_effect'), patch.object(release.pg.gate,'match_effect'), \
             patch.object(release.pg,'place_lock',return_value=nullcontext()), \
             patch.object(release,'remote',side_effect=[reply]) as remote:
            assert release.run(args)==3
            remote.assert_called_once_with({},target)
            try:
                release.run(args)
            except ValueError:
                pass
            else:
                raise AssertionError('The used release invocation was accepted.')
            assert remote.call_count==1
        folder=root/args.exchange
        response=json.loads((folder/'response.json').read_text())
        assert response['status']=='held' and response['reason']==outcome and response['running_commit'] is None
        assert response['rehearsal']['status']==expected
        if len(sys.argv)>1:
            observed=subprocess.run(['node',sys.argv[1],'read-release',str(root),args.exchange],capture_output=True,text=True)
            assert observed.returncode==3 and json.loads(observed.stdout)['read']=='usable',observed.stdout
    args=prepare()
    # Inputs and the exact effect are checked again after the person approves.
    with patch.object(release,'selection',return_value=({},target,{})), patch.object(release.pg.gate,'approve_effect'), \
         patch.object(release.pg.gate,'match_effect',side_effect=ValueError('approval differs')), \
         patch.object(release.pg,'place_lock',return_value=nullcontext()), patch.object(release,'remote') as remote:
        try:
            release.run(args)
        except ValueError:
            pass
        else:
            raise AssertionError('Changed approval allowed the rehearsal.')
        remote.assert_not_called()
        assert not (root/args.exchange/'live-copy-attempt.json').exists()
    # The target includes a confirmed attachment between the current service and
    # its database. Older receipts require an independent connection observation.
    args=prepare()
    root,folder,request,host=release.selected_exchange(args)
    handover=release.pg.host_fit.handover(hosting/'handover.json')
    place={'place':{'name':host['place']}}
    source={'hashes':{'001.sql':'1'*64,'002.sql':'2'*64}}
    target=dict(**source,uuid='database01',image='sha256:'+hashlib.sha256(b'candidate image').hexdigest(),database='db',server='123')
    active=dict(access='private',uuid='service01',database_uuid='database01',commit='b'*40,image_id='sha256:'+'2'*64,origin=host['address'])
    args.deployment=root/'deployment.json'
    from datetime import datetime,timezone
    args.image_id=target['image']
    for changed, attached, expected in (({},None,True),({'database_uuid':'unrelated-db'},None,False),
                    ({'origin':'https://other.invalid'},None,False),({'legacy':True},True,True),({'legacy':True},False,False)):
        observed=dict(active,**changed)
        if observed.pop('legacy',None):
            del observed['database_uuid']
        with patch.object(release.migrate,'committed_inputs',side_effect=[(handover,source),(handover,{'hashes':{'001.sql':'1'*64}})]), \
             patch.object(release.migrate,'select_target',return_value=(place,dict(target),None)), \
             patch.object(release,'receipt',return_value=(observed,datetime(2025,1,1,tzinfo=timezone.utc))), \
             patch.object(release,'remote',return_value={'attached':attached}) as observed_db, \
             patch.object(release.subprocess,'run',return_value=argparse.Namespace(returncode=0)), \
             patch.object(release.runtime_check,'inspect',return_value=(0,'matched')), \
             patch.object(release.tool_request,'observe',return_value=(0,'healthy',active['commit'])):
            try:
                actual,plan,effect=release.selection(args,root,folder,request,host)
            except ValueError:
                assert not expected
            else:
                assert expected and actual==place and len(plan['operation'])==64
                assert release.pg.gate.effect_sha(effect) and plan['previous_hashes']=={'001.sql':'1'*64}
            assert observed_db.call_count==int(attached is not None)

    # Cleanup remains possible if the running release or source is retired.
    # It binds the saved approval and original place to the exact attempt.
    cleanup=prepare()
    cleanup.stage='cleanup'
    directory=root/cleanup.exchange
    planned=dict(operation='e'*64,server='123',hashes={'001.sql':'d'*64})
    effect=dict(action='tool-rehearse-release',place_sha256=release.pg.fingerprint(place),
                plan_sha256=release.pg.fingerprint(planned),effect='Dispose of this reviewed scratch.')
    attempt=directory/'live-copy-attempt.json'
    attempt.write_text(json.dumps(dict(id=directory.name,target=planned,effect=effect)))
    with patch.object(release.pg,'current_place',return_value=(place,None)), \
         patch.object(release.pg.gate,'match_effect') as check,patch.object(release.pg,'place_lock',return_value=nullcontext()), \
         patch.object(release,'selection') as source,patch.object(release,'remote') as remote:
        assert release.run(cleanup)==0
        check.assert_called_once_with(effect,cleanup.approval)
        remote.assert_called_once_with(place,planned,stage='cleanup')
        source.assert_not_called()
        attempt.write_text(json.dumps(dict(id=directory.name,target=dict(planned,server='456'),effect=effect)))
        try:
            release.run(cleanup)
        except ValueError:
            pass
        else:
            raise AssertionError('Changed cleanup target reused the original approval.')
        assert remote.call_count==1

    import live_copy_node
    net='a'*64
    attached_target=dict(target,active_service='service01',active_image=active['image_id'],attachment={'network':net})
    topology=lambda ip: json.dumps({'internal':{'NetworkID':net,'IPAddress':ip}})
    for web,worker,visible,expected in (('172.18.0.2','172.18.0.3','t',True),('172.18.0.2','172.18.0.3','f',False),
                                        ('172.18.0.2','172.18.0.2','t',False)):
        answers=[' '.join((active['image_id'],'true','web')),topology(web),' '.join((active['image_id'],'true','worker')),topology(worker)]
        with patch.object(live_copy_node.node,'Database') as database,patch.object(live_copy_node,'run',side_effect=answers):
            database.return_value.inspect.return_value=({'network':net},None)
            database.return_value.sql.return_value=visible
            assert live_copy_node.attachment_observed(attached_target)==expected
            if web!=worker:
                sql=database.return_value.sql.call_args.args[0]
                assert 'pg_catalog.pg_stat_activity' in sql and web in sql and worker in sql and 'query' not in sql
print('Fresh-copy rehearsal outputs remain held, bound, and approved for the exact live database and requested revision.')
