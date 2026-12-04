"""Rehearse a prepared release migration on a fresh isolated copy on its current server."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
import time

sys.dont_write_bytecode = True
import local_preview
import runtime_check
from release_check import tool_request
from runtime_plan import migrate
from rollback_readiness import receipt

pg = migrate.pg
SCRIPTS = Path(__file__).resolve().parent
# Kit code runs entirely on the recorded server. Send neither database rows nor
# generated database credentials back through the connection.
RUNNER = """import json,sys,types
packet=json.load(sys.stdin)
for name in ('migration_node','live_copy_node'):
    module=types.ModuleType(name)
    sys.modules[name]=module
    exec(compile(packet[name],name,'exec'),module.__dict__)
target=packet['target']
if packet['stage']=='attachment':
    print(json.dumps({'attached':module.attachment_observed(target)}))
elif packet['stage']=='cleanup':
    import urllib.request
    metadata=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with metadata.open('http://169.254.169.254/hetzner/v1/metadata/instance-id',timeout=5) as response:
        if response.read(64).decode('ascii').strip()!=target['server']: raise ValueError()
    with module.locked(target['operation']):
        module.clean('org.ai-host-kit.live-copy='+target['operation'],'ahk-live-copy-'+target['operation'][:24])
    print('{}')
else:
    print(json.dumps(module.execute(target,packet['init'])))
