"""Return a held release and its isolated rehearsal evidence without deploying."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'check-live/scripts'))
import tool_request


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
        if (evidence['rehearsal'] == 'passed' and type(evidence['migrations']) is int and evidence['migrations'] > 0
                and result['status'] == 'passed' and evidence['running_commit'] == request['commit']):
            return 'passed'
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return 'could-not-check'


def check(project, exchange, preview):
    def operation(root, folder, request, handover, record):
        current = folder/'invocation.json'
        host_hash = tool_request.host_fit.rv.read_json(current)['host_record_sha256']
        rehearsal = rehearsed(root,preview,request,host_hash)
        reason = {'failed':'rehearsal-failed','could-not-check':'rehearsal-could-not-check'}.get(rehearsal, 'awaiting-approval')
        ref = exchange+'/evidence.json'
        result = dict(action='release',status='held',commit=request['commit'],migration=request['migration'],
                      running_commit=None,reason=reason,evidence=ref,rehearsal=dict(status=rehearsal,evidence=ref))
        details = dict(reason=reason, deploys_on_merge=record['deploys_on_merge'] if record else None)
        return result, details
    return tool_request.answer(project,exchange,action='release',operation=operation)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',required=True,type=Path)
    parser.add_argument('--exchange',required=True)
    parser.add_argument('--preview')
    args = parser.parse_args()
    try:
        code, message = check(args.project,args.exchange,args.preview)
        print(message)
        sys.exit(code)
    except (ValueError,KeyError,OSError,TypeError):
        sys.exit('Could not bind the release to its prepared invocation.')
