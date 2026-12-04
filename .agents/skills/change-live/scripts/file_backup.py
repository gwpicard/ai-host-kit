"""Capture one private application file in a versioned backup bucket and recover its exact bytes."""

import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import Request
from xml.etree import ElementTree

sys.dont_write_bytecode = True
from backup_schedule import backups, claim_marker, pg
from backup_status import files
from restore_drill import digest, MIB, read_private, Refused as PrivateFileRefused

LIMIT = 8 * MIB


def record(path):
    return json.loads(read_private(path, 16384))


def store(record_value, path):
    pg.write_record(record_value, path, lambda _: None)


def private_folder(path):
    pg.require(not path.is_symlink(), 'Choose a private evidence directory outside Git.')
    path = path.resolve(strict=True)
    info = path.stat()
    pg.require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700
        and not any(os.path.lexists(p / '.git') for p in (path, *path.parents)),
        'Use an existing operator-owned 0700 directory outside a Git project.',
    )
    return path


def object_name(name):
    pg.require(
        0 < len(name) <= 512
        and all(re.fullmatch(r'[A-Za-z0-9_~-][A-Za-z0-9_.~-]*', part) for part in name.split('/')),
        'Select a supported relative file key.',
    )
    return name


def unsigned_denied(client, bucket, key, *, version=None):
    query = {'versionId': version} if version else {}
    url = client.request('HEAD', bucket, key, query=query).full_url
    pg.require(files.send(Request(url, method='HEAD'))[0] == 403, 'The object did not refuse an anonymous read.')


def revision(headers):
    size = headers.get('Content-Length', '')
    etag = headers.get('ETag', '')
    modified = headers.get('Last-Modified', '')
    pg.require(
        re.fullmatch(r'[0-9]{1,9}', size)
        and int(size) <= LIMIT
        and re.fullmatch(r'"[0-9a-fA-F]{32}(?:-[1-9][0-9]{0,5})?"', etag)
        and headers.get('x-amz-version-id') in (None, 'null')
        and parsedate_to_datetime(modified).tzinfo is not None,
        'Expected an unversioned application file up to 8 MiB with a size, modification time and entity tag.',
    )
    return {'size': int(size), 'etag': etag, 'modified': modified}


def require_local_region(tool, region):
    pg.require(tool['residency'] == 'any' or tool['residency'] == region,
               'The declared location of this computer must meet the handover data residency requirement.')


def selection(args):
    tool = pg.host_fit.handover(args.handover)
    require_local_region(tool, args.local_region)
    place, _ = pg.current_place(args.place)
    pg.bootstrap(place)
    pg.gate.configure_secrets(args.secrets, place['place']['name'])
    api = pg.API(place, '', pg.hidden_value(pg.gate, 'Coolify scoped token'))
    pg.require(
        api.coolify_version() == pg.PINS['coolify'], 'The running Coolify version differs from the recipe pin.'
    )
    endpoint, region, principals = backups.check_bucket(args, api, tool, for_schedule=True)
    reader_pair, writer_pair = backups.s3_pair(args.backup_key), backups.s3_pair(args.writer_key)
    pg.require(
        reader_pair[0] != writer_pair[0]
        and pg.fingerprint(sorted([reader_pair[0], writer_pair[0]])) == principals,
        'Supply the checked backup reader and the writer configured in Coolify.',
    )
    selected = [(record(plan), key) for plan, key in args.application_files]
    selected = [(plan, key) for plan, key in selected if plan['target']['declared'] == args.declared]
    pg.require(len(selected) == 1, 'Select one declared bucket from the supplied application file plans.')
    app_plan, file_key = selected[0]
    target = app_plan['target']
    app_args = SimpleNamespace(
        handover=args.handover,
        place=args.place,
        declared=args.declared,
        bucket=target['bucket'],
        region=target['region'],
        file_key=file_key,
    )
    _, current, app, state = files.select(app_args)
    pg.require(current == target, 'Application file plan differs from the current handover, place or credentials.')
    files.preflight(current, app, state)
    key = object_name(read_private(args.object_file, 513).decode().removesuffix('\n'))
    code, meta, _ = files.send(app.request('HEAD', target['bucket'], key))
    pg.require(code == 200, 'Could not identify the selected source file.')
    source = dict(
        bucket=target['bucket'], region=target['region'], declared=args.declared, key=key, **revision(meta)
    )
    unsigned_denied(app, source['bucket'], key)
    reader, writer = files.S3(endpoint, region, reader_pair), files.S3(endpoint, region, writer_pair)
    pg.require(
        files.send(writer.request('HEAD', args.backup_bucket))[0] == 200,
        'The supplied backup writer could not read its selected bucket.',
    )
    for pair in (reader_pair, writer_pair):
        limited = files.S3(app.endpoint, target['region'], pair)
        pg.require(
            files.send(limited.request('HEAD', target['bucket'], key))[0] == 403,
            'Backup credentials must be refused access to the application file.',
        )
    backend = target['state']
    state_writer = files.S3(backend['endpoint'], backend['region'], writer_pair)
    for state_key in ('', backend['key']):
        pg.require(
            files.send(state_writer.request('HEAD', backend['bucket'], state_key))[0] == 403,
            'The backup writer must be refused access to infrastructure state.',
        )
    dest_for_app = files.S3(endpoint, region, (app.access, app.private))
    pg.require(
        files.send(dest_for_app.request('HEAD', args.backup_bucket))[0] == 403,
        'The application credentials must be refused access to the backup bucket.',
    )
    binding = dict(
        tool=tool['tool']['name'],
        place=place['place']['name'],
        handover_sha256=pg.fingerprint(tool),
        place_sha256=pg.fingerprint(place),
        source=source,
        capture_region=args.local_region,
        source_plan_sha256=pg.fingerprint(app_plan),
        bucket=args.backup_bucket,
        region=region,
        storage=pg.identity(args.storage_uuid),
        reader_sha256=pg.fingerprint(reader_pair),
        writer_sha256=pg.fingerprint(writer_pair),
    )
    return binding, place, app, reader, writer


