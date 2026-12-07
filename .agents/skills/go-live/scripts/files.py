"""Prove private S3 file access in an existing Hetzner application bucket."""
import argparse
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import secrets
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request
from xml.etree import ElementTree

sys.dont_write_bytecode = True
import postgres as pg
from api import NoRedirect
from s3_signing import S3


def select(args):
    tool = pg.host_fit.handover(args.handover)
    spec = tool.get('files', {})
    buckets = [b for b in spec.get('buckets', []) if b['name'] == args.declared]
    pg.require(spec.get('port') == 's3' and len(buckets) == 1 and buckets[0]['private']
               and buckets[0]['link_minutes'] <= 10080, 'Select one declared private S3 bucket with a link lifetime up to seven days.')
    place = pg.host_fit.read('place-record', args.place)
    pg.require(place.get('phase') == 'place' and pg.host_fit.existing_host(place) == 'coolify-hetzner'
               and pg.local_state(args.place) == 'apply recorded locally; current provider state unverified',
               'Select a recorded Coolify place with an active setup journal.')
    journal = pg.host_fit.rv.read_json(args.place.with_name('place-progress.json'))
    pg.require(journal.get('record') == place, 'The place differs from its setup journal.')
    backend = pg.gate.s3_settings(journal['config']['backend'])
    endpoint = 'https://'+args.region+'.your-objectstorage.com'
    pg.require(endpoint in pg.gate.S3_ENDPOINTS and tool['residency'] in ('eu','any'),
               'Select a supported Hetzner storage region matching the handover residency.')
    pg.require(re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', args.bucket) and '..' not in args.bucket
               and args.bucket != backend['bucket'] and place['encrypted_state']['location'] ==
               's3://'+backend['bucket']+'/'+backend['key'], 'Use separate recorded state and application buckets.')
    pg.gate.configure_secrets(args.file_key)
    fields = ('AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY')
    pg.require(set(pg.gate.SECRET_VALUES) == set(fields), 'Select the dedicated app key file with just its two S3 fields.')
    pair = tuple(pg.gate.secret(name, 'Application storage credential') for name in fields)
    pg.require(all(isinstance(v,str) and re.fullmatch('[A-Za-z0-9/+=_-]{8,256}',v) for v in pair),
               'The application storage key pair could not be read.')
    target = dict(tool=tool['tool']['name'], place=place['place']['name'], place_sha256=pg.fingerprint(place),
                  handover_sha256=pg.fingerprint(tool), credential_sha256=pg.fingerprint(pair), state=backend,
                  declared=args.declared, bucket=args.bucket, region=args.region, lifetime=buckets[0]['link_minutes']*60)
    return place, target, S3(endpoint,args.region,pair), S3(backend['endpoint'],backend['region'],pair)


def storage_opener():
    if any(os.environ.get(k) for k in ('SSL_CERT_FILE','SSL_CERT_DIR')):
        raise pg.Refused('Remove inherited TLS certificate overrides before the storage check.')
    return build_opener(ProxyHandler({}), NoRedirect())


def send(request, limit=4096):
    opener = storage_opener()
    try:
        with opener.open(request,timeout=20) as reply:
            return reply.status, reply.headers, reply.read(limit + 1)
    except HTTPError as exc:
        with exc:
            return exc.code, exc.headers, b''


def preflight(target, app, state):
    bucket = target['bucket']
    pg.require(send(app.request('HEAD',bucket))[0] == 200, 'The app key could not read its selected bucket.')
    backend = target['state']
    for key in ('',backend['key']):
        pg.require(send(state.request('HEAD',backend['bucket'],key))[0] == 403,
                   'The app key must be refused a read of both the recorded state bucket and state object.')
    def config(name, root):
        status, _, data = send(app.request('GET',bucket,query={name:''}))
        pg.require(status == 200 and len(data) <= 4096, 'The app bucket settings could not be read.')
        tree = ElementTree.fromstring(data)
        pg.require(tree.tag.rsplit('}',1)[-1] == root, 'The app bucket returned unexpected settings.')
        return tree
    pg.require(config('location','LocationConstraint').text == target['region'],
               'The observed bucket region differs from the selected region.')
    pg.require(len(config('versioning','VersioningConfiguration')) == 0,
               'This file check requires an unversioned app bucket. Hetzner limits conditional writes on versioned buckets.')


