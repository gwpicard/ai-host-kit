"""Export one retained Coolify PostgreSQL backup to the operator's private restore folder."""
import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
from http.client import HTTPException
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from urllib.error import URLError
from xml.etree import ElementTree

sys.dont_write_bytecode = True
from file_backup import backups, files, pg, private_folder, record, store, unsigned_denied
from restore_drill import MIB, Refused as PrivateFileRefused

LIMIT = 128 * MIB
PLAN = 'database-export-plan.json'
DUMP = 'database.dump'
RECEIPT = 'database-export-receipt.json'


def select(args, work):
    code, message, execution, tool, place, api, target, database = backups.latest_transfer(args)
    pg.require(code == 0, message)
    pg.require(tool['residency'] == 'any' or tool['residency'] == args.local_region,
               'The declared location of this computer must meet the handover data residency requirement.')
    pg.require(5 <= execution['size'] <= LIMIT, 'The restore drill accepts database archives up to 128 MiB.')
    client, storage = backups.check_bucket(args, api, tool)
    retained = backups.retained_version(client, storage, target, database['uuid'], execution, files.send)
    unsigned_denied(client, args.backup_bucket, retained['key'], version=retained['version'])
    selected = dict(tool=tool['tool']['name'], place=place['place']['name'], place_sha256=pg.fingerprint(place),
                    handover_sha256=pg.fingerprint(tool), database_uuid=database['uuid'], database=target['postgres_db'],
                    execution=execution['uuid'], storage_uuid=args.storage_uuid, bucket=args.backup_bucket,
                    region=storage['region'], **retained,
                    residency=tool['residency'], local_region=args.local_region, destination=str(work / DUMP))
    return selected, client


def effect(selected):
    version_label = pg.fingerprint(selected['version'])[:12]
    folder_label = pg.fingerprint(selected['destination'])[:12]
    text = (f"Download the entire {selected['database']} PostgreSQL database backup for {selected['tool']} on "
            f"{selected['place']} from the version in database-export-plan.json (fingerprint {version_label}), "
            f"bucket {selected['bucket']} in {selected['region']}. Save it as database.dump inside the private "
            f"--work folder from that plan (destination fingerprint {folder_label}). The computer's declared location is "
            f"{selected['local_region']}. The handover residency requirement is {selected['residency']}. "
            f"This copies {selected['size']} bytes out of the hosted storage region. The local operator can "
            "read all included users' data, including any authentication records. Storage requests and transfer "
            "may incur charges. Keep this copy private until you remove it after the drill.")
    return dict(action='tool-export-database', place_sha256=selected['place_sha256'],
                receipt_sha256=pg.fingerprint(selected), effect=text)


def existing_digest(path, size):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
        info = os.fstat(source.fileno())
        pg.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600
                   and info.st_size == size, 'An existing export has a different size, owner or permissions.')
        h = hashlib.sha256()
        remaining = size
        while remaining:
            block = source.read(min(remaining, MIB))
            pg.require(block, 'The existing export changed while it was being read.')
            remaining -= len(block)
            h.update(block)
        pg.require(not source.read(1), 'The existing export changed while it was being read.')
        return h.hexdigest()


def export(work, selected, client):
    size = selected['size']
    path = work / DUMP
    receipt = work / RECEIPT
    binding = pg.fingerprint(selected)
    previous = record(receipt) if os.path.lexists(receipt) else None
    if previous is not None:
        pg.require(isinstance(previous, dict) and previous.get('selection_sha256') == binding
                   and previous.get('bytes') == size,
                   'The existing database export receipt belongs to a different selection.')
    request = client.request('GET', selected['bucket'], selected['key'], query={'versionId': selected['version']})
    with files.storage_opener().open(request, timeout=30) as reply:
        headers = reply.headers
        pg.require(reply.status == 200 and headers.get('x-amz-version-id') == selected['version']
                   and headers.get('ETag') == selected['etag'] and headers.get('Content-Length') == str(size)
                   and parsedate_to_datetime(headers.get('Last-Modified', '')) ==
                   datetime.fromisoformat(selected['modified']).replace(microsecond=0)
                   and headers.get('Content-Encoding') in (None, 'identity')
                   and headers.get('x-amz-delete-marker', 'false') == 'false' and not headers.get('Content-Range'),
                   'The download response differs from the selected version or its byte count.')
        with tempfile.NamedTemporaryFile(dir=work, prefix='.database-export-') as scratch:
            h = hashlib.sha256()
            count = 0
            first = reply.read(5)
            pg.require(first == b'PGDMP', 'The selected bytes lack a PostgreSQL custom archive header.')
            block = first
            while block:
                count += len(block)
                pg.require(count <= size, 'The backup returned more bytes than declared.')
                h.update(block)
                scratch.write(block)
                block = reply.read(min(MIB, size - count + 1))
            pg.require(count == size, 'The backup stream ended early. The partial copy was discarded.')
            scratch.flush()
            os.fsync(scratch.fileno())
            checksum = h.hexdigest()
            pg.require(previous is None or previous.get('dump_sha256') == checksum,
                       'The existing receipt recorded different bytes for this version.')
            try:
                os.link(scratch.name, path)
            except FileExistsError:
                pg.require(existing_digest(path, size) == checksum,
                           'An existing database.dump differs from this download. Preserve it for inspection.')
    evidence = dict(selection_sha256=binding, dump_sha256=checksum, bytes=size)
    with tempfile.NamedTemporaryFile(mode='w', dir=work, prefix='.database-export-') as staged:
        json.dump(dict(**evidence, exported_at=datetime.now(timezone.utc).isoformat()), staged, indent=2)
        staged.write('\n')
        staged.flush()
        os.fsync(staged.fileno())
        try:
            os.link(staged.name, receipt)
        except FileExistsError:
            saved = record(receipt)
            pg.require(all(saved.get(k) == v for k, v in evidence.items()),
                       'The existing database export receipt belongs to different bytes or a different selection.')
    descriptor = os.open(work, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('plan', 'export'))
    for field in ('handover', 'place', 'database-receipt', 'backup-key', 'work'):
        parser.add_argument('--' + field, required=True, type=Path)
    for field in ('storage-uuid', 'backup-bucket'):
        parser.add_argument('--' + field, required=True)
    parser.add_argument('--local-region', required=True, choices=('eu', 'uk', 'other'))
    parser.add_argument('--secrets', type=Path)
    parser.add_argument('--approval', type=Path)
    args = parser.parse_args()
    work = private_folder(args.work)
    selected, client = select(args, work)
    review = effect(selected)
    pg.gate.effect_sha(review)
    if args.stage == 'plan':
        pg.require(args.approval is None, 'Plan reads provider metadata. Use export for foreground approval.')
        store(selected, work / PLAN)
        print(review['effect'])
        return
    pg.require(selected == record(work / PLAN), 'The current source, destination or version differs from the saved plan.')
    pg.require(args.approval is not None and args.approval.parent.resolve() == work
               and args.approval.name not in (PLAN, RECEIPT, DUMP) and not os.path.lexists(args.approval),
               'Choose a new approval filename in the private restore folder.')
    pg.gate.approve_effect(review, args.approval)
    pg.gate.match_effect(review, args.approval)
    export(work, selected, client)
    print('Saved database.dump and the SHA-256 of its downloaded bytes in ' + RECEIPT + '.')


if __name__ == '__main__':
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused, PrivateFileRefused) as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, URLError, HTTPException, ElementTree.ParseError,
            subprocess.SubprocessError):
        sys.exit('Could not complete the database export. Inspect the private folder before repeating it.')