def backup_key(binding):
    operation = binding['capture_id']
    pg.require(
        isinstance(operation, str) and re.fullmatch('[0-9a-f]{32}', operation), 'Invalid file capture identity.'
    )
    label = pg.fingerprint([binding['place_sha256'], binding['tool'], operation])
    return 'ai-host-kit-files/' + '.'.join(label[i : i + 8] for i in range(0, len(label), 8))


def claim(place, binding, stage):
    slot = 'file-' + pg.fingerprint([binding['bucket'], backup_key(binding)])[:56]
    claim_marker(place, slot, pg.fingerprint(binding), stage)


def capture_effect(binding):
    src = binding['source']
    key = (
        src['key'] if not list(pg.gate.records.secret_fields(src['key'])) else 'the private key named in plan.json'
    )
    summary = (
        f"Copy {src['size']} private file bytes from bucket {src['bucket']}, object {key} ({src['region']}, "
        f"entity tag {src['etag']}, modified {src['modified']}) for {binding['tool']} on {binding['place']}. "
        f"Write one version in bucket {binding['bucket']} ({binding['region']}) at {backup_key(binding)} with the "
        "configured backup writer. The operator's machine handles the bytes in memory in the declared region "
        f"{binding['capture_region']}. The backup reader, writer "
        "and storage administrators can access the copy. Record one spent operation on the place server. "
        "If another writer uses this reserved key at the same time, this upload may become its current version. "
        "Both versions remain stored and the kit stops for inspection. "
        "Storage, requests and transfer can cost money. The copy remains until the bucket owner or its "
        "lifecycle policy removes it. No expiry or automatic repeat is set by this operation."
    )
    return dict(
        action='tool-backup-file',
        place_sha256=binding['place_sha256'],
        plan_sha256=pg.fingerprint(binding),
        effect=summary,
    )


def read_version(reader, binding, version, attempt):
    pg.require(
        isinstance(version, str) and re.fullmatch(r'[A-Za-z0-9._+/=-]{1,256}', version) and version != 'null',
        'The backup has no usable version ID.',
    )
    bucket, key = binding['bucket'], backup_key(binding)
    unsigned_denied(reader, bucket, key, version=version)
    status, meta, data = files.send(reader.request('GET', bucket, key, query={'versionId': version}), limit=LIMIT)
    pg.require(
        status == 200
        and meta.get('x-amz-version-id') == version
        and meta.get('x-amz-meta-capture') == pg.fingerprint(binding)
        and meta.get('x-amz-delete-marker', 'false') == 'false'
        and meta.get('Content-Length') == str(len(data))
        and len(data) == binding['source']['size']
        and digest(data) == attempt['sha256'],
        'The version, capture identity, byte count or digest differs.',
    )
    return data