def marker(plan):
    seed = plan['marker']
    pg.require(re.fullmatch('[0-9a-f]{64}', seed), 'The file check plan is malformed.')
    return hashlib.sha256(bytes.fromhex(seed)).digest()


def object_key(plan):
    # Grouping keeps the random public object name readable in the approval.
    hex_id = hashlib.sha256(marker(plan)).hexdigest()[:32]
    return 'ai-host-kit-checks/'+'.'.join(hex_id[n:n+8] for n in range(0,32,8))+'.bin'


def effect(target, plan, cleanup_only):
    key = object_key(plan)
    summary = (f"Check file access for {target['tool']} on {target['place']}, using its declared bucket {target['declared']}. "
               f"Use the dedicated app key for {target['bucket']} in {target['region']}. ")
    if cleanup_only:
        summary += f"Remove only {key} if its saved test bytes and current entity tag match."
    else:
        summary += (f"Upload 32 generated test bytes to {key} only if absent. Make one download link valid "
                    f"for {target['lifetime']} seconds. Anyone holding it can read these bytes until expiry. "
                    "Check anonymous, signed and expired access, then remove the matching test object. "
                    "Storage and request charges can apply.")
    return dict(action='tool-clean-files' if cleanup_only else 'tool-check-files', place_sha256=target['place_sha256'],
                plan_sha256=pg.fingerprint(plan), effect=summary)


def remove(app, target, plan):
    bucket, key = target['bucket'], object_key(plan)
    status, headers, data = send(app.request('GET',bucket,key))
    if status == 404:
        return
    etag = headers.get('ETag','')
    pg.require(status == 200 and data == marker(plan) and re.fullmatch(r'"[0-9A-Fa-f]{32}"',etag)
               and headers.get('x-amz-version-id') in (None,'null'),
               'Object ownership could not be verified. No removal was sent.')
    pg.require(send(app.request('DELETE',bucket,key,headers={'if-match':etag}))[0] == 204,
               'Conditional removal failed. Inspect the saved attempt before retrying.')
    pg.require(send(app.request('HEAD',bucket,key))[0] == 404, 'Could not verify removal of the test object.')


def link(app, target, plan, stamp):
    return app.request('GET',target['bucket'],object_key(plan),issued=stamp,expires=target['lifetime'])


def now():
    return datetime.now(timezone.utc)


def exported_time(value):
    return value.strftime('%Y%m%dT%H%M%SZ')


