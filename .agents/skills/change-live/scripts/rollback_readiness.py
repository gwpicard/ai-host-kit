"""Read the running Compose release and check whether an earlier verified image is retained."""
import argparse
from datetime import datetime
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'go-live/scripts'))
from migrate import committed_inputs, pg
from node import tailscale_env

# Keep host values and Docker labels on the host. A read returns only its exit status.
REMOTE = r"""
set -eu
server=$1; service=$2; name=$3; revision=$4; image=$5; context=$6
identity=$(curl --noproxy '*' -fsS --max-time 4 http://169.254.169.254/hetzner/v1/metadata/instance-id)
[ "$identity" = "$server" ] || exit 40
for role in web worker; do
    running=$(docker container inspect -f '{{.State.Running}} {{.Image}}' "$role-$service")
    [ "$running" = "true $image" ] || exit 41
done
read_image() {
    docker image inspect -f '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.ai-host-kit.context"}}' "ai-host-kit/$name:$1"
}
[ "$(read_image "$revision")" = "$image $revision $context" ] || exit 42
if [ "$#" = 9 ]; then
    [ "$(read_image "$7")" = "$8 $7 $9" ] || exit 43
fi
"""


def receipt(path, place, host):
    r = pg.host_fit.rv.read_json(path)
    pg.require(isinstance(r,dict) and r.get('state') == 'verified' and r.get('service') == host['tool']
               and r.get('place') == host['place'] == place['place']['name'] and host['recipe'] == 'coolify-hetzner'
               and host.get('address') and r.get('origin') == host['address'],
               'Use a verified deployment receipt for this exact tool, address and place.')
    for field, regex in [('commit',r'[0-9a-f]{40}'),('image_id',r'sha256:[a-f0-9]{64}'),('uuid',r'[a-z0-9-]{1,64}')]:
        pg.require(isinstance(r.get(field),str) and re.fullmatch(regex,r[field]),'The receipt has an invalid release identity.')
    observed = r.get('checks',{}).get('health',{})
    pg.require(isinstance(observed,dict) and all(observed.get(k) == v for k,v in
               dict(status='ok',commit=r['commit'],database='ok',jobs='ok').items()),
               'The deployment receipt lacks a healthy database and worker at the recorded commit.')
    recorded = datetime.fromisoformat(r['verified_utc'].replace('Z','+00:00'))
    pg.require(recorded.tzinfo is not None, 'The deployment receipt needs a verification time with a time zone.')
    return r,recorded


def compare(repo, place, host, current_path, previous_path):
    current,at = receipt(current_path,place,host)
    current_tool,active = committed_inputs(repo,current['commit'])
    pg.require(current_tool['tool']['name'] == host['tool'], 'The current source belongs to a different tool.')
    args = [str(place['infrastructure']['server_id']),current['uuid'],host['tool'],
            current['commit'],current['image_id'],active['context']]
    pg.require(re.fullmatch(r'[1-9][0-9]*',args[0]), 'The place record needs a server identity.')
    if previous_path is None:
        return args
    previous,before = receipt(previous_path,place,host)
    pg.require(previous['uuid'] == current['uuid'] and before < at and current['commit'] != previous['commit']
               and current['image_id'] != previous['image_id'], 'Select an earlier distinct release of the same Coolify service.')
    pg.require(subprocess.run(['git','-C',str(repo),'merge-base','--is-ancestor',previous['commit'],current['commit']],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10).returncode == 0,
               'The previous verified source must be an ancestor of the current commit.')
    prev_tool,old = committed_inputs(repo,previous['commit'])
    pg.require(prev_tool['tool']['name'] == host['tool'] and active['hashes'] == old['hashes']
               and current_tool['postgres'] == prev_tool['postgres'] and current_tool.get('jobs') == prev_tool.get('jobs'),
               'The SQL migration ledger, database declaration or job declaration changed. Compatibility needs a separate rehearsal.')
    return args+[previous['commit'],previous['image_id'],old['context']]


def check(args):
    place = pg.host_fit.read('place-record',args.place)
    host = pg.host_fit.read('host-record',args.record)
    pg.require(place.get('phase') == 'place' and pg.host_fit.existing_host(place) == 'coolify-hetzner'
               and pg.local_state(args.place) == 'apply recorded locally; current provider state unverified',
               'Use a current recorded Coolify place and its matching setup journal.')
    targets = compare(args.repo,place,host,args.current,args.previous)
    address = pg.tailnet_address(place['infrastructure']['tailnet_ipv4'])
    command = shlex.join(['sh','-c',REMOTE,'rollback-check',*targets])
    status = subprocess.run(['tailscale','ssh','root@'+address,command],stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=tailscale_env(),timeout=30).returncode
    reasons = {40:'The observed server differs.',41:'The running web or worker differs.',
               42:'The current image tag, revision or build context differs.',
               43:'The earlier image, revision or build context is unavailable.'}
    pg.require(status == 0,reasons.get(status,'Could not verify the remote Docker state.'))
    if args.previous is None:
        return 2,'Verified the current web and worker. No previous verified release was supplied.'
    return 0,('Verified the earlier image on this server and matching committed SQL and job declarations. '
              'A rollback and application compatibility drill are still pending.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('place','record','repo','current'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--previous',type=Path)
    try:
        code,message = check(parser.parse_args())
    except pg.Refused as exc:
        code,message = 1,str(exc)
    except (ValueError,TypeError,KeyError,OSError,AttributeError,RecursionError,subprocess.SubprocessError):
        code,message = 2,'Could not verify the rollback inputs or contact the recorded server.'
    print(message)
    sys.exit(code)