def complete(work, binding, reader, expected=None):
    attempt = record(work / 'attempt.json')
    pg.require(attempt['binding'] == pg.fingerprint(binding), 'This capture attempt belongs to another plan.')
    bucket, key = binding['bucket'], backup_key(binding)
    ack = work / 'uploaded.json'
    if os.path.lexists(ack):
        posted = record(ack)
        pg.require(
            posted['binding'] == attempt['binding'] and expected in (None, posted['version']),
            'The upload receipt belongs to a different attempt or version.',
        )
        expected = posted['version']
    version, size, modified, _ = backups.listed_version(reader, bucket, key, files.send)
    pg.require(
        (expected is None or expected == version) and size == str(binding['source']['size']),
        'The retained version differs from the uploaded file.',
    )
    read_version(reader, binding, version, attempt)
    result = dict(
        binding=attempt['binding'],
        sha256=attempt['sha256'],
        version=version,
        backup_key=key,
        source_read_at=attempt['source_read_at'],
        storage_modified_at=modified.isoformat(),
    )
    path = work / 'backup.json'
    if os.path.lexists(path):
        pg.require(record(path) == result, 'The saved version differs from the observed one.')
    else:
        store(result, path)


def capture(work, binding, place, app, reader, writer):
    src = binding['source']
    bucket, key = binding['bucket'], backup_key(binding)
    pg.require(not os.path.lexists(work / 'attempt.json'), 'A capture attempt exists. Use reconcile.')
    pg.require(
        backups.listed_version(reader, bucket, key, files.send, allow_absent=True) is None,
        'The reserved backup key is already in use. Inspect the existing evidence.',
    )
    code, headers, data = files.send(
        app.request('GET', src['bucket'], src['key'], headers={'if-match': src['etag']}), limit=LIMIT
    )
    pg.require(
        code == 200 and len(data) == src['size'] and all(src[k] == v for k, v in revision(headers).items()),
        'The application file changed after planning. No backup was sent.',
    )
    attempt = dict(
        binding=pg.fingerprint(binding), sha256=digest(data), source_read_at=datetime.now(timezone.utc).isoformat()
    )
    store(attempt, work / 'attempt.json')
    claim(place, binding, 'spend')
    status, reply, _ = files.send(
        writer.request(
            'PUT',
            bucket,
            key,
            body=data,
            headers={
                'x-amz-meta-capture': attempt['binding'],
                'content-type': 'application/octet-stream',
                'cache-control': 'no-store',
            },
        )
    )
    version = reply.get('x-amz-version-id')
    pg.require(
        status == 200 and version and version != 'null',
        'Upload is uncertain. Use reconcile before any further write.',
    )
    store(dict(binding=attempt['binding'], version=version), work / 'uploaded.json')
    complete(work, binding, reader, expected=version)


def recovery_reader(args, binding):
    place = pg.host_fit.read('place-record', args.place)
    tool = pg.host_fit.handover(args.handover)
    require_local_region(tool, args.local_region)
    pg.require(
        pg.fingerprint(place) == binding['place_sha256']
        and pg.fingerprint(tool) == binding['handover_sha256'],
        'Use the original hosting records for this backup.',
    )
    endpoint = 'https://' + binding['region'] + '.your-objectstorage.com'
    pair = backups.s3_pair(args.backup_key)
    pg.require(
        endpoint in pg.gate.S3_ENDPOINTS
        and pg.fingerprint(pair) == binding['reader_sha256']
        and re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', binding['bucket'])
        and '..' not in binding['bucket']
        and binding['bucket'] != binding['source']['bucket']
        and 0 <= binding['source']['size'] <= LIMIT,
        'The saved bucket, region, size or backup reader is invalid.',
    )
    return place, files.S3(endpoint, binding['region'], pair)