def finish(app, target, plan, receipt, path):
    stamp = receipt['issued_at']
    issued = datetime.strptime(stamp,'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
    remaining = target['lifetime'] + 2 - (now()-issued).total_seconds()
    if remaining > 65:
        print('The private and signed reads passed. Run finish after the recorded link expiry.')
        return
    if remaining > 0:
        time.sleep(remaining)
    status, _, data = send(app.request('GET',target['bucket'],object_key(plan)))
    pg.require(status == 200 and data == marker(plan), 'The authenticated control read failed. Expiry could not be verified.')
    original = link(app,target,plan,stamp)
    pg.require(pg.fingerprint(original.full_url) == receipt['link_sha256'], 'Could not reconstruct the original download link.')
    pg.require(send(original)[0] == 403, 'The original signed link was not refused after expiry.')
    remove(app,target,plan)
    pg.save(path,dict(receipt,state='verified',expired_denied=True,removed=True))
    print('Verified the state read refusals, private file, signed download, link expiry and removal.')


def apply(app,target,plan,path,*,parent=None,repair_work=None):
    provenance = pg.parent_metadata(parent)
    bucket, key = target['bucket'], object_key(plan)
    pg.require(send(app.request('HEAD',bucket,key))[0] == 404, 'The selected test object is not known to be absent.')
    receipt = dict(plan_sha256=pg.fingerprint(plan),state='attempted',**provenance)
    pg.write_record(receipt,path,lambda _: None)
    if repair_work is not None:
        repair_work[0] = True
    status, _, _ = send(app.request('PUT',bucket,key,body=marker(plan),headers={
        'if-none-match':'*','content-type':'application/octet-stream','cache-control':'no-store'}))
    pg.require(status == 200, 'The conditional upload did not succeed. Inspect the receipt before retrying.')
    try:
        raw = Request(app.endpoint+'/'+bucket+'/'+key,method='GET')
        pg.require(send(raw)[0] == 403, 'Anonymous access to the uploaded object was not refused.')
        stamp = exported_time(now())
        signed = link(app,target,plan,stamp)
        status, _, data = send(signed)
        pg.require(status == 200 and data == marker(plan), 'The signed link did not return the saved bytes.')
        receipt.update(state='awaiting-expiry',issued_at=stamp,link_sha256=pg.fingerprint(signed.full_url),
                       anonymous_denied=True,signed_bytes_verified=True)
        pg.save(path,receipt)
        finish(app,target,plan,receipt,path)
    except (pg.Refused, OSError, URLError, ValueError):
        # A successful conditional upload is the only write we may clean up here.
        # If cleanup also fails, preserve the attempt for an approved reconciliation.
        remove(app,target,plan)
        pg.save(path,dict(receipt,state='incomplete',removed=True))
        raise


def main(repair_work=None):
    repair_work = [False] if repair_work is None else repair_work
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['plan','apply','finish','cleanup'])
    parser.add_argument('--handover',type=Path,default=Path('hosting/handover.json'))
    parser.add_argument('--place',type=Path,default=Path('hosting/place-record.json'))
    parser.add_argument('--declared',required=True,help='Logical bucket name in the handover.')
    parser.add_argument('--bucket',required=True,help='Existing private application bucket on Hetzner.')
    parser.add_argument('--region',required=True,choices=sorted(pg.gate.S3_ENDPOINTS.values()))
    parser.add_argument('--file-key',required=True,type=Path)
    parser.add_argument('--plan',required=True,type=Path,help='A new local plan file for one check.')
    parser.add_argument('--approval',type=Path)
    parser.add_argument("--repair", action="store_true", help="use a stage command for reviewed repair")
    args = parser.parse_args()
    pg.gate.repair_stage(parser, args, warn=False)
    if (args.stage != 'plan') != bool(args.approval):
        parser.error('apply, finish and cleanup each require a new --approval file')
    place,target,app,state = select(args)
    receipt_path = args.plan.with_name(args.plan.name+'.attempt.json')
    if args.stage == 'plan':
        preflight(target,app,state)
        plan = dict(target=target,marker=secrets.token_hex(32))
        review = effect(target,plan,False)
        pg.gate.effect_sha(review)
        pg.write_record(plan,args.plan,lambda _: None)
        repair_work[0] = True
        print(review['effect'])
        return
    plan = pg.host_fit.rv.read_json(args.plan)
    pg.require(plan.get('target') == target, 'The handover, place, bucket or dedicated key differs from the plan.')
    original = pg.fingerprint(plan)
    if args.stage == 'apply':
        pg.require(not os.path.lexists(receipt_path), 'A file attempt exists. Inspect it before another write.')
    else:
        receipt = pg.host_fit.rv.read_json(receipt_path)
        pg.require(receipt.get('plan_sha256') == original and (receipt.get('state') == 'awaiting-expiry'
                   if args.stage == 'finish' else receipt.get('state') in ('attempted','awaiting-expiry')),
                   'Select an unfinished attempt belonging to this plan.')
    review = effect(target,plan,args.stage != 'apply')
    pg.gate.approve_effect(review,args.approval)
    with pg.place_lock(place):
        _,target,app,state = select(args)
        plan = pg.host_fit.rv.read_json(args.plan)
        pg.require(plan.get('target') == target and pg.fingerprint(plan) == original,
                   'The file plan or target changed during approval.')
        pg.gate.match_effect(effect(target,plan,args.stage != 'apply'),args.approval)
        preflight(target,app,state)
        if args.stage == 'apply':
            apply(app,target,plan,receipt_path,repair_work=repair_work)
            return
        pg.require(pg.host_fit.rv.read_json(receipt_path) == receipt, 'The file attempt changed during approval.')
        repair_work[0] = True
        if args.stage == 'finish':
            finish(app,target,plan,receipt,receipt_path)
        else:
            remove(app,target,plan)
            pg.save(receipt_path,dict(receipt,state='incomplete',removed=True))
            print('Checked removal of the matching test object. The file proof is incomplete.')


def cli():
    repair_work = [False]
    try:
        main(repair_work)
    except (pg.Refused, pg.gate.GateRefused) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (ValueError, TypeError, KeyError, OSError, URLError, ElementTree.ParseError):
        print('Could not complete the file check. Inspect the plan and any receipt. Credential and link values withheld.', file=sys.stderr)
        sys.exit(1)
    finally:
        if repair_work[0]:
            pg.gate.repair_warning()


if __name__ == "__main__":
    cli()