"""


def remote(place, target, *, stage='rehearse'):
    packet = {name:(SCRIPTS/(name+'.py')).read_text() for name in ('migration_node','live_copy_node')}
    packet.update(target=target,init=local_preview.INIT,stage=stage)
    address=pg.tailnet_address(place['infrastructure']['tailnet_ipv4'])
    reply=subprocess.run(['tailscale','ssh','root@'+address,shlex.join(['python3','-c',RUNNER])],
                         input=json.dumps(packet),capture_output=True,text=True,timeout=235,env=pg.tailscale_env())
    pg.require(reply.returncode==0 and len(reply.stdout)<=128,'Could not verify the rehearsal and its cleanup.')
    result=json.loads(reply.stdout)
    expected={'cleanup':[{}], 'attachment':[{'attached':True}],
              'rehearse':[{'rehearsal':'failed'},{'rehearsal':'passed','migrations':len(target['hashes'])}]}
    pg.require(result in expected[stage],
        'The server returned an unexpected rehearsal result.')
    return result


def selection(args,root,folder,request,record):
    pg.require(request.get('action')=='release' and request.get('migration') is True
               and record and record['tool']==request['tool'] and record['recipe']=='coolify-hetzner',
               'Use a migration release request for a recorded private Coolify tool.')
    args.repo, args.commit = root,request['commit']
    handover, source=migrate.committed_inputs(root,args.commit)
    pg.require(handover==pg.host_fit.handover(root/'hosting/handover.json'),
               'The local handover has changed since the requested revision.')
    place, target, _=migrate.select_target(args,handover,source)
    active, verified=receipt(args.deployment,place,record)
    pg.require(verified.timestamp()<=time.time() and active.get('access')=='private'
               and ('database_uuid' not in active or active['database_uuid']==target['uuid']) and active['commit']!=args.commit
               and record.get('health_address')==active['origin']+'/api/health',
               'Use the verified active release whose database is attached to this service.')
    pg.require(subprocess.run(['git','-C',str(root),'merge-base','--is-ancestor',active['commit'],args.commit],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10).returncode==0,
               'The candidate must descend from the current release.')
    old, previous=migrate.committed_inputs(root,active['commit'])
    pg.require(old['tool']['name']==handover['tool']['name'] and len(previous['hashes'])<len(target['hashes'])
               and all(target['hashes'].get(k)==v for k,v in previous['hashes'].items()),
               'The release must add migrations without rewriting the current ledger.')
    running=argparse.Namespace(repo=root,place=args.place,deployment=args.deployment,
                               commit=active['commit'],image_id=active['image_id'])
    pg.require(runtime_check.inspect(running,allowed_states=('verified',))[0]==0 and
               tool_request.observe(record,active['commit'])[0]==0,
               'Current private routing, running containers or database health could not be verified.')
    if 'database_uuid' not in active:
        target.update(active_service=active['uuid'],active_image=active['image_id'])
        pg.require(remote(place,target,stage='attachment')=={'attached':True},
                   'The existing web and worker connections could not be tied to the selected database.')
    target['operation']=pg.fingerprint([folder.name,request,record,target,active['commit'],active['image_id']])
    target['previous_hashes']=previous['hashes']
    effect=dict(action='tool-rehearse-release',place_sha256=pg.fingerprint(place),plan_sha256=pg.fingerprint(target),
                effect=(f"Read all tables and rows in one consistent snapshot of the active {target['database']} database on {record['place']} "
                        f"(server {target['server']}, database {target['uuid']}). Run migration image {target['image'][7:19]} "
                        f"for commit {args.commit[:12]} on that copy using fresh credentials and verify its ledger and queues. "
                        "The snapshot starts after approval. Allow up to 100 seconds for the copy and 75 seconds for the migration. "
                        "The database archive streams directly into a temporary PostgreSQL database on this same server’s "
                        "memory-backed Docker filesystem. The candidate image can read every copied row and change that copy. "
                        "The scratch containers share only loopback, with logging disabled. Docker administrators on the server "
                        "can inspect them until cleanup. Remove the containers and their data before reporting the result. "
                        "Applying the migration and deploying a live release require separate approval."))
    return place,target,effect


def selected_exchange(args):
    root=args.project.resolve(strict=True)
    pg.require(re.fullmatch(re.escape(tool_request.PREFIX)+tool_request.UUID,args.exchange),'Select a prepared release exchange.')
    folder=root/args.exchange
    paths=[folder/'request.json',folder/'invocation.json',root/'hosting/host-record.json']
    pg.require(all(p.resolve(strict=True)==p for p in paths),'Use the original project exchange and hosting records.')
    request,invocation,record=[pg.host_fit.rv.read_json(p) for p in paths]
    pg.require(not any((folder/name).exists() for name in ('live-copy-attempt.json','response.json','evidence.json')),
               'This exchange was already attempted. Inspect it before using a new request.')
    pg.require(type(invocation.get('created_ms')) is int
               and 0<=time.time_ns()//1_000_000-invocation['created_ms']<=tool_request.WINDOW_MS,
               'This invocation expired. Prepare a new release request.')
    pg.require(invocation['id']==folder.name and invocation['expected_commit']==request['commit']
               and invocation['host_record_sha256']==hashlib.sha256(paths[2].read_bytes()).hexdigest()
               and invocation['request_sha256']==hashlib.sha256(paths[0].read_bytes()).hexdigest(),
               'The prepared request or host changed.')
    return root,folder,request,pg.host_fit.checked('host-record',record)


def run(args):
    if args.stage=='cleanup':
        pg.require(re.fullmatch(re.escape(tool_request.PREFIX)+tool_request.UUID,args.exchange),'Select the original exchange.')
        root=args.project.resolve(strict=True)
        attempt=root/args.exchange/'live-copy-attempt.json'
        pg.require(attempt.resolve(strict=True)==attempt,'Use the original attempt record.')
        saved=pg.host_fit.rv.read_json(attempt)
        place,_=pg.current_place(args.place)
        pg.require(saved['id']==Path(args.exchange).name and saved['effect']['place_sha256']==pg.fingerprint(place)
                   and saved['effect']['plan_sha256']==pg.fingerprint(saved['target']),'The saved rehearsal target differs.')
        pg.gate.match_effect(saved['effect'],args.approval)
        with pg.place_lock(place):
            remote(place,saved['target'],stage='cleanup')
        return 0
    root,folder,request,record=selected_exchange(args)
    place,target,effect=selection(args,root,folder,request,record)
    attempt=folder/'live-copy-attempt.json'
    if args.stage=='plan':
        pg.gate.effect_sha(effect)
        print(effect['effect'])
        return 0
    pg.gate.approve_effect(effect,args.approval)
    def operation(root,folder,request,handover,record):
        with pg.place_lock(place):
            place_now,current,current_effect=selection(args,root,folder,request,record)
            pg.gate.match_effect(current_effect,args.approval)
            tool_request.publish(attempt,dict(id=folder.name,target=current,effect=current_effect))
            try:
                observed=remote(place_now,current)
                status=observed['rehearsal']
            except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
                status='could-not-check'
                observed={}
        reason={'passed':'awaiting-approval','failed':'rehearsal-failed','could-not-check':'rehearsal-could-not-check'}[status]
        ref=args.exchange+'/evidence.json'
        result=dict(action='release',status='held',commit=request['commit'],migration=True,running_commit=None,
                    reason=reason,evidence=ref,rehearsal=dict(status=status,evidence=ref))
        details=dict(mode='fresh-live-copy',reason=reason,operation=current['operation'],migrations=observed.get('migrations'))
        return result,details
    code,message=tool_request.answer(root,args.exchange,action='release',operation=operation)
    print(message)
    return code


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',choices=('plan','run','cleanup'))
    parser.add_argument('--exchange',required=True)
    parser.add_argument('--image-id')
    for name in ('project','place','deployment','database-receipt','secrets','approval'):
        parser.add_argument('--'+name,type=Path,required=name in ('project','place'))
    args=parser.parse_args()
    if args.stage!='cleanup' and not all((args.image_id,args.deployment,args.database_receipt)):
        parser.error('plan and run require the image, verified deployment and database receipt')
    if (args.stage!='plan')!=bool(args.approval):
        parser.error('run and cleanup require --approval')
    try:
        sys.exit(run(args))
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RecursionError,tarfile.TarError,
            runtime_check.Unavailable,subprocess.SubprocessError,pg.gate.GateRefused):
        sys.exit('Could not verify the release rehearsal. Inspect the bound attempt before cleanup or a new request.')