def export(work, binding, reader, backup, local_region):
    started = time.monotonic()
    data = read_version(reader, binding, backup['version'], backup)
    path = work / 'object.bin'
    if not os.path.lexists(path):
        # Publish only complete bytes, and never replace an existing export.
        with tempfile.NamedTemporaryFile(dir=work) as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.link(out.name, path)
    pg.require(
        digest(read_private(path, LIMIT, minimum=0)) == backup['sha256'],
        'Existing exported bytes differ. Preserve them for inspection.',
    )
    path = work / 'file-restore-receipt.json'
    if not os.path.lexists(path):
        store(
            dict(
                backup=pg.fingerprint(backup),
                local_region=local_region,
                destination_sha256=pg.fingerprint(str(work / 'object.bin')),
                sha256=backup['sha256'],
                verified_at=datetime.now(timezone.utc).isoformat(),
                elapsed_seconds=round(time.monotonic() - started, 3),
            ),
            path,
        )
    receipt = record(path)
    legacy = 'local_region' not in receipt and 'destination_sha256' not in receipt
    same_location = (receipt.get('local_region') == local_region
                     and receipt.get('destination_sha256') == pg.fingerprint(str(work / 'object.bin')))
    pg.require(receipt['backup'] == pg.fingerprint(backup) and receipt['sha256'] == backup['sha256']
               and (legacy or same_location),
               'Existing restore receipt belongs to a different backup, location or destination.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    for name in ('handover', 'place', 'backup-key', 'work'):
        common.add_argument('--' + name, required=True, type=Path)
    common.add_argument('--local-region', required=True, choices=('eu', 'uk', 'other'))
    stages = parser.add_subparsers(dest='stage', required=True)
    for stage in ('plan', 'capture', 'reconcile', 'export'):
        sub = stages.add_parser(stage, parents=[common])
        if stage in ('plan', 'capture'):
            for name in ('writer-key', 'object-file'):
                sub.add_argument('--' + name, required=True, type=Path)
            sub.add_argument(
                '--application-files',
                required=True,
                action='append',
                type=Path,
                nargs=2,
                metavar=('FILE_PLAN', 'APP_KEY'),
            )
            for name in ('backup-bucket', 'declared', 'storage-uuid'):
                sub.add_argument('--' + name, required=True)
            sub.add_argument('--secrets', type=Path)
        if stage in ('capture', 'export'):
            sub.add_argument('--approval', required=True, type=Path)
    args = parser.parse_args()
    work = private_folder(args.work)
    if args.stage in ('capture', 'export'):
        pg.require(
            args.approval.parent.resolve() == work
            and not os.path.lexists(args.approval)
            and args.approval.name
            not in (
                'plan.json',
                'attempt.json',
                'backup.json',
                'uploaded.json',
                'object.bin',
                'file-restore-receipt.json',
            ),
            'Use a new approval file in the private evidence directory.',
        )
    if args.stage == 'plan':
        binding, _, _, reader, _ = selection(args)
        binding['capture_id'] = secrets.token_hex(16)
        pg.require(
            backups.listed_version(reader, binding['bucket'], backup_key(binding), files.send, allow_absent=True)
            is None,
            'The reserved backup key is already in use.',
        )
        effect = capture_effect(binding)
        pg.gate.effect_sha(effect)
        store(binding, work / 'plan.json')
        print(effect['effect'])
        return
    binding = record(work / 'plan.json')
    if args.stage == 'capture':
        pg.require(binding.get('capture_region') == args.local_region,
                   'The saved plan must declare the current computer region. Make a fresh plan if needed.')
        effect = capture_effect(binding)
        pg.gate.approve_effect(effect, args.approval)
        live, place, app, reader, writer = selection(args)
        live['capture_id'] = binding['capture_id']
        pg.require(live == binding, 'The selected file, host or storage settings changed since planning.')
        pg.gate.match_effect(capture_effect(live), args.approval)
        capture(work, binding, place, app, reader, writer)
        print('Captured and verified the private file. The version and digest are in backup.json.')
        return
    place, reader = recovery_reader(args, binding)
    if args.stage == 'reconcile':
        claim(place, binding, 'check')
        complete(work, binding, reader)
        print('Verified the previously attempted backup and saved its version. No upload was sent.')
        return
    backup = record(work / 'backup.json')
    pg.require(
        backup['binding'] == pg.fingerprint(binding) and backup['backup_key'] == backup_key(binding),
        'The saved backup belongs to a different source or destination.',
    )
    effect = dict(
        action='tool-export-file',
        place_sha256=binding['place_sha256'],
        receipt_sha256=pg.fingerprint([backup, str(work), args.local_region]),
        effect=f"Download the exact version in backup.json from bucket {binding['bucket']}, key {backup_key(binding)}, to "
        f"the private folder you supplied with --work as object.bin in the declared region {args.local_region}. "
        f"The file contains {binding['source']['size']} "
        "private application bytes. Check their SHA-256 and keep a local recovery receipt. "
        "The operator can read the export. Storage requests and transfer can cost money.",
    )
    pg.gate.approve_effect(effect, args.approval)
    pg.gate.match_effect(effect, args.approval)
    export(work, binding, reader, backup, args.local_region)
    print('Recovered the selected version into object.bin and verified its SHA-256.')


if __name__ == '__main__':
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused, PrivateFileRefused) as exc:
        sys.exit(str(exc))
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
        URLError,
        ElementTree.ParseError,
        subprocess.SubprocessError,
    ):
        sys.exit(
            'Could not complete the file backup or recovery. Keep the private evidence and reconcile uncertain uploads.'
        )
