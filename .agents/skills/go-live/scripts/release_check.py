"""Report release readiness or observe a separately deployed revision."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import tarfile

sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'check-live/scripts'))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'change-live/scripts'))
import tool_request
import pull_request
import subprocess


def rehearsed(root, exchange, request, host_hash):
    if not request['migration']:
        return 'not-needed'
    if not exchange or not re.fullmatch(re.escape(tool_request.PREFIX)+tool_request.UUID,exchange):
        return 'could-not-check'
    folder = root/exchange
    try:
        paths = [folder / p for p in ('request.json','invocation.json','response.json','evidence.json')]
        if any(path.resolve(strict=True) != path for path in paths):
            return 'could-not-check'
        raw = paths[0].read_bytes()
        preview, invocation, result, evidence = [tool_request.host_fit.rv.read_json(path) for path in paths]
        if (preview['action'] != 'preview' or preview['tool'] != request['tool'] or preview['commit'] != request['commit']
                or preview['migration'] is not True or invocation['id'] != folder.name or evidence['id'] != folder.name
                or invocation['request_sha256'] != hashlib.sha256(raw).hexdigest()
                or evidence['request_sha256'] != invocation['request_sha256'] or evidence['tool'] != request['tool']
                or invocation['host_record_sha256'] != host_hash or evidence['host_record_sha256'] != host_hash
                or invocation['expected_commit'] != request['commit'] or evidence['commit'] != request['commit']
                or evidence['expected_commit'] != request['commit'] or evidence['branch'] != preview['branch']
                or result['action'] != 'preview' or result['commit'] != request['commit'] or result['migration'] is not True
                or evidence['migration'] is not True or result['status'] != evidence['status']
                or result['rehearsal']['evidence'] != result['evidence'] or result['evidence'] != exchange+'/evidence.json'
                or result['rehearsal']['status'] != evidence['rehearsal']
                or not invocation['created_ms'] <= evidence['checked_ms'] <= time.time_ns()//1_000_000
                or time.time_ns()//1_000_000 - invocation['created_ms'] > tool_request.WINDOW_MS):
            return 'could-not-check'
        if evidence['rehearsal'] == 'failed' and result['status'] == 'failed':
            return 'failed'
        # The local preview starts from an empty database. A passing preview
        # can never substantiate a release rehearsal on a copy of the live data.
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return 'could-not-check'


def merged_release(root, request, record, number):
    # A configured automatic deployment needs no second provider write. Read
    # GitHub's actual merge commit and default branch before checking the tool.
    if not record or record['deploys_on_merge'] is not True:
        return None
    status, running, pull_id = 'could-not-check', None, None
    try:
        repo, pull = pull_request.pull_state(root,number)
        default = pull_request.output(['gh','repo','view','github.com/'+repo,'--json','defaultBranchRef','--jq','.defaultBranchRef.name'])
        if pull['state'] != 'MERGED':
            return None
        if not default or pull['baseRefName'] != default or not pull.get('mergeCommit'):
            return status, running, pull_id
        merge_commit = pull['mergeCommit']['oid']
        if not re.fullmatch(r'[a-f0-9]{40}',merge_commit):
            return status, running, pull_id
        if merge_commit != request['commit']:
            return 'failed', None, None
        pull_id = pull['id']
        code, _, running = tool_request.observe(record,request['commit'])
        status = ('passed','failed','could-not-check')[code]
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
        pass
    return status, running, pull_id


def manual_release(root, request, record, place, deployment):
    # Check the immutable image on the recorded server and the private HTTPS route
    # afresh. A saved verification from a prior release cannot answer this request.
    import runtime_check
    from rollback_readiness import receipt
    pg = runtime_check.migrate.pg
    details = dict(mode='observed-deployment', deploys_on_merge=False,
                   receipt_sha256=None, image_id=None, running_commit=None)
    try:
        place_record, _ = pg.current_place(place)
        digest = hashlib.sha256(deployment.read_bytes()).hexdigest()
        saved, verified = receipt(deployment,place_record,record)
        if verified.timestamp() > time.time():
            return 'could-not-check', details
        if saved['commit'] != request['commit']:
            return 'failed', details
        tool, _ = runtime_check.migrate.committed_inputs(root,request['commit'])
        if (tool['tool']['name'] != request['tool'] or tool['health']['path'] != '/api/health'
                or record.get('health_address') != saved['origin'] + '/api/health'
                or set(tool['health']['checks']) != {'database','worker'}):
            return 'could-not-check', details
        args = argparse.Namespace(repo=root, commit=request['commit'], image_id=saved['image_id'],
                                  place=place, deployment=deployment)
        code, _ = runtime_check.inspect(args,allowed_states=('verified',))
        if code == 0:
            code, _, details['running_commit'] = tool_request.observe(record,request['commit'])
        if hashlib.sha256(deployment.read_bytes()).hexdigest() != digest:
            return 'could-not-check', dict(details, running_commit=None)
        details.update(receipt_sha256=digest,image_id=saved['image_id'])
        return ('passed','failed','could-not-check')[code], details
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,tarfile.TarError,
            subprocess.SubprocessError,runtime_check.Unavailable,pg.Refused):
        return 'could-not-check', details


def check(project, exchange, preview, merged_pr=None, *, place=None, deployment=None):
    if (place is None) != (deployment is None) or (deployment is not None and merged_pr is not None):
        raise ValueError('Select either a merged pull request or both a verified deployment and its place.')
    if merged_pr is not None and (type(merged_pr) is not int or merged_pr < 1):
        raise ValueError('Select a positive merged pull request number.')
    def operation(root, folder, request, handover, record):
        current = folder/'invocation.json'
        host_hash = tool_request.host_fit.rv.read_json(current)['host_record_sha256']
        rehearsal = rehearsed(root,preview,request,host_hash)
        reason = {'failed':'rehearsal-failed','could-not-check':'rehearsal-could-not-check'}.get(rehearsal, 'awaiting-approval')
        ref = exchange+'/evidence.json'
        result = dict(action='release',status='held',commit=request['commit'],migration=request['migration'],
                      running_commit=None,reason=reason,evidence=ref,rehearsal=dict(status=rehearsal,evidence=ref))
        details = dict(reason=reason, deploys_on_merge=record['deploys_on_merge'] if record else None)
        if record is None and rehearsal == 'not-needed':
            result['reason'] = details['reason'] = 'health-could-not-check'
        if merged_pr is not None and record is not None and rehearsal == 'not-needed':
            observation = merged_release(root,request,record,merged_pr)
            if observation is not None:
                status, running, pull_id = observation
                result.update(status=status,running_commit=running)
                del result['reason']
                details = dict(mode='observed-after-merge',deploys_on_merge=True,
                               pull_request=merged_pr,pull_id=pull_id,running_commit=running)
        if deployment is not None and record and record['deploys_on_merge'] is False and rehearsal == 'not-needed':
            status, details = manual_release(root,request,record,place,deployment)
            result.update(status=status,running_commit=details['running_commit'])
            del result['reason']
        return result, details
    return tool_request.answer(project,exchange,action='release',operation=operation)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',required=True,type=Path)
    parser.add_argument('--exchange',required=True)
    parser.add_argument('--preview')
    parser.add_argument('--merged-pull-request',type=int)
    parser.add_argument('--verified-deployment',type=Path)
    parser.add_argument('--place',type=Path)
    args = parser.parse_args()
    try:
        code, message = check(args.project,args.exchange,args.preview,args.merged_pull_request,
                              place=args.place,deployment=args.verified_deployment)
        print(message)
        sys.exit(code)
    except (ValueError,KeyError,OSError,TypeError):
        sys.exit('Could not bind the release to its prepared invocation.')
